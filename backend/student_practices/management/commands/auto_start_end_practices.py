from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction
from notifications.models import NotificationType
from notifications.services import NotificationService

from student_practices.locking import lock_student_practice
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from users.action_log import ActionLogService
from users.constants import ActionLogType


class Command(BaseCommand):
    help = "Auto-starts and auto-ends student practices based on start/end dates."

    def handle(self, *args, **options):
        today = date.today()
        started_count = 0
        ended_count = 0

        # Auto-start: CONTRACTED -> STARTED
        contracted_sps = StudentPractice.objects.filter(
            workflow_state=StudentPracticeWorkflowState.CONTRACTED,
            practice__start_date__lte=today,
            is_cancelled=False,
        )

        for sp in contracted_sps:
            with transaction.atomic():
                sp = lock_student_practice(sp.pk)
                if sp.workflow_state == StudentPracticeWorkflowState.CONTRACTED:
                    sp.workflow_state = StudentPracticeWorkflowState.STARTED
                    sp.save(update_fields=["workflow_state"])
                    started_count += 1

                    ActionLogService.log(
                        user=None,
                        action_type=ActionLogType.STATE_TRANSITION,
                        object_type="StudentPractice",
                        object_id=sp.student_practice_id,
                        description=f"Auto-start praxe ID {sp.student_practice_id} k datu {today}",
                    )

                    if sp.user:
                        NotificationService.create_notification(
                            recipient=sp.user,
                            verb="PRACTICE_STARTED",
                            message=f"Vaše praxe '{sp.practice.title}' byla dne {today} zahájena.",
                            target=sp,
                            notification_type=NotificationType.INFO,
                        )

        # Auto-end: STARTED -> ENDED
        started_sps = StudentPractice.objects.filter(
            workflow_state=StudentPracticeWorkflowState.STARTED,
            practice__end_date__lte=today,
            is_cancelled=False,
        )

        for sp in started_sps:
            with transaction.atomic():
                sp = lock_student_practice(sp.pk)
                if sp.workflow_state == StudentPracticeWorkflowState.STARTED:
                    sp.workflow_state = StudentPracticeWorkflowState.ENDED
                    sp.save(update_fields=["workflow_state"])
                    ended_count += 1

                    ActionLogService.log(
                        user=None,
                        action_type=ActionLogType.STATE_TRANSITION,
                        object_type="StudentPractice",
                        object_id=sp.student_practice_id,
                        description=f"Auto-end praxe ID {sp.student_practice_id} k datu {today}",
                    )

                    if sp.user:
                        NotificationService.create_notification(
                            recipient=sp.user,
                            verb="PRACTICE_ENDED",
                            message=f"Vaše praxe '{sp.practice.title}' byla dne {today} ukončena.",
                            target=sp,
                            notification_type=NotificationType.INFO,
                        )

                    # R-10/WP-15: u individuální praxe mentor nemá účet —
                    # pošli mu podepsaný odkaz e-mailem (až po commitu).
                    from student_practices.external_evaluation import schedule_external_evaluation_email

                    schedule_external_evaluation_email(sp)

                    # H-06: výzva mentorovi (kontaktní osobě nabídky) k hodnocení.
                    # Bez studenta (anonymizovaný/smazaný účet) se mentor neoslovuje.
                    contact_user = getattr(sp.practice, "contact_user", None) if sp.practice else None
                    if contact_user is not None and sp.user is not None:
                        NotificationService.create_notification(
                            recipient=contact_user,
                            verb="EVALUATION_REQUESTED",
                            message=(f"Praxe studenta {sp.user.full_name} skončila. Vyplňte prosím hodnocení."),
                            target=sp,
                            notification_type=NotificationType.INFO,
                            url=f"/evaluace/{sp.student_practice_id}",
                        )

        self.stdout.write(self.style.SUCCESS(f"Auto-start: {started_count}, Auto-end: {ended_count}."))
