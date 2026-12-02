import io
import logging
from datetime import date, datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from notifications.models import NotificationType
from notifications.services import EmailService, NotificationService
from rest_framework.exceptions import PermissionDenied
from templates.documents.content_generator import ContentGenerator
from templates.documents.contract_generator import ContractGenerator
from templates.documents.feedback_generator import FeedbackGenerator
from templates.documents.report_generator import ReportGenerator

from api.helpers import can_manage_practice
from api.models import SystemSettings
from practices.models import Practice, PracticeWorkflowState, ProgressStatus
from student_practices.locking import lock_document, lock_student_practice, retry_on_deadlock
from student_practices.messages import StudentPracticeMessages
from student_practices.models import (
    DocumentHelper,
    DocumentStatus,
    DocumentType,
    EmployerInvitation,
    EmployerInvitationStatus,
    PracticeRegistration,
    StudentPractice,
    StudentPracticeWorkflowState,
)
from users.action_log import ActionLogService
from users.constants import ActionLogType
from users.models import (
    ApprovalStatus,
    InvalidStagTicketError,
    OrganizationRole,
    OrganizationUser,
    ProfessorUser,
    StagRoleEnum,
    StudentUser,
)
from users.services import fetch_student_data_from_stag

logger = logging.getLogger(__name__)


def _enter_contracted(sp, actor=None):
    """Fixovat datum zasmluvnění při prvním vstupu do CONTRACTED."""
    if sp.contract_received_date is None:
        sp.contract_received_date = timezone.now()
    return sp


def _notify_contracted(sp, actor):
    """Notifikace studentovi o zasmluvnění + organizaci o alokaci studenta.

    Společná pro potvrzení přijetí smlouvy i schválení smluvního dokumentu.
    """
    practice_title = sp.practice.title if sp.practice else "N/A"
    if sp.user:
        NotificationService.create_notification(
            recipient=sp.user,
            verb="APPLICATION_CONTRACTED",
            message=f"Smlouva k praxi '{practice_title}' byla potvrzena.",
            actor=actor,
            target=sp,
            notification_type=NotificationType.SUCCESS,
        )
    NotificationService.notify_org_allocation(sp)


CONTRACT_BLOCKED_DETAILS = {
    "AXES_INCOMPLETE": "Přijetí smlouvy zaznamenáno, praxe čeká na schválení organizací.",
    "CONTRACT_NOT_APPROVED": "Přijetí smlouvy zaznamenáno, smlouva ještě není nahraná a schválená.",
}

DOCUMENT_REVIEW_BLOCKED_DETAILS = {
    "AXES_INCOMPLETE": "Smlouva byla schválena, praxe ale čeká na schválení organizací.",
    "CAPACITY_FULL": "Smlouva byla schválena, kapacita partnera je ale plně obsazena.",
    "OTHER_DOCUMENTS_REJECTED": "Oprava nepostoupila – jiný dokument je stále zamítnutý.",
}


def _is_school_actor(actor) -> bool:
    """Školní aktér (garant/pedagog) nebo admin — smí zadat datum přijetí smlouvy."""
    return isinstance(actor, ProfessorUser) or bool(getattr(actor, "is_superuser", False) or getattr(actor, "is_staff", False))


def _contract_received_datetime(received_date):
    """Datum fyzického přijetí → aware datetime na začátku dne v lokální TZ."""
    return timezone.make_aware(datetime.combine(received_date, time.min))


def _contract_blocked_reason(sp):
    """Důvod, proč potvrzení smlouvy nevede do CONTRACTED (None = jde)."""
    if not required_approval_axes_hold(sp):
        return "AXES_INCOMPLETE"
    if not contract_document_is_approved(sp):
        return "CONTRACT_NOT_APPROVED"
    return None


def _can_auto_approve_contract(sp, actor) -> bool:
    """Školní potvrzení má ve AWAITING_DOCUMENTS smlouvu ještě schválit."""
    return (
        sp.workflow_state == StudentPracticeWorkflowState.AWAITING_DOCUMENTS
        and _is_school_actor(actor)
        and sp.contract_document is not None
        and bool(sp.contract_document.document)
        and sp.contract_document.status == DocumentStatus.PENDING
    )


def _confirm_result(sp, detail, blocked_reason):
    """Jednotná odpověď confirm-contract."""
    return {
        "detail": detail,
        "contract_received_date": sp.contract_received_date.isoformat() if sp.contract_received_date else None,
        "workflow_state": sp.workflow_state.name if sp.workflow_state else None,
        "blocked_reason": blocked_reason,
    }


def _approve_contract_document_for_confirm(document, student_practice, actor) -> None:
    """Schválí nahraný smluvní dokument při potvrzení přijetí smlouvy.

    Stejné vedlejší efekty jako review dokumentu (e-mail + in-app notifikace
    studentovi + ActionLog DOCUMENT_REVIEW).
    """
    document.status = DocumentStatus.APPROVED
    document.review_note = "Smlouva přijata spolu s potvrzením přijetí smlouvy."
    document.save(update_fields=["status", "review_note"])

    transaction.on_commit(lambda: EmailService.notify_student_document_review(document))
    transaction.on_commit(
        lambda: NotificationService.create_notification(
            recipient=student_practice.user,
            verb="DOCUMENT_REVIEWED",
            message=f"Váš dokument '{document.document_type.name.lower()}' k praxi '{student_practice.practice.title}' byl schválen.",
            actor=actor,
            target=document,
            notification_type=NotificationType.SUCCESS,
        )
    )
    ActionLogService.log(
        user=actor,
        action_type=ActionLogType.DOCUMENT_REVIEW,
        object_type="UploadedDocument",
        object_id=document.pk,
        description=f"Dokument {document.document_type} schválen aktérem #{actor.pk}",
    )


def _record_cancelled_from_state(sp):
    """Uložit původní stav storna pouze při prvním zápisu."""
    if sp.cancelled_from_state is None:
        sp.cancelled_from_state = sp.workflow_state


def _content_rejected_at(sp):
    """Čas posledního přechodu do CONTENT_REJECTED (ActionLog; fallback ``updated_at``)."""
    from users.models import ActionLog

    try:
        log = (
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                action_type=ActionLogType.STATE_TRANSITION,
                action_description__contains="-> CONTENT_REJECTED",
            )
            .order_by("-action_date")
            .first()
        )
    except Exception:
        logger.warning(
            "Nepodařilo se zjistit čas zamítnutí obsahu (ActionLog) pro SP %s — používám updated_at.",
            getattr(sp, "student_practice_id", None),
            exc_info=True,
        )
        log = None

    if log is not None and log.action_date is not None:
        return log.action_date
    return sp.updated_at


def has_new_document_since_content_rejection(sp) -> bool:
    """H-05: byl po zamítnutí obsahu nahrán NOVÝ dokument obsahu praxe?

    Rozhoduje jen ``content_document`` přihlášky: jeho ``uploaded_at`` musí být
    striktně po čase posledního přechodu do CONTENT_REJECTED. Jiné dokumenty
    (smlouva, závěrečná zpráva) ani změny nabídky opětovné odeslání neodemykají;
    novou přílohu individuální praxe řeší formulář z WP-13 (obchází kontrolu
    parametrem ``require_new_document=False``).
    """
    rejected_at = _content_rejected_at(sp)
    if rejected_at is None:
        return False

    document = sp.content_document
    return document is not None and document.uploaded_at is not None and document.uploaded_at > rejected_at


def is_late_submission(sp) -> bool:
    """True, pokud je dokument nahrán po lhůtě odevzdání dokumentace.

    Lhůta se počítá od ukončení praxe (``practice.end_date``, fallback
    ``sp.end_date``) a platí v jakémkoli stavu přihlášky.
    """
    if sp is None:
        return False
    practice = sp.practice if sp.practice_id else None
    end_date = practice.end_date if practice else None
    if end_date is None:
        end_date = sp.end_date
    if end_date is None:
        return False
    deadline_days = SystemSettings.get_solo().documentation_deadline_days
    return timezone.localdate() > end_date + timedelta(days=deadline_days)


