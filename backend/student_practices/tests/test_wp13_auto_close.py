"""auto_close trigger v den zahájení + closed_reason hodnoty."""

from datetime import date, timedelta

from django.core.management import call_command
from django.test import TestCase, override_settings

from department.models import Department
from practices.models import (
    ApplicationClosureReason,
    Practice,
    PracticeWorkflowState,
    ProgressStatus,
)
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from subject.models import Subject
from users.models import ApprovalStatus, EmployerProfile, OrganizationUser, StudentUser


class AutoCloseTriggerTests(TestCase):
    def setUp(self):
        self.department = Department.objects.create(department_name="IT", department_code="IT")
        self.subject = Subject.objects.create(subject_name="Praxe", subject_code="PRX", department=self.department)
        self.student = StudentUser.objects.create(email="student@ac.test", first_name="Jan", last_name="Novák", is_active=True)
        self.org_user = OrganizationUser.objects.create(email="org@ac.test", is_active=True)
        self.employer = EmployerProfile.objects.create(
            employer_id=self.org_user.id,
            company_name="AC Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.org_user.employer_profile = self.employer
        self.org_user.save()

    def _practice(self, start_date, positions=5):
        return Practice.objects.create(
            title="AC praxe",
            employer=self.employer,
            subject=self.subject,
            start_date=start_date,
            end_date=start_date + timedelta(days=30),
            workflow_state=PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            available_positions=positions,
            is_active=True,
        )

    def test_auto_close_trigger_on_start_date(self):
        """Trigger = start_date <= today (V DEN zahájení) + closed_reason=TIME."""
        practice = self._practice(date.today())
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(practice.closed_reason, ApplicationClosureReason.TIME)
        self.assertIsNotNone(practice.closed_for_applications_at)

    def test_auto_close_trigger_after_start_date(self):
        """Praxe, která už začala (start_date < today) → uzavřena s TIME."""
        practice = self._practice(date.today() - timedelta(days=1))
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(practice.closed_reason, ApplicationClosureReason.TIME)

    def test_auto_close_not_triggered_before_start(self):
        """Praxe, která ještě nezačala (start_date > today) → zůstává otevřená."""
        practice = self._practice(date.today() + timedelta(days=1))
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.OPEN_FOR_APPLICATIONS)
        self.assertIsNone(practice.closed_reason)

    def _approved_application(self, practice, user=None, state=None, is_cancelled=False):
        return StudentPractice.objects.create(
            user=user or self.student,
            practice=practice,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=state or StudentPracticeWorkflowState.APPLIED,
            is_cancelled=is_cancelled,
        )

    def test_capacity_auto_close_closes_full_offer_with_uncontracted_application(self):
        """R-02 (BDD UC14 AC-LI-04): plná kapacita = schválená, nezasmluvněná přihláška.

        Katalog počítá obsazenost jako ``approved_count`` (APPROVED,
        is_cancelled=False); kapacitní auto-close musí počítat stejně, takže
        se nabídka s kapacitou 1 a jednou schválenou (byť nezasmluvněnou)
        přihláškou uzavře s důvodem CAPACITY a zůstane aktivní.
        """
        practice = self._practice(date.today() + timedelta(days=10), positions=1)
        self._approved_application(practice)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(practice.closed_reason, ApplicationClosureReason.CAPACITY)
        self.assertIsNotNone(practice.closed_for_applications_at)
        self.assertTrue(practice.is_active)

    def test_capacity_auto_close_keeps_offer_with_free_capacity_open(self):
        """Nabídka s volnou kapacitou zůstává otevřená."""
        practice = self._practice(date.today() + timedelta(days=10), positions=2)
        self._approved_application(practice)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.OPEN_FOR_APPLICATIONS)
        self.assertIsNone(practice.closed_reason)
        self.assertIsNone(practice.closed_for_applications_at)

    def test_capacity_auto_close_ignores_cancelled_application(self):
        """Stornovaná přihláška se do obsazenosti nepočítá (is_cancelled=False)."""
        practice = self._practice(date.today() + timedelta(days=10), positions=1)
        self._approved_application(practice, is_cancelled=True)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.OPEN_FOR_APPLICATIONS)
        self.assertIsNone(practice.closed_reason)

    @override_settings(AUTO_CLOSE_AT_CAPACITY=False)
    def test_capacity_auto_close_skipped_when_setting_disabled(self):
        """Vypínač AUTO_CLOSE_AT_CAPACITY=False kapacitní větev přeskočí."""
        practice = self._practice(date.today() + timedelta(days=10), positions=1)
        self._approved_application(practice)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.OPEN_FOR_APPLICATIONS)
        self.assertIsNone(practice.closed_reason)
        self.assertIsNone(practice.closed_for_applications_at)

    def test_time_reason_wins_over_capacity(self):
        """TIME má přednost: plná nabídka po datu zahájení má closed_reason=TIME."""
        practice = self._practice(date.today(), positions=1)
        self._approved_application(practice)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(practice.closed_reason, ApplicationClosureReason.TIME)

    def test_time_cutoff_still_closes_on_start_date(self):
        """Termínový (TIME) auto-close zůstává samostatný mechanismus."""
        practice = self._practice(date.today(), positions=5)
        call_command("auto_close_practices")
        practice.refresh_from_db()
        self.assertEqual(practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(practice.closed_reason, ApplicationClosureReason.TIME)
        self.assertIsNotNone(practice.closed_for_applications_at)
