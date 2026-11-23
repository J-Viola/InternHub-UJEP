import base64
import mimetypes
from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from notifications.models import NotificationType
from notifications.services import EmailService, NotificationService

from practices.messages import PracticeMessages
from practices.models import (
    ApplicationClosureReason,
    Practice,
    PracticeWorkflowState,
    ProgressStatus,
)
from student_practices.locking import retry_on_deadlock
from student_practices.models import (
    DocumentHelper,
    EmployerInvitation,
    EmployerInvitationStatus,
    StudentPractice,
    StudentPracticeWorkflowState,
)
from student_practices.serializers import StudentPracticeSerializer
from users.action_log import ActionLogService
from users.constants import ActionLogType
from users.models import ActionLog, ApprovalStatus
from users.services import get_user_department_ids

PRACTICE_TRANSITIONS = {
    PracticeWorkflowState.PENDING_CONTENT_APPROVAL: [
        PracticeWorkflowState.CONTENT_APPROVED,
        PracticeWorkflowState.CONTENT_REJECTED,
    ],
    PracticeWorkflowState.CONTENT_APPROVED: [
        PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
    ],
    PracticeWorkflowState.CONTENT_REJECTED: [
        PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
    ],
    PracticeWorkflowState.OPEN_FOR_APPLICATIONS: [
        PracticeWorkflowState.CLOSED_FOR_APPLICATIONS,
    ],
}


