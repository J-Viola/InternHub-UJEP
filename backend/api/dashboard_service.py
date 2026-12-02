from datetime import date, timedelta

from django.db.models import Count, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from api.models import SystemSettings
from student_practices.models import DocumentStatus, StudentPractice, StudentPracticeWorkflowState


class DashboardService:
    @staticmethod
    def get_stats_for_user(user) -> dict:
        today = date.today()
        qs = StudentPractice.objects.filter(is_cancelled=False)

        # Department scoping: superuser vidí vše, ostatní jen své katedry.
        # Bez UserSubject dříve garant viděl globální data; nyní
        # fail-closed (prázdný seznam = žádná data).
        if not user.is_superuser:
            from users.services import get_user_department_ids

            dept_ids = get_user_department_ids(user)
            if dept_ids:
                qs = qs.filter(practice__subject__department_id__in=dept_ids)
            else:
                qs = qs.none()

        # Aggregations by workflow_state
        state_counts = dict(qs.values("workflow_state").annotate(count=Count("student_practice_id")).values_list("workflow_state", "count"))

        formatted_counts = {}
        for state in StudentPracticeWorkflowState:
            state_key = state.name
            formatted_counts[state_key] = state_counts.get(state.value, 0)

        # Contract pending — praxe čeká na zasmluvnění (SMLOUVA_PO_TERMINU).
        # contract_received_date se nevyhodnocuje: plní se i bez skutečného
        # postupu do CONTRACTED, rozhoduje stav.
        contract_pending_count = qs.filter(workflow_state=StudentPracticeWorkflowState.AWAITING_CONTRACT.value).count()

        # At risk student practices
        approval_stall_days = SystemSettings.get_solo().practice_approval_stall_days
        credit_alert_days = SystemSettings.get_solo().practice_credit_alert_days
        contract_overdue_days = SystemSettings.get_solo().practice_contract_overdue_days
        approval_states = [
            StudentPracticeWorkflowState.APPLIED.value,
            StudentPracticeWorkflowState.PRELIMINARY_APPROVED.value,
            StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL.value,
        ]
        from users.constants import ActionLogType
        from users.models import ActionLog

        ended_transition = (
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=OuterRef("student_practice_id"),
                action_type=ActionLogType.STATE_TRANSITION,
                action_description__contains="-> ENDED",
            )
            .order_by("-action_date")
            .values("action_date")[:1]
        )
        approval_annotations = {}
        approval_transition_filters = Q()
        approval_cutoff = timezone.now() - timedelta(days=approval_stall_days)
        for index, approval_state in enumerate(approval_states):
            state_name = StudentPracticeWorkflowState(approval_state).name
            state_transition = (
                ActionLog.objects.filter(
                    object_type="StudentPractice",
                    object_id=OuterRef("student_practice_id"),
                    action_type=ActionLogType.STATE_TRANSITION,
                    action_description__contains=f"-> {state_name}",
                )
                .order_by("-action_date")
                .values("action_date")[:1]
            )
            annotation_name = f"approval_entered_at_{index}"
            approval_annotations[annotation_name] = Coalesce(Subquery(state_transition), "updated_at")
            approval_transition_filters |= Q(workflow_state=approval_state, **{f"{annotation_name}__lt": approval_cutoff})

        now = timezone.now()
        contract_cutoff = now - timedelta(days=contract_overdue_days)
        awaiting_contract_transition = (
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=OuterRef("student_practice_id"),
                action_type=ActionLogType.STATE_TRANSITION,
                action_description__contains=f"-> {StudentPracticeWorkflowState.AWAITING_CONTRACT.name}",
            )
            .order_by("-action_date")
            .values("action_date")[:1]
        )
        risk_qs = (
            qs.annotate(
                ended_entered_at=Coalesce(Subquery(ended_transition), "updated_at"),
                awaiting_contract_entered_at=Coalesce(Subquery(awaiting_contract_transition), "updated_at"),
                **approval_annotations,
            )
            .filter(
                Q(workflow_state=StudentPracticeWorkflowState.STARTED.value, practice__end_date__lt=today)
                | Q(workflow_state=StudentPracticeWorkflowState.ENDED.value, ended_entered_at__lt=now - timedelta(days=credit_alert_days))
                | approval_transition_filters
                | Q(
                    workflow_state=StudentPracticeWorkflowState.AWAITING_CONTRACT.value,
                    awaiting_contract_entered_at__lt=contract_cutoff,
                )
                | Q(workflow_state=StudentPracticeWorkflowState.AWAITING_DOCUMENTS.value, contract_document__isnull=True)
            )
            .select_related("user", "practice", "practice__employer")
            .distinct()
        )
        at_risk_count = risk_qs.count()
        risk_items = []
        for sp in risk_qs.order_by("student_practice_id")[:50]:
            state = sp.workflow_state
            risk_type = None
            risk_reason = "Chybějící dokumenty / smlouva"
            if state == StudentPracticeWorkflowState.STARTED and sp.practice and sp.practice.end_date and sp.practice.end_date < today:
                risk_type, risk_reason = "OVERDUE_END", "Praxe je po plánovaném termínu ukončení."
            elif state == StudentPracticeWorkflowState.ENDED:
                if sp.ended_entered_at and sp.ended_entered_at < now - timedelta(days=credit_alert_days):
                    risk_type, risk_reason = (
                        "ENDED_NO_CREDIT",
                        (f"Praxe skončila před více než {credit_alert_days} dny bez uděleného zápočtu."),
                    )
            elif state in [StudentPracticeWorkflowState(value) for value in approval_states]:
                entered_at = getattr(sp, f"approval_entered_at_{approval_states.index(state.value)}")
                if entered_at and entered_at < timezone.now() - timedelta(days=approval_stall_days):
                    risk_type, risk_reason = "APPROVAL_STALLED", f"Praxe čeká na schválení déle než {approval_stall_days} dní."
            elif state == StudentPracticeWorkflowState.AWAITING_CONTRACT:
                # A-L5-01: riziko až po prodlení se zasmluvněním.
                risk_type = "MISSING_DOCUMENTS"
                risk_reason = f"Smlouva po termínu déle než {contract_overdue_days} dní."
            if risk_type:
                risk_items.append(
                    {
                        "student_practice_id": sp.student_practice_id,
                        "student_name": sp.user.full_name if sp.user else "N/A",
                        "practice_title": sp.practice.title if sp.practice else "N/A",
                        "employer_name": sp.practice.employer.company_name if sp.practice and sp.practice.employer else "N/A",
                        "workflow_state": state.name if state else "UNKNOWN",
                        "risk_type": risk_type,
                        "risk_reason": risk_reason,
                    }
                )
            elif state == StudentPracticeWorkflowState.AWAITING_DOCUMENTS:
                risk_items.append(
                    {
                        "student_practice_id": sp.student_practice_id,
                        "student_name": sp.user.full_name if sp.user else "N/A",
                        "practice_title": sp.practice.title if sp.practice else "N/A",
                        "employer_name": sp.practice.employer.company_name if sp.practice and sp.practice.employer else "N/A",
                        "workflow_state": state.name,
                        "risk_type": "MISSING_DOCUMENTS",
                        "risk_reason": risk_reason,
                    }
                )
        # R-04/WP-14: čekající oprava dokumentu — praxe v AWAITING_DOCUMENTS/ENDED
        # s připojeným dokumentem ve stavu PENDING musí být vidět jako riziko
        # („čeká na kontrolu garanta“). Jedna položka na SP: co už je v rizicích
        # z pravidel výše, se sem znovu nepřidává.
        risky_ids = list(risk_qs.values_list("student_practice_id", flat=True))
        pending_review_qs = (
            qs.filter(
                workflow_state__in=[
                    StudentPracticeWorkflowState.AWAITING_DOCUMENTS.value,
                    StudentPracticeWorkflowState.ENDED.value,
                ]
            )
            .filter(
                Q(contract_document__status=DocumentStatus.PENDING)
                | Q(content_document__status=DocumentStatus.PENDING)
                | Q(feedback_document__status=DocumentStatus.PENDING)
            )
            .exclude(student_practice_id__in=risky_ids)
            .select_related("user", "practice", "practice__employer")
            .order_by("student_practice_id")
        )
        at_risk_count += pending_review_qs.count()
        for sp in pending_review_qs[:50]:
            risk_items.append(
                {
                    "student_practice_id": sp.student_practice_id,
                    "student_name": sp.user.full_name if sp.user else "N/A",
                    "practice_title": sp.practice.title if sp.practice else "N/A",
                    "employer_name": sp.practice.employer.company_name if sp.practice and sp.practice.employer else "N/A",
                    "workflow_state": sp.workflow_state.name if sp.workflow_state else "UNKNOWN",
                    "risk_type": "MISSING_DOCUMENTS",
                    "risk_reason": "Doklad čeká na kontrolu garanta.",
                }
            )

        at_risk_list = risk_items

        return {
            "total_active": qs.exclude(workflow_state=StudentPracticeWorkflowState.COMPLETED.value).count(),
            "state_counts": formatted_counts,
            "contract_pending_count": contract_pending_count,
            "contract_overdue_days": contract_overdue_days,
            "credit_alert_days": credit_alert_days,
            "at_risk_count": at_risk_count,
            "at_risk_items": at_risk_list,
        }