SP_TRANSITIONS = {
    StudentPracticeWorkflowState.APPLIED: [
        StudentPracticeWorkflowState.PRELIMINARY_APPROVED,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.PRELIMINARY_APPROVED: [
        StudentPracticeWorkflowState.AWAITING_CONTRACT,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.AWAITING_CONTRACT: [
        StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
        StudentPracticeWorkflowState.CONTRACTED,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.AWAITING_DOCUMENTS: [
        StudentPracticeWorkflowState.CONTRACTED,
        StudentPracticeWorkflowState.DOCUMENTS_REJECTED,
    ],
    StudentPracticeWorkflowState.DOCUMENTS_REJECTED: [
        StudentPracticeWorkflowState.REJECTED,  # T2c: výhradně admin + důvod (guard níže)
        # R-04 (BDD UC13 AC-LC-08, UC15 AC-LM-07): návrat po nahrání opravy
        # (ENDED u závěrečných, AWAITING_DOCUMENTS u smluvních dokumentů) NENÍ
        # generic hrana — provádí ho výhradně upload služba vlastníka
        # (mark_documents_repair_uploaded), aby stav nešel přeskočit bez
        # nového dokumentu. Upload sám nikdy neschvaluje (doklad zůstává PENDING).
    ],
    # DOCUMENTS_RESUBMITTED už nevzniká (R-04); stav a jeho odchozí hrany
    # zůstávají, aby šly dokončit záznamy, které v něm už jsou.
    StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED: [
        StudentPracticeWorkflowState.AWAITING_DOCUMENTS,  # review schválilo (střední cyklus)
        StudentPracticeWorkflowState.ENDED,  # review schválilo (konečné doklady)
        StudentPracticeWorkflowState.DOCUMENTS_REJECTED,  # review zamítlo — smyčka
        StudentPracticeWorkflowState.REJECTED,  # výhradně admin + důvod (guard níže)
    ],
    StudentPracticeWorkflowState.CONTRACTED: [
        StudentPracticeWorkflowState.STARTED,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.STARTED: [
        StudentPracticeWorkflowState.ENDED,
    ],
    StudentPracticeWorkflowState.ENDED: [
        StudentPracticeWorkflowState.COMPLETED,
        StudentPracticeWorkflowState.REJECTED,
        StudentPracticeWorkflowState.DOCUMENTS_REJECTED,
    ],
    StudentPracticeWorkflowState.COMPLETED: [],
    StudentPracticeWorkflowState.REJECTED: [],
}

# MANUAL_SP_TRANSITIONS: transitions for external (manual) practices.
# Derived from SP_TRANSITIONS to avoid duplication — the shared states
# (AWAITING_CONTRACT, AWAITING_DOCUMENTS, DOCUMENTS_REJECTED, CONTRACTED,
#  STARTED, ENDED, COMPLETED, REJECTED) are identical.
# Only APPLIED/PRELIMINARY_APPROVED and the CONTENT_* chain differ.
_MANUAL_BASE = {
    StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL: [
        StudentPracticeWorkflowState.CONTENT_APPROVED,
        StudentPracticeWorkflowState.CONTENT_REJECTED,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.CONTENT_REJECTED: [
        StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL,
        StudentPracticeWorkflowState.REJECTED,
    ],
    StudentPracticeWorkflowState.CONTENT_APPROVED: [
        StudentPracticeWorkflowState.AWAITING_CONTRACT,
        StudentPracticeWorkflowState.CONTRACTED,
        StudentPracticeWorkflowState.REJECTED,
    ],
}

MANUAL_SP_TRANSITIONS = {**_MANUAL_BASE}
# Copy shared states from SP_TRANSITIONS (skip APPLIED and PRELIMINARY_APPROVED
# which have different flow in manual mode).
for _state, _transitions in SP_TRANSITIONS.items():
    if _state in (
        StudentPracticeWorkflowState.AWAITING_CONTRACT,
        StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
        StudentPracticeWorkflowState.DOCUMENTS_REJECTED,
        StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
        StudentPracticeWorkflowState.CONTRACTED,
        StudentPracticeWorkflowState.STARTED,
        StudentPracticeWorkflowState.ENDED,
        StudentPracticeWorkflowState.COMPLETED,
        StudentPracticeWorkflowState.REJECTED,
    ):
        MANUAL_SP_TRANSITIONS[_state] = _transitions


def get_transitions_matrix(sp: StudentPractice) -> dict:
    if sp.practice and getattr(sp.practice, "is_external", False):
        return MANUAL_SP_TRANSITIONS
    return SP_TRANSITIONS


def _assert_no_pending_cancellation(sp):
    if sp.cancellation_requested_at is not None and sp.cancellation_resolved_at is None:
        raise ValueError("Tato přihláška je stornována studentem; storno čeká na vzetí na vědomí garantem.")


def _check_contract_capacity(practice: Practice) -> None:
    """
    Kapacitní kontrola při alokaci.

    Přechod do CONTRACTED je povolen pouze pokud ``approved_count`` (počet
    již alokovaných studentů — CONTRACTED/STARTED/ENDED/COMPLETED) je menší
    než ``practice.available_positions``. Plno → ValueError("CAPACITY_FULL").

    Pozor: pole kapacity je ``available_positions`` (NE ``capacity``).
    """
    if practice is None or practice.available_positions is None:
        return
    # T2a: počítají se jen celková umístění (CONTRACTED/STARTED/ENDED/COMPLETED);
    # stornované ani axis-pending přihlášky se NEPOČÍTAJÍ.
    approved_count = StudentPractice.objects.filter(
        practice=practice,
        is_cancelled=False,
        workflow_state__in=[
            StudentPracticeWorkflowState.CONTRACTED,
            StudentPracticeWorkflowState.STARTED,
            StudentPracticeWorkflowState.ENDED,
            StudentPracticeWorkflowState.COMPLETED,
        ],
    ).count()
    if approved_count >= practice.available_positions:
        raise ValueError("CAPACITY_FULL")


class AxesIncompleteError(ValueError):
    """T1/C06-A: pokus o přechod do CONTRACTED bez obou schvalovacích os.

    Volání služby (přímé i HTTP) transakčně selže dřív, než cokoli uloží;
    HTTP vrstva překládá na ``{"error_code": "AXES_INCOMPLETE"}`` (view).
    """


class ContractDocumentNotApprovedError(ValueError):
    """A-11: pokus o přechod do CONTRACTED bez schváleného smluvního dokumentu.

    Brána běží ve stejném bloku jako ``AxesIncompleteError`` — dřív než
    jakýkoli save/ActionLog/notifikace. HTTP vrstva překládá na
    ``{"error_code": "CONTRACT_NOT_APPROVED"}``. Admin override neexistuje.
    """

    error_code = "CONTRACT_NOT_APPROVED"


def contract_document_is_approved(sp) -> bool:
    """A-11: smluvní dokument existuje a je ve stavu APPROVED."""
    doc = sp.contract_document
    return bool(doc and doc.status == DocumentStatus.APPROVED)


def required_approval_axes_hold(sp) -> bool:
    """
    D-1/F-28: které approval osy musí držet pro vstup do CONTRACTED.

    Externí (individuální) praxe nemá ``EmployerProfile``, takže osa
    zaměstnavatele nikdy nevznikne — partner je doložen garantem schválenou
    smlouvou (A-11) a stačí školní osa. Standardní praxe vyžaduje obě osy.
    """
    if sp.practice is not None and getattr(sp.practice, "is_external", False):
        return bool(sp.school_approved)
    return bool(sp.school_approved) and bool(sp.employer_approved)


def record_own_approval_axis(sp, actor) -> bool:
    """
    T1/C06-A — centrální zápis VLASTNÍ approval osy aktéra.

    - OrganizationUser → ``employer_approved`` (osa zaměstnavatele),
    - StudentUser → žádná osa (T1: receipt-only),
    - škola (ProfessorUser, garant/pedagog; admin = superuser/staff) →
      ``school_approved``,
    - NEZNÁMÁ role → žádná osa (helper NENÍ autorizační kontrola — kdo
      smí přechod, řeší role/scope check; zde se jen nezapisuje cizí osa).

    Nikdy nezapíše cizí osu. Vrací True, pokud jsou po zápisu obě nezávislé
    osy schváleny. Neminí workflow_state ani approval_status — postup do
    CONTRACTED řídí brána v ``transition_student_practice_state`` (služba),
    confirm view a document-review, viz finding 1.
    """
    if isinstance(actor, OrganizationUser):
        sp.employer_approved = True
    elif isinstance(actor, StudentUser):
        pass  # receipt-only (T1)
    elif isinstance(actor, ProfessorUser) or getattr(actor, "is_superuser", False) or getattr(actor, "is_staff", False):
        sp.school_approved = True
    # jinak (neznámá role): žádná osa — helper se nespoléhá jako autorizace
    return bool(sp.school_approved) and bool(sp.employer_approved)


def ensure_practice_registration(student, subject_id, year) -> "PracticeRegistration | None":
    """
    BL-10/Q2-A: get_or_create registrace předmětu (student, subject, year).

    N smluvních vztahů na registraci je neomezených; re-entry po stornu je
    povolen (Q2-A). Vrací None, pokud student nebo subject chybí — řádek SP
    pak zůstává ``registration=NULL`` (Q4-A: manuální triáž, migrace loguje).
    """
    if student is None or subject_id is None:
        return None
    registration, _created = PracticeRegistration.objects.get_or_create(
        student_id=student.pk,
        subject_id=subject_id,
        year=year,
    )
    return registration


def student_has_blocking_cancellation(user, practice) -> bool:
    """
    C03-A + BL-10 + BDD UC05 AC-04: blok nové žádosti, dokud garant nevzal
    na vědomí storno studentem (A-12) — to blokuje studenta CELKOVĚ
    (jakýkoli předmět a rok). Nevyřízené legacy okamžité storno (kaskáda
    zrušení nabídky) blokuje jen stejnou REGISTRACI (student, subject, year —
    identita dle Q2-A); řádky BEZ registration FK (před-backfillem / triáž)
    blokují předmětově (rok-agnosticky) — fail-closed.

    JEDNO volání .filter() (žádný řetězený .filter) — bílé krabice testy
    (practices/tests/test_services.py) mockují přesnou sekvenci volání.
    """
    from django.db.models import Q

    same_registration = Q(
        registration__isnull=False, registration__subject_id=practice.subject_id, registration__year=date.today().year
    ) | Q(registration__isnull=True, practice__subject_id=practice.subject_id)
    return StudentPractice.objects.filter(
        Q(user=user)
        & Q(cancellation_resolved_at__isnull=True)
        & (
            # BDD UC05 AC-04: storno studentem nevzaté na vědomí blokuje jakoukoli novou žádost studenta
            Q(cancellation_requested_at__isnull=False)
            # legacy okamžité storno (kaskáda zrušení nabídky) blokuje jen stejnou registraci
            | (Q(is_cancelled=True) & same_registration)
        )
    ).exists()


def _generate_completion_protocol(sp: StudentPractice) -> None:
    """
    vygeneruje „Protokol o absolvování odborné praxe" (PDF) a uloží
    ho do ``Evaluation.pdf_protokol``, pokud evaluace existuje a protokol je prázdný.

    Download probíhá přes existující mechanismus (``EvaluationSerializer.pdf_protokol``
    URL → servírování z MEDIA_ROOT/storage; dedikovaný endpoint může doplnit později).
    Selhání generování NIKDY nezablokuje samotný přechod do COMPLETED.
    """
    from django.core.files.base import ContentFile

    from student_practices.pdf_service import PDFCompletionProtocolGenerator

    try:
        pdf_bytes = PDFCompletionProtocolGenerator.generate_pdf(sp)
    except Exception:
        logger.exception("Failed to generate completion protocol PDF for SP %s", getattr(sp, "student_practice_id", None))
        return

    evaluation = getattr(sp, "evaluation", None)
    if evaluation is None or evaluation.pdf_protokol:
        # Bez evaluace nebo s již uloženým mentorským protokolem neukládáme (žádný přepis).
        return

    try:
        filename = f"protokol_absolvovani_sp_{sp.student_practice_id}.pdf"
        evaluation.pdf_protokol.save(filename, ContentFile(pdf_bytes), save=True)
    except Exception:
        logger.exception("Failed to store completion protocol PDF for SP %s", sp.student_practice_id)


@retry_on_deadlock
@transaction.atomic
def withdraw_student_practice(sp, actor):
    """
    Student withdraws their application.
    Only allowed in APPLIED or PRELIMINARY_APPROVED state.
    Sets workflow_state to REJECTED.
    """
    sp = lock_student_practice(sp.pk)

    if sp.is_cancelled:
        raise ValueError(StudentPracticeMessages.CANCELLED_CANNOT_MODIFY)

    allowed_states = (
        StudentPracticeWorkflowState.APPLIED,
        StudentPracticeWorkflowState.PRELIMINARY_APPROVED,
    )
    if sp.workflow_state not in allowed_states:
        raise ValueError("Žádost lze stáhnout pouze ve stavu APPLIED nebo PRELIMINARY_APPROVED.")

    old_state = sp.workflow_state
    sp.workflow_state = StudentPracticeWorkflowState.REJECTED
    sp.approval_status = ApprovalStatus.REJECTED
    sp.save()

    # ActionLog
    ActionLogService.log(
        user=actor,
        action_type=ActionLogType.STORNO,
        object_type="StudentPractice",
        object_id=sp.student_practice_id,
        description=(f"Student stáhl žádost ID {sp.student_practice_id}: {old_state.name if old_state else 'None'} -> REJECTED"),
    )

    # Notify garant (subject manager)
    practice = sp.practice
    if practice and practice.subject and practice.subject.subject_manager:
        garant = practice.subject.subject_manager
        NotificationService.create_notification(
            recipient=garant,
            verb="APPLICATION_WITHDRAWN",
            message=f"Student {sp.user.full_name} stáhl svou žádost na praxi '{practice.title}'.",
            actor=actor,
            target=sp,
            notification_type=NotificationType.WARNING,
        )

    # Notify organization contact
    org_contact = getattr(practice, "contact_user", None) if practice else None
    if org_contact:
        NotificationService.create_notification(
            recipient=org_contact,
            verb="APPLICATION_WITHDRAWN",
            message=f"Student {sp.user.full_name} stáhl svou žádost na praxi '{practice.title}'.",
            actor=actor,
            target=sp,
            notification_type=NotificationType.WARNING,
        )

    return sp


def _check_transition_role(actor, from_state, to_state, sp) -> None:
    """
    Validates that the actor has the right role to perform the given transition.

    Rules:
    - StudentUser:     jen CONTENT_REJECTED→AWAITING_CONTENT_APPROVAL — a POUZE
                       na vlastní přihlášce (ownership guard, BE-015). Oprava
                       dokumentů jde výhradně přes upload (R-04), ne generic hranou.
    - OrganizationUser (employer): only from PRELIMINARY_APPROVED → AWAITING_CONTRACT / CONTRACTED / REJECTED
    - Garant/Professor (VY/VK role): all remaining transitions except
                       PRELIMINARY_APPROVED → AWAITING_CONTRACT (rozhodnutí 6:
                       krok schvaluje organizace); zamítnutí zde zůstává povoleno
    - Admin/superuser: any transition

    Raises ValueError if the actor is not authorized.
    Raises PermissionDenied if a student attempts a repair transition on a
    foreign (non-owned) StudentPractice — authorization, not workflow error.
    """
    # Admin / superuser — always allowed
    if getattr(actor, "is_superuser", False):
        return

    # H-04 / R-08: zamítnutí zasmluvněné nebo ukončené praxe je vyhrazeno
    # jen administrátorovi (superuser) — ostatní role odmítnuty stejně jako
    # u nepovolených přechodů (403), dřív než jejich rolové hlášky.
    if (
        from_state in (StudentPracticeWorkflowState.CONTRACTED, StudentPracticeWorkflowState.ENDED)
        and to_state == StudentPracticeWorkflowState.REJECTED
    ):
        raise PermissionDenied("Zamítnutí zasmluvněné nebo ukončené praxe je vyhrazeno administrátorovi.")

    if isinstance(actor, StudentUser):
        allowed = [
            # R-04: oprava dokumentů vede výhradně přes upload vlastníka
            # (DOCUMENTS_REJECTED → ENDED/AWAITING_DOCUMENTS), který provádí
            # upload služba; generic hrana pro studenta neexistuje.
            (StudentPracticeWorkflowState.CONTENT_REJECTED, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL),
        ]
        if (from_state, to_state) not in allowed:
            raise ValueError("Student nemůže provést tento přechod.")
        # Ownership guard (BE-015): opravné přechody jen na vlastní přihlášce.
        # Cizí student je odmítnut dřív, než dojde k jakékoli mutaci.
        if sp.user_id != actor.pk:
            raise PermissionDenied("Přechod je povolen pouze na vlastní přihlášce.")
        return

    if isinstance(actor, OrganizationUser) and hasattr(actor, "employer_profile"):
        # Přímé volání služby musí stejně jako HTTP vrstva ověřit vlastnictví.
        # Externí praxe bez EmployerProfile proto organizaci nepovolí.
        if not actor.employer_profile or sp.practice is None or sp.practice.employer_id != actor.employer_profile.pk:
            raise PermissionDenied("Organizace nemůže měnit přihlášku k cizí praxi.")
        # Organization can only transition from PRELIMINARY_APPROVED
        if from_state != StudentPracticeWorkflowState.PRELIMINARY_APPROVED:
            raise ValueError("Organizace nemůže provést tento přechod.")
        allowed_to = [
            StudentPracticeWorkflowState.AWAITING_CONTRACT,
            StudentPracticeWorkflowState.CONTRACTED,
            StudentPracticeWorkflowState.REJECTED,
        ]
        if to_state not in allowed_to:
            raise ValueError("Organizace nemůže provést tento přechod.")
        return

    # Garant / Professor with VY or VK role — all remaining transitions
    if isinstance(actor, ProfessorUser):
        stag_role = getattr(actor, "stag_role", None)
        is_stag_vy_vk = bool(stag_role and stag_role.role.lower() in (StagRoleEnum.VY, StagRoleEnum.VK))
        if is_stag_vy_vk or getattr(actor, "is_garant_praxe", False):
            # Rozhodnutí 6 (TC-13-07): krok PRELIMINARY_APPROVED →
            # AWAITING_CONTRACT je „kontrola přihlášky organizací“ — garant
            # ani pedagog ho nesmí provést za organizaci. Ostatní přechody
            # garanta (včetně zamítnutí v PRELIMINARY_APPROVED) zůstávají.
            if (
                from_state == StudentPracticeWorkflowState.PRELIMINARY_APPROVED
                and to_state == StudentPracticeWorkflowState.AWAITING_CONTRACT
            ):
                raise ValueError("Přihlášku v tomto stavu schvaluje organizace.")
            return

    # Any other authenticated user (incl. staff without VY/VK) — deny
    raise ValueError("Neoprávněná role pro tento přechod.")


class StudentPracticeService:
    @staticmethod
    def get_transitions_matrix(sp=None):
        return get_transitions_matrix(sp)

    @staticmethod
    @transaction.atomic
    def create_invitations(user, practice_id: int, student_ids: list[int]) -> dict:
        practice = Practice.objects.filter(practice_id=practice_id).first()
        if not practice:
            raise ValueError(StudentPracticeMessages.PRACTICE_NOT_FOUND)

        # Optional: Check if user owns the practice if user is passed
        if hasattr(user, "employer_profile") and practice.employer != user.employer_profile:
            raise ValueError(StudentPracticeMessages.UNAUTHORIZED)

        created_count = 0
        errors = []

        for student_id in student_ids:
            try:
                student = StudentUser.objects.get(pk=student_id)

                # Skip if student already has an active practice for this offer
                if (
                    StudentPractice.objects.filter(
                        practice=practice,
                        user=student,
                        is_cancelled=False,
                    )
                    .exclude(workflow_state=StudentPracticeWorkflowState.REJECTED)
                    .exists()
                ):
                    continue

                # Use get_or_create to avoid race condition on duplicate invitations
                invitation, created = EmployerInvitation.objects.get_or_create(
                    practice=practice,
                    user=student,
                    defaults={
                        "employer": practice.employer,
                        "status": EmployerInvitationStatus.PENDING,
                        "submission_date": date.today(),
                    },
                )
                if created:
                    EmailService.notify_student_invitation(invitation)
                    NotificationService.create_notification(
                        recipient=student,
                        verb="INVITATION_RECEIVED",
                        message=f"Dostali jste pozvánku na praxi '{practice.title}' od organizace {practice.employer.company_name}.",
                        actor=user,
                        target=invitation,
                        notification_type=NotificationType.INFO,
                    )
                    created_count += 1
            except StudentUser.DoesNotExist:
                errors.append(f"Student ID {student_id} neexistuje.")

        ActionLogService.log(
            user=user,
            action_type=ActionLogType.INVITATION_CREATE,
            object_type="EmployerInvitation",
            description=f"Vytvořeno {created_count} pozvánek pro praxi ID {practice_id}",
        )

        return {"created": created_count, "errors": errors}

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def transition_student_practice_state(sp, target_state, actor, reason=None, check_role=True, require_new_document=True):
        """
        Transition a StudentPractice through the workflow state machine.

        Validates the transition against SP_TRANSITIONS, applies side effects
        (approval flags, approval/progress statuses), and logs the action.

        ``check_role=False`` používají interní automatické posuny po již
        autorizovaném review dokumentu (review smí i vyučující předmětu bez
        VY/VK); ostatní guardy, ActionLog i notifikace zůstávají.

        ``require_new_document=False`` vypíná H-05 kontrolu nového dokumentu při
        opětovném odeslání obsahu (používá formulář individuální praxe, který
        dokument nahrává sám v rámci stejné akce).
        """
        # Refetch with row lock to prevent race conditions
        sp = lock_student_practice(sp.pk)

        _assert_no_pending_cancellation(sp)

        if sp.is_cancelled:
            raise ValueError(StudentPracticeMessages.CANCELLED_CANNOT_MODIFY)

        # Role-based authorization check (K1)
        if check_role and sp.workflow_state is not None:
            _check_transition_role(actor, sp.workflow_state, target_state, sp)

        # Only allow initialization from None to APPLIED
        if sp.workflow_state is None:
            if target_state != StudentPracticeWorkflowState.APPLIED:
                raise ValueError(f"Neinicializovana prihlaska — povolen je pouze prechod do APPLIED, ne do {target_state.name}")
            # Finding 4: inicializace existujícího (null-state) záznamu
            # vyžaduje scope (vlastník/rozsah) — cizí aktér → PermissionDenied
            # (403) s nulovou mutací, dřív cokoli zapíšeme.
            from student_practices.utils import user_can_access_student_practice

            if not user_can_access_student_practice(actor, sp):
                raise PermissionDenied("Inicializace cizí přihlášky není povolena.")
            # action role: studenti (opravné páry) ani organizace null→APPLIED
            # nesmí; škola/admin smí (vlastní scope ověřen výše).
            if check_role:
                _check_transition_role(actor, None, target_state, sp)

        allowed = get_transitions_matrix(sp).get(sp.workflow_state)
        if sp.workflow_state is not None and allowed is None:
            raise ValueError(StudentPracticeMessages.TRANSITION_NOT_DEFINED.format(sp.workflow_state))

        if sp.is_cancelled:
            raise ValueError(StudentPracticeMessages.CANCELLED_CANNOT_MODIFY)

        if sp.workflow_state is not None and target_state not in allowed:
            raise ValueError(StudentPracticeMessages.TRANSITION_NOT_ALLOWED.format(sp.workflow_state, target_state))

        # --- T2c: terminální REJECTED z opravného cyklu = výhradně admin + důvod ---
        if (
            sp.workflow_state
            in (
                StudentPracticeWorkflowState.DOCUMENTS_REJECTED,
                StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
            )
            and target_state == StudentPracticeWorkflowState.REJECTED
        ):
            if not (getattr(actor, "is_superuser", False) or getattr(actor, "is_staff", False)):
                raise PermissionDenied("Terminální zamítnutí opravného cyklu je vyhrazeno administrátorovi.")
            if not (reason or "").strip():
                raise ValueError("Pro terminální zamítnutí je povinný důvod.")

        # --- H-05: „znovu odeslat“ po zamítnutí obsahu vyžaduje nový dokument ---
        if (
            require_new_document
            and sp.workflow_state == StudentPracticeWorkflowState.CONTENT_REJECTED
            and target_state == StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
            and isinstance(actor, StudentUser)
            and not has_new_document_since_content_rejection(sp)
        ):
            raise ValueError("Před opětovným odesláním nahrajte opravený dokument.")

        # --- BE-004 / BL-004 / BL-10 Q3: dokončení jen se schválenými hodnotícími podklady ---
        if sp.workflow_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.COMPLETED:
            evaluation = getattr(sp, "evaluation", None)  # OneToOne; chybí → None
            if evaluation is None:
                raise ValueError("Dokončení vyžaduje hodnotící podklady: evaluace nebyla vytvořena.")
            feedback_doc = sp.feedback_document
            if feedback_doc is None or feedback_doc.status != DocumentStatus.APPROVED:
                raise ValueError("Dokončení vyžaduje schválené hodnotící podklady: dokument FEEDBACK není schválen.")
            # BL-10/Q3-A (I5): dokončení vyžaduje evaluace VŠECH vztahů
            # registrace; stornované vztahy se nepočítají (Q1-A). Řádky bez
            # registration FK (legacy/triáž) mají jen per-SP gate výše.
            # MAJOR-1 gate round: JEDNO SQL přes reverse-OneToOne isnull —
            # žádný N+1 fetch per vztah (Q2-A povoluje neomezené N).
            if sp.registration_id is not None:
                missing = list(
                    sp.registration.relationships.filter(
                        is_cancelled=False,
                        evaluation__isnull=True,
                    ).values_list("pk", flat=True)
                )
                if missing:
                    raise ValueError(
                        "Dokončení vyžaduje schválené hodnotící podklady VŠECH vztahů registrace "
                        f"(BL-10/Q3-A) — chybí evaluace vztahů: {missing}."
                    )

        # --- C19-B/T2c (legacy): z DOCUMENTS_RESUBMITTED smí review posunout
        # JEN se schváleným review dokumentu — stav už sice nevzniká (R-04),
        # ale existující záznamy v něm musí jít dokončit. ---
        if sp.workflow_state == StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED and target_state in (
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
            StudentPracticeWorkflowState.ENDED,
        ):
            linked_docs = [doc for doc in (sp.contract_document, sp.content_document, sp.feedback_document) if doc is not None]
            if not linked_docs:
                raise ValueError("Opravný přechod vyžaduje dokumenty k review — žádný dokument není připojen.")
            if any(doc.status == DocumentStatus.REJECTED for doc in linked_docs):
                raise ValueError("Opravný přechod blokuje zamítnutý dokument — nejprve proveďte review dokumentů.")
            # Finding 5 (round 3): PŘÍSNÁ varianta — postup vyžaduje, aby byl
            # SCHVÁLEN každý připojený dokument (historický APPROVED stav
            # opraveného dokladu se při re-uploadu resetuje na PENDING, takže
            # staré schválení nemůže uspokojit precondition za opravu).
            # Upload ≠ approval; zbytkové PENDING doklady musí review
            # explicitně schválit dřív, než smyčka popojede dál.
            # Do ENDED se jde kvůli závěrečnému (FEEDBACK) dokumentu — ten musí být
            # schválený. Ostatní dokumenty jen nesmí být zamítnuté (kontrakt/content
            # mohou zůstat PENDING, jinak by opravný cyklus na reálných datech nikdy neskončil).
            if target_state == StudentPracticeWorkflowState.ENDED:
                # Do ENDED se jde kvůli závěrečné dokumentaci — ta musí být schválená.
                if sp.feedback_document is None or sp.feedback_document.status != DocumentStatus.APPROVED:
                    raise ValueError("Opravný přechod do ENDED vyžaduje schválený závěrečný (FEEDBACK) dokument.")
            elif not any(doc.status == DocumentStatus.APPROVED for doc in linked_docs):
                # Do AWAITING_DOCUMENTS se jde po schválení opravovaného dokladu.
                raise ValueError("Opravný přechod vyžaduje schválený opravovaný dokument.")

        # --- Side effects per transition ---
        if sp.workflow_state == StudentPracticeWorkflowState.APPLIED and target_state == StudentPracticeWorkflowState.PRELIMINARY_APPROVED:
            # Alokace nesmí překročit kapacitu partnera — stejná
            # kontrola (4 stavy) jako u CONTRACTED, pod zámkem praxe.
            if sp.practice_id:
                locked_practice = Practice.objects.select_for_update().get(pk=sp.practice_id)
                _check_contract_capacity(locked_practice)
            sp.school_approved = True
            ActionLogService.log(
                user=actor,
                action_type=ActionLogType.APPROVE,
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                description=(
                    f"Katedra schválila přihlášku ID {sp.student_practice_id} "
                    f"(přechod {StudentPracticeWorkflowState.APPLIED.name} -> "
                    f"{StudentPracticeWorkflowState.PRELIMINARY_APPROVED.name})"
                ),
            )

        elif (
            sp.workflow_state == StudentPracticeWorkflowState.PRELIMINARY_APPROVED
            and target_state == StudentPracticeWorkflowState.AWAITING_CONTRACT
        ):
            # Schválení organizací (FE používá tento přechod): zapíše se jen VLASTNÍ osa aktéra.
            record_own_approval_axis(sp, actor)

        elif (
            sp.workflow_state in (StudentPracticeWorkflowState.APPLIED, StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
            and target_state == StudentPracticeWorkflowState.REJECTED
        ):
            sp.approval_status = ApprovalStatus.REJECTED
            ActionLogService.log(
                user=actor,
                action_type=ActionLogType.REJECT,
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                description=(
                    f"Přihláška ID {sp.student_practice_id} zamítnuta "
                    f"(přechod {sp.workflow_state.name} -> "
                    f"{StudentPracticeWorkflowState.REJECTED.name})"
                ),
            )

        elif (
            sp.workflow_state == StudentPracticeWorkflowState.PRELIMINARY_APPROVED
            and target_state == StudentPracticeWorkflowState.CONTRACTED
        ):
            # For external practices, employer info must exist before CONTRACTED state
            practice = sp.practice
            if practice.is_external and practice.external_employer is None:
                raise ValueError(StudentPracticeMessages.EXTERNAL_PRACTICE_REQUIRES_EMPLOYER)

            # T1/C06-A: žádné forcování obou os — viz jediná brána níže.
            sp.approval_status = ApprovalStatus.APPROVED

        elif (
            sp.workflow_state == StudentPracticeWorkflowState.AWAITING_CONTRACT and target_state == StudentPracticeWorkflowState.CONTRACTED
        ):
            # Kapacita se kontroluje až v jediné bráně níže (osa → dokument → kapacita).
            # T1/C06-A: žádné forcování obou os — viz jediná brána níže.
            sp.approval_status = ApprovalStatus.APPROVED

        elif sp.workflow_state == StudentPracticeWorkflowState.CONTRACTED and target_state == StudentPracticeWorkflowState.STARTED:
            sp.progress_status = ProgressStatus.IN_PROGRESS

        elif sp.workflow_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.COMPLETED:
            sp.progress_status = ProgressStatus.COMPLETED

        elif sp.workflow_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.REJECTED:
            sp.approval_status = ApprovalStatus.REJECTED
            ActionLogService.log(
                user=actor,
                action_type=ActionLogType.REJECT,
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                description=(
                    f"Praxe ID {sp.student_practice_id} nebyla úspěšně dokončena "
                    f"(přechod {StudentPracticeWorkflowState.ENDED.name} -> "
                    f"{StudentPracticeWorkflowState.REJECTED.name})"
                ),
            )

        # ---: Document guard for external practice content approval ---
        if (
            sp.workflow_state == StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
            and target_state == StudentPracticeWorkflowState.CONTENT_APPROVED
        ):
            if not sp.content_document or not sp.content_document.document:
                raise ValueError("Pro schválení obsahu je nutné nejprve nahrát dokument.")

        # --- T1/C06-A (finding 1, round 3): JEDINÁ osa-zápis + postupová
        # brána pro KAŽDOU generic cestu do CONTRACTED — zápis jen VLASTNÍ
        # osy aktéra (nikdy cizí) a POSTUP JEN PŘI OBOU OSÁCH. Chybí-li
        # druhá osa → AxesIncompleteError transakčně, dřív jakéhokoli
        # save/ActionLog/notifikace (HTTP view překládá na AXES_INCOMPLETE).
        # Kapacita pod stejným lockem níže. ---
        if target_state == StudentPracticeWorkflowState.CONTRACTED and sp.workflow_state != StudentPracticeWorkflowState.CONTRACTED:
            record_own_approval_axis(sp, actor)
            if not required_approval_axes_hold(sp):
                if sp.practice is not None and getattr(sp.practice, "is_external", False):
                    required_axes = (("school", sp.school_approved),)
                else:
                    required_axes = (("school", sp.school_approved), ("employer", sp.employer_approved))
                missing = [label for label, holds in required_axes if not holds]
                raise AxesIncompleteError(
                    "AXES_INCOMPLETE: Přechod do CONTRACTED vyžaduje obě nezávislé "
                    f"schvalovací osy (T1/C06-A) — chybí osa: {', '.join(missing)}."
                )
            # A-11: bez schválené smlouvy se do CONTRACTED nejde nikdy (žádný override).
            if not contract_document_is_approved(sp):
                raise ContractDocumentNotApprovedError("CONTRACT_NOT_APPROVED: Přechod do CONTRACTED vyžaduje schválený smluvní dokument.")

        # --- T2a/BE-005: jediná kapacitní brána pro KAŽDOU generic cestu
        # do CONTRACTED (AWAITING_DOCUMENTS, CONTENT_APPROVED, externí větve…);
        # AWAITING_CONTRACT větev výše kontroluje stejně (select_for_update). ---
        if target_state == StudentPracticeWorkflowState.CONTRACTED and sp.workflow_state != StudentPracticeWorkflowState.CONTRACTED:
            if sp.practice_id:
                locked_practice = Practice.objects.select_for_update().get(pk=sp.practice_id)
                _check_contract_capacity(locked_practice)
            # Kompatibilní approval_status po úspěšném vstupu do CONTRACTED (všechny cesty).
            sp.approval_status = ApprovalStatus.APPROVED

        # --- Apply new workflow state ---
        old_state = sp.workflow_state
        if target_state in (
            StudentPracticeWorkflowState.REJECTED,
            StudentPracticeWorkflowState.CONTENT_REJECTED,
        ):
            sp.rejection_reason = (reason or "").strip()
        if target_state == StudentPracticeWorkflowState.CONTRACTED:
            _enter_contracted(sp, actor)
        sp.workflow_state = target_state
        sp.save()

        # ---: při přechodu do COMPLETED vygeneruj
        # „Protokol o absolvování odborné praxe" (PDF) ---
        if old_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.COMPLETED:
            _generate_completion_protocol(sp)

        # --- R-10/WP-15: po ukončení individuální praxe oslov externího
        # mentora (bez účtu) podepsaným odkazem; e-mail až po commitu. ---
        if old_state != StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.ENDED:
            from student_practices.external_evaluation import schedule_external_evaluation_email

            schedule_external_evaluation_email(sp)

        # --- Log state transition ---
        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Změna stavu přihlášky ID {sp.student_practice_id}: "
                f"{old_state.name if old_state is not None else 'vytvoření'} -> {target_state.name} "
                f"({reason or 'bez důvodu'})"
            ),
        )

        # --- Send in-app notification ---
        student = sp.user
        practice_title = sp.practice.title if sp.practice else "N/A"

        # Transition-specific notifications (check both old_state and target_state)
        if (
            old_state == StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
            and target_state == StudentPracticeWorkflowState.CONTENT_APPROVED
        ):
            EmailService.notify_student_content_approved(sp)
            NotificationService.create_notification(
                recipient=student,
                verb="CONTENT_APPROVED",
                message=f"Obsah praxe '{practice_title}' byl schválen garantem.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif (
            old_state == StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
            and target_state == StudentPracticeWorkflowState.CONTENT_REJECTED
        ):
            EmailService.notify_student_content_rejected(sp, reason or "")
            NotificationService.create_notification(
                recipient=student,
                verb="CONTENT_REJECTED",
                message=f"Obsah praxe '{practice_title}' byl zamítnut." + (f" Důvod: {reason}" if reason else ""),
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif (
            old_state == StudentPracticeWorkflowState.CONTENT_REJECTED
            and target_state == StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL
        ):
            # Notify professor/garant that content was re-submitted for approval
            EmailService.notify_professor_content_approval(sp)
            garant = sp.practice.subject.subject_manager if sp.practice and sp.practice.subject else None
            if garant:
                NotificationService.create_notification(
                    recipient=garant,
                    verb="CONTENT_RESUBMITTED",
                    message=f"Student {student.full_name} znovu odeslal obsah praxe '{practice_title}' ke schválení.",
                    actor=actor,
                    target=sp,
                    notification_type=NotificationType.INFO,
                )
        elif (
            old_state in (StudentPracticeWorkflowState.APPLIED, StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
            and target_state == StudentPracticeWorkflowState.AWAITING_CONTRACT
        ):
            EmailService.notify_student_awaiting_contract(sp)
            NotificationService.create_notification(
                recipient=student,
                verb="AWAITING_CONTRACT",
                message=f"Byla zahájena příprava smlouvy k praxi '{practice_title}'.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.INFO,
            )
        elif (
            old_state == StudentPracticeWorkflowState.AWAITING_CONTRACT and target_state == StudentPracticeWorkflowState.AWAITING_DOCUMENTS
        ):
            EmailService.notify_student_awaiting_documents(sp)
            NotificationService.create_notification(
                recipient=student,
                verb="AWAITING_DOCUMENTS",
                message=f"Žádáme o nahrání dokumentů k praxi '{practice_title}'.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.INFO,
            )
        elif (
            old_state == StudentPracticeWorkflowState.AWAITING_DOCUMENTS and target_state == StudentPracticeWorkflowState.DOCUMENTS_REJECTED
        ):
            EmailService.notify_student_documents_rejected(sp, reason or "")
            NotificationService.create_notification(
                recipient=student,
                verb="DOCUMENTS_REJECTED",
                message=f"Dokumenty k praxi '{practice_title}' byly zamítnuty." + (f" Důvod: {reason}" if reason else ""),
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif old_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.DOCUMENTS_REJECTED:
            NotificationService.create_notification(
                recipient=student,
                verb="DOCUMENTS_REJECTED",
                message=f"Finální dokumenty k praxi '{practice_title}' byly zamítnuty." + (f" Důvod: {reason}" if reason else ""),
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif (
            old_state == StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED
            and target_state == StudentPracticeWorkflowState.DOCUMENTS_REJECTED
        ):
            # T2c: review zamítlo opravné dokumenty → smyčka pokračuje
            NotificationService.create_notification(
                recipient=student,
                verb="DOCUMENTS_REJECTED",
                message=f"Opravné dokumenty k praxi '{practice_title}' byly zamítnuty." + (f" Důvod: {reason}" if reason else ""),
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif old_state == StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED and target_state in (
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
            StudentPracticeWorkflowState.ENDED,
        ):
            # T2c: review schválilo opravné dokumenty → pokračování cyklu
            NotificationService.create_notification(
                recipient=student,
                verb="DOCUMENTS_RESUBMITTED_APPROVED",
                message=f"Opravné dokumenty k praxi '{practice_title}' byly schváleny.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif old_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.COMPLETED:
            NotificationService.create_notification(
                recipient=student,
                verb="PRACTICE_COMPLETED",
                message=f"Praxe '{practice_title}' dokončena, zápočet udělen.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif old_state == StudentPracticeWorkflowState.ENDED and target_state == StudentPracticeWorkflowState.REJECTED:
            NotificationService.create_notification(
                recipient=student,
                verb="PRACTICE_FAILED",
                message=f"Praxe '{practice_title}' nebyla úspěšně dokončena (Nesplněno).",
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif old_state == StudentPracticeWorkflowState.AWAITING_DOCUMENTS and target_state == StudentPracticeWorkflowState.CONTRACTED:
            NotificationService.create_notification(
                recipient=student,
                verb="APPLICATION_CONTRACTED",
                message=f"Smlouva k praxi '{practice_title}' byla potvrzena.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif old_state == StudentPracticeWorkflowState.AWAITING_CONTRACT and target_state == StudentPracticeWorkflowState.CONTRACTED:
            # notifikace organizaci o alokaci studenta (verb ALLOCATION_ORG)
            NotificationService.notify_org_allocation(sp)
            NotificationService.create_notification(
                recipient=student,
                verb="APPLICATION_CONTRACTED",
                message=f"Smlouva k praxi '{practice_title}' byla potvrzena.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )

        # Generic target-state-based notifications (fallback)
        elif target_state == StudentPracticeWorkflowState.PRELIMINARY_APPROVED:
            NotificationService.create_notification(
                recipient=student,
                verb="APPLICATION_PRE_APPROVED",
                message=f"Vaše přihláška na praxi '{practice_title}' byla předběžně schválena školou.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
            # Organizace musí dostat in-app notifikaci, že
            # přihláška čeká na její schválení (ne že už je „Zasmluvněno“).
            # Příjemce: practice.contact_user, jinak vlastník EmployerProfile.
            org_recipient = None
            practice = sp.practice
            if practice is not None:
                org_recipient = practice.contact_user
                if org_recipient is None and practice.employer is not None:
                    org_recipient = practice.employer.organization_users.filter(organization_role=OrganizationRole.OWNER).first()
            if org_recipient is not None:
                student_name = student.full_name if student else "N/A"
                NotificationService.create_notification(
                    recipient=org_recipient,
                    verb="ALLOCATION_ORG",
                    message=(f"Přihláška studenta {student_name} na praxi '{practice_title}' čeká na schválení organizací."),
                    actor=actor,
                    target=sp,
                    notification_type=NotificationType.INFO,
                    send_email=False,
                )
        elif target_state == StudentPracticeWorkflowState.REJECTED:
            NotificationService.create_notification(
                recipient=student,
                verb="APPLICATION_REJECTED",
                message=f"Vaše přihláška na praxi '{practice_title}' byla zamítnuta." + (f" Důvod: {reason}" if reason else ""),
                actor=actor,
                target=sp,
                notification_type=NotificationType.ERROR,
            )
        elif target_state == StudentPracticeWorkflowState.CONTRACTED:
            NotificationService.create_notification(
                recipient=student,
                verb="APPLICATION_CONTRACTED",
                message=f"Vaše přihláška na praxi '{practice_title}' byla plně schválena. Nyní nahrajte požadované dokumenty.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif target_state == StudentPracticeWorkflowState.STARTED:
            NotificationService.create_notification(
                recipient=student,
                verb="PRACTICE_STARTED",
                message=f"Vaše praxe '{practice_title}' byla spuštěna.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )
        elif target_state == StudentPracticeWorkflowState.COMPLETED:
            NotificationService.create_notification(
                recipient=student,
                verb="PRACTICE_COMPLETED",
                message=f"Vaše praxe '{practice_title}' byla úspěšně dokončena.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.SUCCESS,
            )

        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def process_invitation_approval(user, invitation_id, action):
        """
        Process the approval or rejection of an employer invitation.
        """
        try:
            invitation = EmployerInvitation.objects.select_for_update().get(invitation_id=invitation_id, user=user)
        except EmployerInvitation.DoesNotExist:
            raise ValueError(StudentPracticeMessages.INVITATION_NOT_FOUND)

        if invitation.status != EmployerInvitationStatus.PENDING:
            raise ValueError(StudentPracticeMessages.INVITATION_PROCESSED)

        if action == "accept":
            practice = invitation.practice

            # Uzámknutí parent praxe (stejný vzor jako apply_student_practice)
            # — všechny guardy běží PŘED označením pozvánky a vytvořením SP.
            if practice is not None:
                practice = Practice.objects.select_for_update().get(pk=practice.pk)

            # Validate practice is active and open for applications
            if not practice.is_active:
                raise ValueError(StudentPracticeMessages.PRACTICE_NOT_FOUND_OR_INACTIVE)
            if practice.workflow_state is not None and practice.workflow_state != PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
                raise ValueError(StudentPracticeMessages.APPLICATIONS_CLOSED)

            # Capacity check — T2a: počítají se jen celková umístění
            if practice.available_positions is not None:
                active_count = StudentPractice.objects.filter(
                    practice=practice,
                    is_cancelled=False,
                    workflow_state__in=[
                        StudentPracticeWorkflowState.CONTRACTED,
                        StudentPracticeWorkflowState.STARTED,
                        StudentPracticeWorkflowState.ENDED,
                        StudentPracticeWorkflowState.COMPLETED,
                    ],
                ).count()
                if active_count >= practice.available_positions:
                    raise ValueError(StudentPracticeMessages.CAPACITY_FULL)

            # C03-A (finding 3): nevyřešené storno stejné registrace
            # (student+subject) blokuje přijetí pozvánky — stejná kanonická
            # hláška jako apply/reapply; žádná mutace při odmítnutí.
            if student_has_blocking_cancellation(user, practice):
                raise ValueError("Nelze podat novou žádost, dokud není storno vyřešeno")

            # Duplicate check
            if (
                StudentPractice.objects.filter(practice=practice, user=user, is_cancelled=False)
                .exclude(approval_status=ApprovalStatus.REJECTED)
                .exists()
            ):
                raise ValueError(StudentPracticeMessages.ALREADY_HAS_ACTIVE_APPLICATION)

            invitation.status = EmployerInvitationStatus.ACCEPTED
            invitation.save()

            try:
                student_practice = StudentPractice.objects.create(
                    user=user,
                    practice=practice,
                    application_date=date.today(),
                    workflow_state=StudentPracticeWorkflowState.APPLIED,
                    approval_status=ApprovalStatus.PENDING,  # Still pending school's approval
                    progress_status=ProgressStatus.NOT_STARTED,
                    hours_completed=0,
                    start_date=practice.start_date,
                    end_date=practice.end_date,
                    year=date.today().year,
                    employer_approved=True,
                    school_approved=False,
                    # BL-10/Q2-A: vazba na registraci předmětu (student, subject, year)
                    registration=ensure_practice_registration(user, practice.subject_id, date.today().year),
                )
            except IntegrityError:
                raise ValueError(StudentPracticeMessages.ALREADY_HAS_ACTIVE_APPLICATION)

            # Explicitly generate default documents
            DocumentHelper.assign_default_documents(student_practice)

            ActionLogService.log(
                user=user,
                action_type=ActionLogType.INVITATION_ACCEPT,
                object_type="StudentPractice",
                object_id=student_practice.student_practice_id,
                description=f"Student (aktér #{user.pk}) přijal pozvánku na praxi ID {invitation.practice_id}",
            )

            return {
                "detail": StudentPracticeMessages.INVITATION_ACCEPTED,
                "student_practice_id": student_practice.student_practice_id,
            }

        elif action == "reject":
            invitation.status = EmployerInvitationStatus.REJECTED
            invitation.save()

            ActionLogService.log(
                user=user,
                action_type=ActionLogType.INVITATION_REJECT,
                object_type="EmployerInvitation",
                object_id=invitation.invitation_id,
                description=f"Student (aktér #{user.pk}) odmítl pozvánku na praxi ID {invitation.practice_id}",
            )

            return {"detail": StudentPracticeMessages.INVITATION_REJECTED}

        raise ValueError(StudentPracticeMessages.INVALID_ACTION)

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def submit_cancellation_request(sp, actor, reason: str):
        """
        A-12 (BDD UC05 AC-02): student žádostí praxi OKAMŽITĚ stornuje.

        Jedna transakce se zámkem řádku: ``cancel_student_practice`` nastaví ``is_cancelled``,
        ``cancelled_from_state`` a ``cancellation_reason`` (kapacita se tím uvolní), zapíše audit
        a po commitu notifikuje garanta. ``cancellation_requested_at`` zároveň označí storno
        z podnětu studenta, které blokuje novou žádost, dokud ho garant nevezme na vědomí
        (``resolve_cancellation``). Storno je nevratné (RF-16).
        """
        sp = lock_student_practice(sp.pk)

        if sp.is_cancelled:
            raise ValueError(StudentPracticeMessages.ALREADY_CANCELLED)
        if sp.workflow_state == StudentPracticeWorkflowState.COMPLETED:
            raise ValueError("Storno nelze požadovat u již dokončené praxe (COMPLETED).")
        if sp.workflow_state == StudentPracticeWorkflowState.REJECTED:
            raise ValueError("Storno nelze požadovat u zamítnuté přihlášky.")

        sp = StudentPracticeService.cancel_student_practice(sp=sp, actor=actor, reason=reason)
        sp.cancellation_requested_at = sp.cancelled_at
        sp.cancellation_resolved_at = None
        sp.save(update_fields=["cancellation_requested_at", "cancellation_resolved_at"])
        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def cancel_student_practice(sp, actor, reason: str):
        """
        Cancel (storno) a StudentPractice.

        Marks the practice as cancelled with full audit trail and sets
        the old-style statuses to REJECTED / CANCELLED respectively.
        """
        # Refetch with row lock to prevent race conditions
        sp = lock_student_practice(sp.pk)

        if sp.is_cancelled:
            raise ValueError(StudentPracticeMessages.ALREADY_CANCELLED)

        if sp.workflow_state == StudentPracticeWorkflowState.COMPLETED:
            raise ValueError("Storno nelze provést u již dokončené praxe (COMPLETED).")

        if not reason or not reason.strip():
            raise ValueError(StudentPracticeMessages.CANCELLATION_REASON_REQUIRED)

        # ulož původní název stavu do auditního záznamu
        old_state_name = sp.workflow_state.name if sp.workflow_state is not None else "None"
        sp.cancelled_from_state = sp.workflow_state
        _record_cancelled_from_state(sp)

        sp.is_cancelled = True
        sp.cancelled_at = timezone.now()
        sp.cancelled_by = actor
        sp.cancellation_reason = reason.strip()

        sp.approval_status = ApprovalStatus.REJECTED
        sp.progress_status = ProgressStatus.CANCELLED

        # CR: Mark workflow as cancelled — use is_cancelled flag to derive status
        # (is_cancelled=True takes precedence over workflow_state in workflow_status property)
        sp.workflow_state = None

        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STORNO,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Stornovaná přihláška ID {sp.student_practice_id} (původní stav: {old_state_name}); "
                f"datum: {sp.cancelled_at.date().isoformat()}; důvod: {sp.cancellation_reason}"
            ),
        )

        # --- Notify student ---
        if sp.user:
            NotificationService.create_notification(
                recipient=sp.user,
                verb="APPLICATION_CANCELLED",
                message=f"Vaše přihláška na praxi '{sp.practice.title}' byla zrušena. Důvod: {reason.strip()}",
                actor=actor,
                target=sp,
                notification_type=NotificationType.WARNING,
                send_email=False,
            )

        # --- Notify org contact if applicable ---
        practice = sp.practice
        org_contact = getattr(practice, "contact_user", None) if practice else None
        if org_contact:
            student_name = sp.user.full_name if sp.user else "Neznámý student"
            NotificationService.create_notification(
                recipient=org_contact,
                verb="APPLICATION_CANCELLED_ORG",
                message=f"Přihláška studenta {student_name} na praxi '{sp.practice.title}' byla zrušena. Důvod: {reason.strip()}",
                actor=actor,
                target=sp,
                notification_type=NotificationType.WARNING,
                send_email=False,
            )

        # --- Send email notifications ---
        if sp.user:
            transaction.on_commit(lambda: EmailService.notify_student_cancellation(sp.user, sp, reason.strip()))
        if org_contact and practice and practice.employer:
            transaction.on_commit(lambda: EmailService.notify_org_cancellation(practice.employer, sp, reason.strip()))

        # --- notifikace garantovi (verb CANCELLATION_GARANT) ---
        transaction.on_commit(lambda: NotificationService.notify_garant_cancellation(sp))

        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def transition_to_awaiting_documents_after_contract_upload(sp, actor):
        """
        po úspěšném nahrání smluvního dokumentu (typ CONTRACT)
        ze stavu AWAITING_CONTRACT automaticky přechod do AWAITING_DOCUMENTS
        (atomicky + ActionLog). Student nemá roli na state machine přechod —
        proto se provádí zde, v upload endpointu.
        """
        sp = lock_student_practice(sp.pk)
        if sp.is_cancelled or sp.workflow_state != StudentPracticeWorkflowState.AWAITING_CONTRACT:
            return sp

        old_state = sp.workflow_state
        sp.workflow_state = StudentPracticeWorkflowState.AWAITING_DOCUMENTS
        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Automaticky přechod po uploadu smluvního dokumentu ID "
                f"{sp.student_practice_id}: {old_state.name} -> "
                f"{StudentPracticeWorkflowState.AWAITING_DOCUMENTS.name}"
            ),
        )

        student = sp.user
        practice_title = sp.practice.title if sp.practice else "N/A"
        EmailService.notify_student_awaiting_documents(sp)
        if student:
            NotificationService.create_notification(
                recipient=student,
                verb="AWAITING_DOCUMENTS",
                message=f"Žádáme o nahrání dokumentů k praxi '{practice_title}'.",
                actor=actor,
                target=sp,
                notification_type=NotificationType.INFO,
            )

        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def resolve_cancellation(sp, actor):
        """
        „Vzít na vědomí“ storno (A-12): nastaví ``cancellation_resolved_at`` a tím
        uvolní blokaci nové žádosti studenta. Storno samo zůstává (nevratné, RF-16);
        rozhodnutí o jeho zamítnutí neexistuje.
        """
        sp = lock_student_practice(sp.pk)

        if not sp.is_cancelled:
            raise ValueError("Přihláška není stornovaná — není co řešit.")
        if sp.cancellation_resolved_at is not None:
            raise ValueError("Storno je již vyřešeno.")

        sp.cancellation_resolved_at = timezone.now()
        sp.save(update_fields=["cancellation_resolved_at"])
        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATUS_CHANGE,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Garant vzal na vědomí storno přihlášky ID {sp.student_practice_id} aktérem #{actor.pk}",
        )
        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def reapply_to_practice(student, practice_id: int):
        """
        Re-apply a student to a practice (creates a fresh StudentPractice).

        Validates that the practice exists, is active, not cancelled,
        accepting applications, has capacity, and that the student does
        not already have an active (non-cancelled, non-rejected) application.
        """
        # Refetch practice with row lock to prevent capacity race conditions
        practice = Practice.objects.select_for_update().filter(practice_id=practice_id).first()
        if not practice or not practice.is_active:
            raise ValueError(StudentPracticeMessages.PRACTICE_NOT_FOUND_OR_INACTIVE)

        if practice.is_cancelled:
            raise ValueError(StudentPracticeMessages.PRACTICE_CANCELLED)

        if practice.workflow_state is not None and practice.workflow_state != PracticeWorkflowState.OPEN_FOR_APPLICATIONS:
            raise ValueError(StudentPracticeMessages.APPLICATIONS_CLOSED)

        # storno studentem nevzaté na vědomí NEBO nevyřešené storno blokuje novou žádost
        # pro stejnou registraci (C03-A; shodná kontrola jako v
        # practices/services.py apply_student_practice).
        if student_has_blocking_cancellation(student, practice):
            # Kanonická hláška — stejná jako v apply_student_practice.
            raise ValueError("Nelze podat novou žádost, dokud není storno vyřešeno")

        # Reject if an active (non-cancelled, non-rejected) StudentPractice already exists
        existing = (
            StudentPractice.objects.filter(
                user=student,
                practice=practice,
                is_cancelled=False,
            )
            .exclude(
                approval_status=ApprovalStatus.REJECTED,
            )
            .first()
        )
        if existing is not None:
            raise ValueError(StudentPracticeMessages.ALREADY_HAS_ACTIVE_APPLICATION)

        # Check capacity — T2a: počítají se jen celková umístění
        if practice.available_positions is not None:
            active_count = StudentPractice.objects.filter(
                practice=practice,
                is_cancelled=False,
                workflow_state__in=[
                    StudentPracticeWorkflowState.CONTRACTED,
                    StudentPracticeWorkflowState.STARTED,
                    StudentPracticeWorkflowState.ENDED,
                    StudentPracticeWorkflowState.COMPLETED,
                ],
            ).count()
            if active_count >= practice.available_positions:
                raise ValueError(StudentPracticeMessages.CAPACITY_FULL)

        sp = StudentPractice.objects.create(
            user=student,
            practice=practice,
            application_date=date.today(),
            workflow_state=StudentPracticeWorkflowState.APPLIED,
            approval_status=ApprovalStatus.PENDING,
            progress_status=ProgressStatus.NOT_STARTED,
            hours_completed=0,
            year=date.today().year,
            start_date=practice.start_date,
            end_date=practice.end_date,
            # BL-10/Q2-A: vazba na registraci předmětu (student, subject, year)
            registration=ensure_practice_registration(student, practice.subject_id, date.today().year),
        )

        DocumentHelper.assign_default_documents(sp)

        ActionLogService.log(
            user=student,
            action_type=ActionLogType.APPLY,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Student (aktér #{student.pk}) se znovu přihlásil na praxi ID {practice_id} (nová přihláška ID {sp.student_practice_id})"
            ),
        )

        return sp

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def confirm_contract(sp_pk, actor, received_date=None) -> dict:
        """
        Potvrzení přijetí smlouvy (TC-08-01, rozhodnutí 2A).

        Zachovává dosavadní pravidla: idempotence stejné osy, jen
        předkontrakční zdrojové stavy, storno guard, zápis VLASTNÍ osy
        aktéra (T1/C06-A) a A-11 (bez schválené smlouvy žádný CONTRACTED).
        Navíc školní aktér může zadat datum fyzického přijetí smlouvy;
        ve stavu AWAITING_DOCUMENTS tím zároveň schválí nahraný smluvní
        dokument (A-11 zůstává: bez souboru se neschvaluje).
        """
        sp = lock_student_practice(sp_pk)

        if sp.is_cancelled:
            raise ValueError(StudentPracticeMessages.CANCELLED_CANNOT_MODIFY)

        _assert_no_pending_cancellation(sp)

        # Datum smí zadat jen škola (garant/pedagog/admin) — nikdy student
        # ani organizace. Validace vůči budoucnosti a datu přihlášky.
        if received_date is not None:
            if not _is_school_actor(actor):
                raise ValueError("Datum přijetí smlouvy může zadat jen garant.")
            if received_date > timezone.localdate():
                raise ValueError("Datum přijetí smlouvy nesmí být v budoucnosti.")
            if sp.application_date and received_date < sp.application_date:
                raise ValueError("Datum přijetí smlouvy nesmí být před podáním přihlášky.")

        # T2b (finding 6): opakování potvrzení je 200 no-op jen tehdy, když je
        # praxe už CONTRACTED nebo aktér opravdu nemá co dělat (vlastní osa
        # hotová, brána zavřená a žádný dokument ke schválení). Školní
        # potvrzení ve AWAITING_DOCUMENTS s nahranou smlouvou má co dělat
        # (schválí dokument), takže idempotence nesmí přijít dřív než review.
        if sp.workflow_state == StudentPracticeWorkflowState.CONTRACTED:
            return _confirm_result(sp, "Potvrzení již bylo zaznamenáno — opakované potvrzení je idempotentní.", None)

        # T2b: potvrzení jen z pre-kontrakčních stavů — AWAITING_CONTRACT,
        # u externí praxe i APPLIED a CONTENT_APPROVED (externí cesta).
        # A-03: organizace potvrzuje i po nahrání smlouvy (AWAITING_DOCUMENTS) — BP, krok 5.
        allowed_source_states = {StudentPracticeWorkflowState.AWAITING_CONTRACT, StudentPracticeWorkflowState.AWAITING_DOCUMENTS}
        if sp.practice is not None and sp.practice.is_external:
            allowed_source_states.add(StudentPracticeWorkflowState.APPLIED)
            allowed_source_states.add(StudentPracticeWorkflowState.CONTENT_APPROVED)
        if sp.workflow_state not in allowed_source_states:
            state_name = sp.workflow_state.name if sp.workflow_state else "None"
            raise ValueError(f"Potvrzení smlouvy je povoleno pouze z předkontrakčních stavů (aktuálně {state_name}).")

        if isinstance(actor, OrganizationUser):
            own_axis_done = sp.employer_approved
        elif isinstance(actor, StudentUser):
            own_axis_done = sp.contract_received_date is not None
        else:
            own_axis_done = sp.school_approved

        can_advance = required_approval_axes_hold(sp) and contract_document_is_approved(sp)
        if own_axis_done and not can_advance and not _can_auto_approve_contract(sp, actor):
            # Explicitní datum školního aktéra přepíše i dřívější automatické
            # datum, dokud praxe není CONTRACTED (bez ActionLog/notifikace).
            new_date = sp.contract_received_date
            if received_date is not None:
                new_date = _contract_received_datetime(received_date)
            elif new_date is None:
                new_date = timezone.now()
            if new_date != sp.contract_received_date:
                sp.contract_received_date = new_date
                sp.save(update_fields=["contract_received_date"])
            blocked_reason = _contract_blocked_reason(sp)
            return _confirm_result(sp, CONTRACT_BLOCKED_DETAILS[blocked_reason], blocked_reason)

        # Datum fyzického přijetí: explicitní (jen škola) přepíše dřívější
        # automatické datum, pokud praxe ještě není CONTRACTED (zdrojové
        # stavy výše CONTRACTED vylučují). Bez data se chová jako dřív.
        if received_date is not None:
            sp.contract_received_date = _contract_received_datetime(received_date)
        else:
            _enter_contracted(sp, actor)

        # Rozhodnutí 2A: ve AWAITING_DOCUMENTS školní potvrzení zároveň
        # schválí NAHRANÝ a dosud NESCHVÁLENÝ (PENDING) smluvní dokument;
        # bez souboru dokument neschvaluje (A-11) a stav zůstává.
        if _can_auto_approve_contract(sp, actor):
            _approve_contract_document_for_confirm(sp.contract_document, sp, actor)

        # T1/C06-A (centrální helper): aktér zapíše JEN svou vlastní osu
        # (OrganizationUser → employer; škola → school; student → receipt
        # only, žádná osa); druhou osu může nastavit jen její vlastní role.
        # D-1/F-28: externí praxi stačí školní osa + schválená smlouva.
        record_own_approval_axis(sp, actor)

        # Pořadí bran: osa → dokument → kapacita (kapacita jen při reálném vstupu do CONTRACTED).
        blocked_reason = _contract_blocked_reason(sp)
        if blocked_reason is None and sp.practice_id:
            # Kapacitní kontrola při alokaci (select_for_update na praxi uvnitř transakce).
            locked_practice = Practice.objects.select_for_update().get(pk=sp.practice_id)
            _check_contract_capacity(locked_practice)

        old_state = sp.workflow_state
        if blocked_reason is None:
            sp.workflow_state = StudentPracticeWorkflowState.CONTRACTED
            sp.approval_status = ApprovalStatus.APPROVED
        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.APPROVE,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Potvrzení přijetí smlouvy u SP #{sp.student_practice_id}",
        )

        if blocked_reason is None:
            ActionLogService.log(
                user=actor,
                action_type=ActionLogType.STATE_TRANSITION,
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                description=(
                    f"Potvrzení přijetí smlouvy převedlo praxi ID {sp.student_practice_id}: "
                    f"{old_state.name if old_state is not None else 'vytvoření'} -> {StudentPracticeWorkflowState.CONTRACTED.name}"
                ),
            )
            _notify_contracted(sp, actor)

        detail = CONTRACT_BLOCKED_DETAILS[blocked_reason] if blocked_reason else "Přijetí smlouvy bylo úspěšně potvrzeno."
        return _confirm_result(sp, detail, blocked_reason)

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def process_document_review(user, document_id: int, status_val: int, review_note: str = ""):
        """
        Allows a professor or admin to approve or reject a document.
        """
        document, student_practice = lock_document(document_id)

        if not student_practice:
            raise ValueError(StudentPracticeMessages.NOT_FOUND)

        _assert_no_pending_cancellation(student_practice)

        roles = can_manage_practice(user, student_practice)
        if not (roles["is_professor"] or roles["is_admin"]):
            raise PermissionDenied()

        valid_statuses = [s.value for s in DocumentStatus]
        if status_val not in valid_statuses:
            raise ValueError(StudentPracticeMessages.INVALID_APPROVAL_VALUE)

        document.status = status_val
        document.review_note = review_note
        document.save()

        transaction.on_commit(lambda: EmailService.notify_student_document_review(document))

        status_label_cz = "schválen" if status_val == DocumentStatus.APPROVED else "zamítnut"
        transaction.on_commit(
            lambda: NotificationService.create_notification(
                recipient=student_practice.user,
                verb="DOCUMENT_REVIEWED",
                message=f"Váš dokument '{document.document_type.name.lower()}' k praxi "
                f"'{student_practice.practice.title}' byl {status_label_cz}." + (f" Důvod: {review_note}" if review_note else ""),
                actor=user,
                target=document,
                notification_type=NotificationType.SUCCESS if status_val == DocumentStatus.APPROVED else NotificationType.ERROR,
            )
        )

        status_label = "schválen" if status_val == DocumentStatus.APPROVED else "zamítnut"
        ActionLogService.log(
            user=user,
            action_type=ActionLogType.DOCUMENT_REVIEW,
            object_type="UploadedDocument",
            object_id=document.pk,
            description=f"Dokument {document.document_type} {status_label} aktérem #{user.pk}",
        )

        # CONTRACT dokumenty řídí stav StudentPractice.
        #   - kterýkoli CONTRACT dokument REJECTED → DOCUMENTS_REJECTED (s rejection_reason)
        #   - všechny CONTRACT dokumenty APPROVED → CONTRACTED (NE auto-STARTED —
        #     STARTED řeší jen cron auto_start_end_practices dle data)
        blocked_reason = None
        if document.document_type == DocumentType.CONTRACT:
            if status_val == DocumentStatus.REJECTED:
                StudentPracticeService._apply_document_rejection_state(student_practice, user, review_note)
            elif status_val == DocumentStatus.APPROVED:
                blocked_reason = StudentPracticeService._apply_document_approval_state(student_practice, user)
        elif (
            document.document_type in (DocumentType.FEEDBACK, DocumentType.CONTENT)
            and student_practice.workflow_state == StudentPracticeWorkflowState.ENDED
            and status_val == DocumentStatus.REJECTED
        ):
            # Zamítnutí závěrečného dokumentu v ENDED vrací praxi do opravné smyčky.
            StudentPracticeService._apply_document_rejection_state(student_practice, user, review_note)
        elif (
            student_practice.workflow_state == StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED and status_val == DocumentStatus.REJECTED
        ):
            # Legacy (R-04): review zamítne opravu záznamu, který vznikl ještě ve
            # starém review-pending stavu → zpět do DOCUMENTS_REJECTED smyčky.
            StudentPracticeService._apply_document_rejection_state(student_practice, user, review_note)

        # Legacy (R-04): schválení opravy záznamu ve DOCUMENTS_RESUBMITTED vrací
        # praxi tam, odkud smyčka přišla — do ENDED (závěrečná dokumentace), nebo
        # do brány zasmluvnění (smlouva). Nové opravy už stav 13 nevytvářejí.
        if student_practice.workflow_state == StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED and status_val == DocumentStatus.APPROVED:
            blocked_reason = StudentPracticeService._apply_resubmitted_document_approval(student_practice, user, document) or blocked_reason

        return document, blocked_reason

    @staticmethod
    @transaction.atomic
    def _apply_resubmitted_document_approval(sp, actor, document):
        """Legacy (R-04): kam se praxe vrátí po schválení opravy dokumentu
        u záznamu, který ještě vznikl ve stavu DOCUMENTS_RESUBMITTED.

        Nové opravy stav 13 nevytvářejí (upload vrací praxi rovnou do
        ENDED/AWAITING_DOCUMENTS), takže tato větev slouží jen k dokončení
        existujících záznamů ve starém mezistavu.

        Větví se podle schváleného dokumentu:
        - CONTRACT: ještě nezasmluvněnou praxi vrátí do AWAITING_DOCUMENTS
          a hned spustí bránu zasmluvnění; u již zasmluvněné praxe jen
          nesmí zůstat viset (se schváleným FEEDBACK → ENDED).
        - FEEDBACK/CONTENT: u zasmluvněné praxe se schváleným FEEDBACK → ENDED.

        Automatické posuny neověřují roli aktéra (review dokumentu už
        autorizoval can_manage_practice; vyučující nemusí mít VY/VK).
        Vrací ``blocked_reason`` z brány zasmluvnění, jinak None.
        """
        linked_docs = [doc for doc in (sp.contract_document, sp.content_document, sp.feedback_document) if doc is not None]
        if not linked_docs:
            return None
        if any(doc.status == DocumentStatus.REJECTED for doc in linked_docs):
            # Jiný připojený dokument je stále zamítnutý — praxe nemá kam
            # postoupit, ale uživatel musí dostat důvod (ne tichý 200).
            return "OTHER_DOCUMENTS_REJECTED"

        sp = lock_student_practice(sp.pk)
        if sp.workflow_state != StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED:
            return None

        was_contracted = sp.approval_status == ApprovalStatus.APPROVED
        feedback_approved = sp.feedback_document is not None and sp.feedback_document.status == DocumentStatus.APPROVED

        if document.document_type == DocumentType.CONTRACT:
            if was_contracted:
                # Smlouva se opravovala až po ukončení; se schváleným FEEDBACK
                # vrať praxi do ENDED, jinak zůstává v review-pending.
                if feedback_approved:
                    StudentPracticeService.transition_student_practice_state(
                        sp, StudentPracticeWorkflowState.ENDED, actor, check_role=False
                    )
                return None
            if sp.contract_document is not None and sp.contract_document.status == DocumentStatus.APPROVED:
                StudentPracticeService.transition_student_practice_state(
                    sp, StudentPracticeWorkflowState.AWAITING_DOCUMENTS, actor, check_role=False
                )
                sp.refresh_from_db()
                return StudentPracticeService._apply_document_approval_state(sp, actor)
            return None

        if document.document_type in (DocumentType.FEEDBACK, DocumentType.CONTENT):
            if was_contracted and feedback_approved:
                StudentPracticeService.transition_student_practice_state(sp, StudentPracticeWorkflowState.ENDED, actor, check_role=False)
        return None

    @staticmethod
    @transaction.atomic
    def _apply_document_rejection_state(sp, actor, review_note: str):
        """Kterýkoli dokument REJECTED → DOCUMENTS_REJECTED (s rejection_reason).

        Stavy: AWAITING_DOCUMENTS / ENDED (původní zamítnutí) a legacy
        DOCUMENTS_RESUBMITTED (R-04: review zamítl opravu starého záznamu).
        """
        if sp.workflow_state not in (
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
            StudentPracticeWorkflowState.ENDED,
            StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
        ):
            return

        sp = lock_student_practice(sp.pk)
        if sp.is_cancelled or sp.workflow_state not in (
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
            StudentPracticeWorkflowState.ENDED,
            StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
        ):
            return

        old_state = sp.workflow_state
        sp.workflow_state = StudentPracticeWorkflowState.DOCUMENTS_REJECTED
        if review_note:
            sp.rejection_reason = review_note
        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Zamítnutí dokumentů převedlo praxi ID {sp.student_practice_id}: "
                f"{old_state.name} -> {StudentPracticeWorkflowState.DOCUMENTS_REJECTED.name}"
            ),
        )

        practice_title = sp.practice.title if sp.practice else "N/A"
        transaction.on_commit(lambda: EmailService.notify_student_documents_rejected(sp, review_note or ""))
        if sp.user:
            transaction.on_commit(
                lambda: NotificationService.create_notification(
                    recipient=sp.user,
                    verb="DOCUMENTS_REJECTED",
                    message=f"Dokumenty k praxi '{practice_title}' byly zamítnuty." + (f" Důvod: {review_note}" if review_note else ""),
                    actor=actor,
                    target=sp,
                    notification_type=NotificationType.ERROR,
                )
            )

    @staticmethod
    @transaction.atomic
    def _apply_document_approval_state(sp, actor):
        """
        Schválení CONTRACT dokumentu ve AWAITING_DOCUMENTS.

        T1/C06-A (finding 1): review zapisuje JEN vlastní (školní) osu
        aktéra — do CONTRACTED postupuje POUZE pokud obě nezávislé osy
        drží; jinak SP zůstává ve AWAITING_DOCUMENTS s vlastní osou
        zapsanou (cizí osu tento review nikdy nenastaví). Kapacita (T2a)
        běží pod stejným lockem. STARTED řeší jen cron auto_start_end_practices.

        Vrací důvod nepostoupení: "AXES_INCOMPLETE", "CAPACITY_FULL",
        nebo None (postoupeno / nic k řešení).
        """
        if sp.workflow_state != StudentPracticeWorkflowState.AWAITING_DOCUMENTS:
            return None
        if not (sp.contract_document and sp.contract_document.status == DocumentStatus.APPROVED):
            return None

        sp = lock_student_practice(sp.pk)
        if sp.is_cancelled or sp.workflow_state != StudentPracticeWorkflowState.AWAITING_DOCUMENTS:
            return None
        if not (sp.contract_document and sp.contract_document.status == DocumentStatus.APPROVED):
            return None

        # T1: zápis jen vlastní osy; bez požadovaných os → žádný postup,
        # žádná notifikace. Externí praxi stačí školní osa.
        record_own_approval_axis(sp, actor)
        if not required_approval_axes_hold(sp):
            sp.save(update_fields=["school_approved", "employer_approved"])
            logger.info(
                "T1: SP %s zůstává ve AWAITING_DOCUMENTS — chybí požadovaná schvalovací osa (review nepostupuje).",
                sp.student_practice_id,
            )
            return "AXES_INCOMPLETE"

        # T2a/BE-005: alokace MUSÍ projít kapacitní kontrolou (select_for_update
        # na praxi uvnitř transakce). Při plné kapacitě se přechod NEPROVEDE —
        # tichý skip: dokument zůstává schválen, SP čeká ve AWAITING_DOCUMENTS.
        if sp.practice_id:
            locked_practice = Practice.objects.select_for_update().get(pk=sp.practice_id)
            try:
                _check_contract_capacity(locked_practice)
            except ValueError:
                logger.warning(
                    "CAPACITY_FULL: schválení smlouvy nepřevedlo SP %s na CONTRACTED (kapacita naplněna).",
                    sp.student_practice_id,
                )
                return "CAPACITY_FULL"

        old_state = sp.workflow_state
        sp.workflow_state = StudentPracticeWorkflowState.CONTRACTED
        sp.approval_status = ApprovalStatus.APPROVED
        _enter_contracted(sp, actor)
        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Schválení smluvních dokumentů převedlo praxi ID {sp.student_practice_id}: "
                f"{old_state.name} -> {StudentPracticeWorkflowState.CONTRACTED.name}"
            ),
        )

        _notify_contracted(sp, actor)
        return None

    @staticmethod
    @retry_on_deadlock
    @transaction.atomic
    def mark_documents_repair_uploaded(sp, actor, document, was_rejected):
        """
        R-04 (BDD UC13 AC-LC-08, UC15 AC-LM-07): po nahrání opravy zamítnutého
        dokumentu ve stavu DOCUMENTS_REJECTED se praxe vrací tam, odkud přišla:

        - závěrečné dokumenty (FEEDBACK/CONTENT) → ``ENDED`` („Ukončeno“),
        - smluvní dokumenty (CONTRACT) → ``AWAITING_DOCUMENTS``
          („Čeká na schválení dokumentů“); už zasmluvněnou praxi vrací do
          ``ENDED`` (oprava po ukončení).

        Upload NIKDY neznamená schválení — dokument se resetuje na ``PENDING``
        a garant ho rozhoduje stejně jako při prvním nahrání (schválení/zamítnutí
        přes review dokumentu). Smyčka je neomezená.

        Přechod provádí POUZE vlastník-student (T2c „student resubmit“) —
        ostatní oprávnění uploadéři (organizace, pedagog) doklad nahrají,
        ale stav se neposune.
        """
        sp = lock_student_practice(sp.pk)
        # UploadedDocument nemá `student_practice_id` (vazba je property nad
        # OneToOneRel) — ověřujeme přes navázaný objekt, ne přes attname.
        linked_sp = document.student_practice
        if linked_sp is None or linked_sp.pk != sp.pk or not was_rejected:
            logger.warning(
                "Repair-resubmit přeskočen pro SP %s — dokument není nahrazením zamítnutého dokumentu této přihlášky.",
                sp.student_practice_id,
            )
            return sp
        if sp.is_cancelled:
            return sp

        # Ownership guard: jen vlastník SP (StudentUser, sp.user == actor)
        # smí vrátit dokument do review a posunout stav; cizí/neroli aktér
        # → žádná mutace.
        if not (isinstance(actor, StudentUser) and sp.user_id == actor.pk):
            # MINOR (round 3): jen necitlivý výsledek/role + opaque ID —
            # žádný e-mail ani repr objektu do logu.
            logger.info(
                "Repair-resubmit přeskočen pro SP %s — aktér není vlastník-student (role=%s).",
                sp.student_practice_id,
                type(actor).__name__,
            )
            return sp

        # Nahrazený zamítnutý dokument vlastníka se vždy vrací do PENDING review
        # (i když už stav není DOCUMENTS_REJECTED — např. druhý dokument v opravě).
        document.status = DocumentStatus.PENDING
        document.review_note = ""
        document.save(update_fields=["status", "review_note"])

        if sp.workflow_state != StudentPracticeWorkflowState.DOCUMENTS_REJECTED:
            return sp

        # Cílový stav podle typu dokumentu a podle toho, odkud se do
        # DOCUMENTS_REJECTED přišlo. Invariant approval_status: APPROVED se
        # nastavuje až přechodem do CONTRACTED a zůstává — zasmluvněná praxe
        # tedy nemohla být v AWAITING_DOCUMENTS, dokument se zamítal už
        # v ENDED (oprava po ukončení) → vrací se do ENDED.
        already_contracted = sp.approval_status == ApprovalStatus.APPROVED
        if document.document_type == DocumentType.CONTRACT and not already_contracted:
            target_state = StudentPracticeWorkflowState.AWAITING_DOCUMENTS
        else:
            target_state = StudentPracticeWorkflowState.ENDED

        old_state = sp.workflow_state
        sp.workflow_state = target_state
        sp.save()

        ActionLogService.log(
            user=actor,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=(
                f"Nahrání opravy dokumentů — praxe vrácena do stavu před zamítnutím: "
                f"{old_state.name} -> {target_state.name} "
                f"(doklad zůstává PENDING, rozhoduje garant)"
            ),
        )

        # Notifikace garantovi po nahrání opravy zůstává z upload view (WP-2):
        # e-mail (EmailService.notify_professors_document_upload) i in-app
        # DOCUMENT_UPLOADED (NotificationService.notify_garant_document_uploaded).
        # Zde se už žádná duplicitní notifikace nevytváří.
        return sp


# ===================================================================
# Document generation services (STAG + template engine)
# ===================================================================


def _get_student_display_name(student: StudentUser) -> str:
    """Build a full display name from student fields."""
    parts = []
    if getattr(student, "title_before", ""):
        parts.append(student.title_before)
    parts.append(student.first_name)
    parts.append(student.last_name)
    if getattr(student, "title_after", ""):
        parts.append(student.title_after)
    return " ".join(parts)


def _get_student_address(student: StudentUser) -> str:
    """Build a formatted address string from student fields."""
    if student.street:
        base = f"{student.street}"
        if student.street_number:
            base += f" {student.street_number}"
        if student.zip_code or student.city:
            base += ","
        if student.zip_code:
            base += f" {student.zip_code}"
        if student.city:
            base += f" {student.city}"
        return base
    return ""


def _format_date(d: date | None) -> str:
    """Format a date as 'dd. mm. yyyy' or empty string."""
    if d is None:
        return ""
    return d.strftime("%d. %m. %Y")


# STAG data cache to avoid repeated API calls within the same process lifetime
_stag_data_cache = {}


def generate_contract(sp: StudentPractice, ticket: str | None = None) -> io.BytesIO:
    """
    Generate a Czech internship contract (.docx) for a StudentPractice.

    Fetches fresh STAG student data (when a ticket from the JWT claim is
    available), combines with practice + employer info, and returns a BytesIO
    buffer ready for download.

    Returns:
        io.BytesIO containing the generated .docx document.
    """
    if not sp.user:
        raise ValueError("StudentPractice has no associated student")

    student: StudentUser = sp.user
    practice: Practice = sp.practice

    # Ensure we have the latest STAG data (cached by os_cislo)
    cache_key = student.os_cislo
    if cache_key and cache_key not in _stag_data_cache and ticket:
        try:
            fetch_student_data_from_stag(student, ticket=ticket)
        except InvalidStagTicketError:
            raise  # A-10: neplatný ticket v claimu → nutné nové přihlášení, nejde o „nekritickou" chybu
        except Exception:
            pass  # Non-critical — use whatever data we have
        _stag_data_cache[cache_key] = True

    student_name = _get_student_display_name(student)
    student_birth_date = _format_date(student.date_of_birth)
    student_birth_place = student.place_of_birth or ""
    student_address = _get_student_address(student)
    student_email = student.email or ""
    student_phone = student.phone or ""
    student_os_cislo = student.os_cislo or ""
    student_field = student.field_of_study or ""
    student_year = student.year_of_study or 0

    # Employer info — handle both registered and external employers
    if practice.is_external and practice.external_employer:
        ext = practice.external_employer
        employer_name = ext.name
        employer_address = ext.address or ""
        employer_ico = ext.ico or ""
        employer_contact = ext.contact_name or ""
        employer_email = ext.contact_email or ""
    elif practice.employer:
        emp = practice.employer
        employer_name = emp.company_name or ""
        employer_address = emp.address or ""
        employer_ico = emp.ico or ""
        contact_user = practice.contact_user
        employer_contact = contact_user.full_name if contact_user else emp.company_name
        employer_email = contact_user.email if contact_user else ""
    else:
        employer_name = "N/A"
        employer_address = ""
        employer_ico = ""
        employer_contact = ""
        employer_email = ""

    # Practice details
    practice_title = practice.title or ""
    practice_description = practice.description or ""
    practice_start = _format_date(practice.start_date)
    practice_end = _format_date(practice.end_date)
    practice_hours = practice.subject.min_hours if practice.subject else 480

    # Subject info
    subject_name = practice.subject.subject_name if practice.subject else ""
    subject_code = practice.subject.subject_code if practice.subject else ""

    return ContractGenerator.generate(
        student_name=student_name,
        student_birth_date=student_birth_date,
        student_birth_place=student_birth_place,
        student_address=student_address,
        student_email=student_email,
        student_phone=student_phone,
        student_os_cislo=student_os_cislo,
        student_field=student_field,
        student_year=student_year,
        employer_name=employer_name,
        employer_address=employer_address,
        employer_ico=employer_ico,
        employer_contact=employer_contact,
        employer_email=employer_email,
        practice_title=practice_title,
        practice_description=practice_description,
        practice_start_date=practice_start,
        practice_end_date=practice_end,
        practice_hours=practice_hours,
        subject_name=subject_name,
        subject_code=subject_code,
    )


def generate_content_document(sp: StudentPractice) -> io.BytesIO:
    """Generate a work content description (Pracovní náplň) for a StudentPractice."""
    if not sp.practice:
        raise ValueError("StudentPractice has no associated practice")
    return ContentGenerator.generate(
        title=sp.practice.title or "Odborná praxe",
        description=sp.practice.description or "",
        responsibilities=sp.practice.responsibilities or "",
        hours=sp.practice.subject.min_hours if sp.practice.subject else 480,
    )


def generate_report(sp: StudentPractice) -> io.BytesIO:
    """Generate a practice report/log (Výkaz odborné praxe) for a StudentPractice."""
    if not sp.user:
        raise ValueError("StudentPractice has no associated student")
    student = sp.user
    return ReportGenerator.generate(
        student_name=_get_student_display_name(student) if student else "—",
        practice_title=sp.practice.title or "Odborná praxe",
        start_date=_format_date(sp.start_date),
        end_date=_format_date(sp.end_date),
        hours=sp.practice.subject.min_hours if sp.practice.subject else 480,
    )


def generate_feedback_form(sp: StudentPractice) -> io.BytesIO:
    """Generate a practice evaluation form (Hodnocení odborné praxe) for a StudentPractice."""
    if not sp.user:
        raise ValueError("StudentPractice has no associated student")
    student = sp.user
    return FeedbackGenerator.generate(
        student_name=_get_student_display_name(student) if student else "—",
        practice_title=sp.practice.title or "Odborná praxe",
    )