class PracticeService:
    @staticmethod
    def encode_logo_to_base64(logo):
        if not logo or not hasattr(logo, "path"):
            return None

        try:
            mime_type, _ = mimetypes.guess_type(logo.path)
            prefix = f"data:{mime_type or 'image/png'};base64,"

            with open(logo.path, "rb") as img_file:
                return prefix + base64.b64encode(img_file.read()).decode("utf-8")
        except (OSError, ValueError):
            return None

    @staticmethod
    def get_user_practices_and_invitations(user):
        student_practices = StudentPractice.objects.filter(user=user).select_related("practice", "practice__employer")

        sp_data = [
            {
                "student_practice_id": sp.student_practice_id,
                "practice_id": sp.practice.practice_id,
                "practice_title": sp.practice.title,
                "company_logo": sp.practice.image_base64,
                "application_date": sp.application_date.strftime("%d.%m.%Y") if sp.application_date else "",
                "status": sp.approval_status,
                # Additive (BL-04): autoritativní stav pro FE (pending vs rejected …)
                "workflow_status": sp.workflow_status,
            }
            for sp in student_practices
        ]

        invitations = EmployerInvitation.objects.filter(user=user, status=EmployerInvitationStatus.PENDING).select_related(
            "practice", "practice__employer"
        )

        inv_data = [
            {
                "invitation_id": ei.invitation_id,
                "practice_id": ei.practice.practice_id if ei.practice else None,
                "practice_title": ei.practice.title if ei.practice else None,
                "company_logo": ei.practice.image_base64 if ei.practice else None,
                "submission_date": ei.submission_date.strftime("%d.%m.%Y") if ei.submission_date else "",
                "status": ei.status,
            }
            for ei in invitations
        ]

        return {
            "student_practices": sp_data,
            "employer_invitations": inv_data,
        }

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def apply_student_practice(user, practice_id: int) -> dict:
        """
        Create a StudentPractice record for the user and practice.
        Raises ValueError if validation fails.
        """
        from users.models import StudentUser

        # Guard: only students can apply
        if not isinstance(user, StudentUser):
            raise ValueError("ONLY_STUDENTS_CAN_APPLY")

        # Lock the practice row to prevent race conditions on capacity
        practice = Practice.objects.select_for_update().filter(practice_id=practice_id, is_active=True).first()
        if not practice:
            raise ValueError(PracticeMessages.NOT_FOUND)

        # Guard — practice must be open for applications (None = backward compat).
        # BE-013: externí individuální cyklus — student smí přihlásit právě
        # vytvořenou externí praxi ve stavu PENDING_CONTENT_APPROVAL.
        if practice.workflow_state is not None and practice.workflow_state != PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
            if not (
                practice.is_external
                and practice.workflow_state == PracticeWorkflowState.PENDING_CONTENT_APPROVAL
                and practice.external_employer is not None
                and practice.external_employer.created_by_id == user.pk
            ):
                raise ValueError("PRACTICE_NOT_OPEN_FOR_APPLICATIONS")

        if not practice.start_date or not practice.end_date:
            raise ValueError("MISSING_DATES")

        # 3.7: Blokace storna — practice byla stornována
        if practice.is_cancelled:
            raise ValueError("PRACTICE_IS_CANCELLED")

        # Capacity guard — T2a: počítají se jen celková umístění
        # (CONTRACTED/STARTED/ENDED/COMPLETED); stornované ani axis-pending
        # přihlášky se NEPOČÍTAJÍ. Samotná alokace do CONTRACTED je chráněna
        # na všech cestách přes _check_contract_capacity (select_for_update).
        if practice.available_positions is not None and practice.available_positions <= 0:
            raise ValueError("NO_CAPACITY_AVAILABLE")
        if practice.available_positions is not None:
            active_count = StudentPractice.objects.filter(
                practice_id=practice_id,
                is_cancelled=False,
                workflow_state__in=[
                    StudentPracticeWorkflowState.CONTRACTED,
                    StudentPracticeWorkflowState.STARTED,
                    StudentPracticeWorkflowState.ENDED,
                    StudentPracticeWorkflowState.COMPLETED,
                ],
            ).count()
            if active_count >= practice.available_positions:
                raise ValueError("CAPACITY_FULL")

        # 3.7/C03-A + BL-10: storno studentem nevzaté na vědomí NEBO nevyřešené
        # storno stejné registrace (student, subject, year — Q2-A) blokuje novou žádost.
        from student_practices.services import student_has_blocking_cancellation

        if student_has_blocking_cancellation(user, practice):
            # Kanonická hláška — stejná jako v reapply_to_practice.
            raise ValueError("Nelze podat novou žádost, dokud není storno vyřešeno")

        # Allow re-application only if previous was rejected or cancelled
        existing_active = StudentPractice.objects.filter(
            practice_id=practice_id,
            user=user,
            is_cancelled=False,
            workflow_state__in=[
                StudentPracticeWorkflowState.APPLIED,
                StudentPracticeWorkflowState.PRELIMINARY_APPROVED,
                StudentPracticeWorkflowState.CONTRACTED,
                StudentPracticeWorkflowState.STARTED,
                StudentPracticeWorkflowState.COMPLETED,
                StudentPracticeWorkflowState.ENDED,
            ],
        ).exists()
        if existing_active:
            raise ValueError(PracticeMessages.ALREADY_APPLIED)

        data = {
            "user": user.pk,
            "practice": practice_id,
            "application_date": date.today(),
            "approval_status": ApprovalStatus.PENDING.value,
            "progress_status": ProgressStatus.NOT_STARTED.value,
            "hours_completed": 0,
            "year": date.today().year,
            "start_date": practice.start_date.strftime("%d.%m.%Y"),
            "end_date": practice.end_date.strftime("%d.%m.%Y"),
        }

        serializer = StudentPracticeSerializer(data=data)
        if serializer.is_valid():
            try:
                student_practice = serializer.save()
            except IntegrityError:
                raise ValueError(PracticeMessages.ALREADY_APPLIED)

            # Set workflow_state directly — serializer drops it (field not in Meta.fields)
            # External/individual practices start in AWAITING_CONTENT_APPROVAL (manual cycle),
            # catalog practices start in APPLIED (standard cycle).
            if practice.is_external:
                student_practice.workflow_state = StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
                # Assign default documents so student has a document_id for upload
                DocumentHelper.assign_default_documents(student_practice)
            else:
                student_practice.workflow_state = StudentPracticeWorkflowState.APPLIED
                # BL-07/PBUG-BL07-06: výchozí dokumenty MUSÍ vzniknout u KAŽDÉ
                # cesty (katalogový apply dříve žádné nedostal → student nemohl
                # nahrát smlouvu, blokováno S04 E2E). Stejný helper, stejná
                # transakce (metoda je @transaction.atomic), stejná semantika
                # jako u externí/inviti/reapply cesty.
                DocumentHelper.assign_default_documents(student_practice)
            # BL-10/Q2-A: vazba na registraci předmětu (student, subject, year);
            # bez subjectu (triáž) zůstává registration=NULL.
            from student_practices.services import ensure_practice_registration

            student_practice.registration = ensure_practice_registration(user, practice.subject_id, date.today().year)
            student_practice.save(update_fields=["workflow_state", "registration"])

            # Odchozí e-maily až po potvrzení transakce (transaction.on_commit)
            # — při rollbacku (např. pozdější chyba) žádná neodeslaná pošta;
            # in-app řádky zůstávají uvnitř transakce (finding 7).
            transaction.on_commit(lambda: EmailService.notify_org_new_application(student_practice))

            # Notifikace garantovi (subject_manager / garant praxe katedry /
            # fallback profesoři) o nové žádosti — in-app (NEW_APPLICATION_GARANT)
            # + e-mail přes EmailService (odložený na on_commit uvnitř helperu).
            NotificationService.notify_garant_new_application(student_practice)

            if practice.contact_user:
                contact_user = practice.contact_user
                contact_message = f"Student {user.full_name} se přihlásil na vaši nabídku praxe '{practice.title}'."
                NotificationService.create_notification(
                    recipient=contact_user,
                    verb="NEW_APPLICATION",
                    message=contact_message,
                    actor=user,
                    target=student_practice,
                    notification_type=NotificationType.INFO,
                    send_email=False,  # lokalizovaný e-mail už odesílá notify_org_new_application
                )

            ActionLogService.log(
                user=user,
                action_type=ActionLogType.APPLY,
                object_type="StudentPractice",
                object_id=serializer.data.get("student_practice_id"),
                description=f"Student (aktér #{user.pk}) se přihlásil na praxi ID {practice_id}",
            )

            return serializer.data
        else:
            error_msg = "; ".join([f"{k}: {v}" for k, v in serializer.errors.items()])
            raise ValueError(error_msg)

    @staticmethod
    def annotate_awaiting_contract_entered_at(queryset):
        """
        Anotuje čas vstupu do AWAITING_CONTRACT jedním subquery na ActionLog.

        ``StudentPractice.contract_overdue`` pak anotaci použije a seznam
        přihlášek nedělá dotaz na každý řádek (N+1). Používá se pro seznam
        katedry i admin přehled.
        """
        awaiting_contract_transition = (
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=OuterRef("student_practice_id"),
                action_type=ActionLogType.STATE_TRANSITION,
                action_description__contains="-> AWAITING_CONTRACT",
            )
            .order_by("-action_date")
            .values("action_date")[:1]
        )
        return queryset.annotate(
            awaiting_contract_entered_at=Coalesce(Subquery(awaiting_contract_transition), "updated_at"),
        )

    @staticmethod
    def get_practices_by_department(user):
        dept_ids = get_user_department_ids(user)

        if not dept_ids:
            return None

        # Všechny nestornované přihlášky katedry (rozhodnutí 3): garant musí
        # vidět i přihlášky čekající na zasmluvnění/dokumenty a zamítnuté,
        # shodně s admin endpointem. Filtr approval_status=APPROVED by ukázal
        # jen CONTRACTED a dál.
        approved_student_practices = PracticeService.annotate_awaiting_contract_entered_at(
            StudentPractice.objects.filter(
                practice__subject__department_id__in=dept_ids,
                practice__is_cancelled=False,
                is_cancelled=False,
            ).select_related(
                "user",
                "practice",
                "practice__subject",
                "practice__subject__department",
                "practice__employer",
                "practice__contact_user",
            )
        )

        to_approve_offers = Practice.objects.filter(
            subject__department_id__in=dept_ids,
            approval_status=ApprovalStatus.PENDING,
            is_active=True,
            is_cancelled=False,
        ).select_related("subject", "subject__department", "contact_user", "employer")

        # FE-004 / SRS oracle (analysis.txt:2248): schválené (nyní aktivní) nabídky
        # musí zůstat viditelné a spravovatelné v přehledu katedry — nabídka po
        # schválení nesmí z přehledu zmizet. Zahrnuje i uzavřené aktivní nabídky
        # (approval=APPROVED), aby historie zůstala přístupná.
        active_offers = Practice.objects.filter(
            subject__department_id__in=dept_ids,
            approval_status=ApprovalStatus.APPROVED,
            is_cancelled=False,
        ).select_related("subject", "subject__department", "contact_user", "employer")

        return {
            "approved": approved_student_practices,
            "to_approve": to_approve_offers,
            "active": active_offers,
        }

    @staticmethod
    def enrich_contact_user_info(practice_data_list, practices_queryset):
        practice_map = {p.practice_id: p for p in practices_queryset}

        for item in practice_data_list:
            practice_id = item.get("practice_id")
            if practice_id and practice_id in practice_map:
                practice = practice_map[practice_id]
                user = getattr(practice, "contact_user", None)
                if user:
                    item["contact_user_info"] = {
                        "user_id": user.user_id,
                        "username": getattr(user, "username", None),
                        "first_name": getattr(user, "first_name", None),
                        "last_name": getattr(user, "last_name", None),
                        "email": getattr(user, "email", None),
                        "phone": getattr(user, "phone", None),
                    }
                else:
                    item["contact_user_info"] = None
        return practice_data_list

    @staticmethod
    @transaction.atomic
    def transition_practice_state(practice, target_state, actor, reason=None, notify_email: bool = True) -> Practice:
        """
        Validates and executes a transition of the practice workflow state.

        Uses PRACTICE_TRANSITIONS to determine allowed transitions.
        Raises ValueError if the transition is not permitted or the practice is cancelled.

        ``notify_email=False`` potlačí generický e-mail z ``create_notification``
        (používá se tam, kde lokalizovaný e-mail odesílá volající — jeden e-mail
        na akci, A-L1-01).
        """
        practice = Practice.objects.select_for_update().get(pk=practice.pk)
        if practice.is_cancelled:
            raise ValueError("STORNOVANOU_PRAXI_NELZE_MODIFIKOVAT")

        current_state = practice.workflow_state

        # If no state set yet, allow any target state EXCEPT OPEN_FOR_APPLICATIONS
        # (which is always gated by the CONTENT_APPROVED check below).
        if current_state is not None:
            allowed_targets = PRACTICE_TRANSITIONS.get(current_state, [])
            if target_state not in allowed_targets:
                raise ValueError(f"PREVOD_Z_{current_state.name}_DO_{target_state.name}_NENI_POVOLEN")

        # Special validation: OPEN_FOR_APPLICATIONS requires CONTENT_APPROVED
        if target_state == PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
            if current_state != PracticeWorkflowState.CONTENT_APPROVED:
                raise ValueError("OTEVRENI_VYHRADUJE_SCHVALENEMU_OBSAHU")
            practice.is_active = True

        # Přechod přes /transition/ musí být úplná náhrada starého approve:
        # stav schválení obsahu drží approval_status v souladu s workflow.
        if target_state == PracticeWorkflowState.CONTENT_APPROVED:
            practice.approval_status = ApprovalStatus.APPROVED
        elif target_state == PracticeWorkflowState.CONTENT_REJECTED:
            practice.approval_status = ApprovalStatus.REJECTED

        # Návrat k přepracování (CONTENT_REJECTED -> PENDING_CONTENT_APPROVAL):
        # inzerát se vrací do schvalovacího kolečka, takže i starý approval_status
        # musí být PENDING (jinak ho garant neuvidí a approve vrátí ALREADY_APPROVED).
        if target_state == PracticeWorkflowState.PENDING_CONTENT_APPROVAL:
            practice.approval_status = ApprovalStatus.PENDING

        # CLOSED_FOR_APPLICATIONS must set closure metadata (was bypassed).
        # C-05/H-08: ruční uzavření NEmění is_active — nabídka zůstává
        # v přehledu organizace jako „Uzavřeno“ (stejně jako automatické uzavření).
        if target_state == PracticeWorkflowState.CLOSED_FOR_APPLICATIONS:
            practice.closed_for_applications_at = timezone.now()
            practice.closed_reason = ApplicationClosureReason.MANUAL
            practice.is_active = True

        practice.workflow_state = target_state
        practice.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="Practice",
            object_id=practice.pk,
            description=(
                f"Přechod stavu praxe ID {practice.pk}: "
                f"{current_state.name if current_state else 'None'} -> {target_state.name}" + (f" (důvod: {reason})" if reason else "")
            ),
        )

        # --- Send in-app notification ---
        org_contact = practice.contact_user
        if org_contact:
            if target_state == PracticeWorkflowState.CONTENT_APPROVED:
                NotificationService.create_notification(
                    recipient=org_contact,
                    verb="PRACTICE_CONTENT_APPROVED",
                    message=f"Obsah vaší nabídky praxe '{practice.title}' byl schválen.",
                    actor=actor,
                    target=practice,
                    notification_type=NotificationType.SUCCESS,
                    send_email=notify_email,
                )
            elif target_state == PracticeWorkflowState.CONTENT_REJECTED:
                NotificationService.create_notification(
                    recipient=org_contact,
                    verb="PRACTICE_CONTENT_REJECTED",
                    message=f"Obsah vaší nabídky praxe '{practice.title}' byl zamítnut." + (f" Důvod: {reason}" if reason else ""),
                    actor=actor,
                    target=practice,
                    notification_type=NotificationType.ERROR,
                    send_email=notify_email,
                )
            elif target_state == PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
                NotificationService.create_notification(
                    recipient=org_contact,
                    verb="PRACTICE_OPENED",
                    message=f"Vaše nabídka praxe '{practice.title}' byla otevřena pro přihlášky studentů.",
                    actor=actor,
                    target=practice,
                    notification_type=NotificationType.SUCCESS,
                    send_email=notify_email,
                )

        return practice

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def cancel_practice(practice, actor, reason: str) -> Practice:
        """
        Cancels a practice by setting cancellation mixin fields and deactivating it.

        Raises ValueError if already cancelled or reason is empty.
        """
        practice = Practice.objects.select_for_update().get(pk=practice.pk)
        if practice.is_cancelled:
            raise ValueError("PRAXE_JE_JIZ_STORNOVANA")

        if not reason or not reason.strip():
            raise ValueError("DUVOD_STORNA_JE_POVINNY")

        practice.is_cancelled = True
        practice.cancelled_at = timezone.now()
        practice.cancelled_by = actor
        practice.cancellation_reason = reason.strip()
        practice.is_active = False
        practice.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STORNO,
            object_type="Practice",
            object_id=practice.pk,
            description=f"Stornována praxe ID {practice.pk}: {reason.strip()}",
        )

        # --- Notify org contact ---
        org_contact = practice.contact_user
        if org_contact:
            NotificationService.create_notification(
                recipient=org_contact,
                verb="PRACTICE_CANCELLED",
                message=f"Vaše nabídka praxe '{practice.title}' byla zrušena. Důvod: {reason.strip()}",
                actor=actor,
                target=practice,
                notification_type=NotificationType.WARNING,
            )

        # --- Deactivate + notify affected students ---
        from student_practices.services import StudentPracticeService

        affected_sps = StudentPractice.objects.filter(
            practice=practice,
            is_cancelled=False,
        ).select_related("user")
        for sp in affected_sps:
            StudentPracticeService.cancel_student_practice(sp, actor, f"Praxe byla zrušena: {reason.strip()}")

        return practice

    @staticmethod
    @transaction.atomic
    def close_practice_for_applications(practice, reason: ApplicationClosureReason, actor) -> Practice:
        """
        Closes a practice that is currently open for applications.

        Raises ValueError if the practice is cancelled or not currently open for applications.
        """
        practice = Practice.objects.select_for_update().get(pk=practice.pk)
        if practice.is_cancelled:
            raise ValueError("STORNOVANOU_PRAXI_NELZE_MODIFIKOVAT")

        if practice.workflow_state != PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
            raise ValueError("POUZE_OTEVRENY_SBER_LZE_UZAVRIT")

        practice.workflow_state = PracticeWorkflowState.CLOSED_FOR_APPLICATIONS
        practice.closed_for_applications_at = timezone.now()
        practice.closed_reason = reason
        # C-05/H-08: ruční uzavření nechává is_active=True — nabídka zůstává
        # v přehledu organizace jako „Uzavřeno“.
        practice.is_active = True
        practice.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="Practice",
            object_id=practice.pk,
            description=(f"Uzavření sběru přihlášek praxe ID {practice.pk}: z důvodu {reason.name}"),
        )

        org_contact = practice.contact_user
        if org_contact:
            NotificationService.create_notification(
                recipient=org_contact,
                verb="APPLICATIONS_CLOSED",
                message=f"Přihlašování na vaši nabídku '{practice.title}' bylo uzavřeno.",
                actor=actor,
                target=practice,
                notification_type=NotificationType.INFO,
            )

        return practice

    @staticmethod
    def get_organization_practices_queryset(employer_profile):
        return (
            Practice.objects.filter(
                employer=employer_profile,
                is_cancelled=False,
                is_active=True,
            )
            .select_related("subject", "subject__department", "contact_user")
            .annotate(
                approved_count=Count(
                    "student_practices",
                    filter=Q(student_practices__approval_status=ApprovalStatus.APPROVED),
                ),
                pending_count=Count(
                    "student_practices",
                    filter=Q(student_practices__approval_status=ApprovalStatus.PENDING),
                ),
            )
            .order_by("-created_at")
        )
