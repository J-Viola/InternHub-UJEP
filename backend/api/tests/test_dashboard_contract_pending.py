"""Dashboard: dlaždice „Čeká na zasmluvnění“ a prahy ze SystemSettings."""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase

from api.dashboard_service import DashboardService
from api.models import SystemSettings
from department.models import Department
from practices.models import Practice, ProgressStatus
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from subject.models import Subject
from users.models import ApprovalStatus, EmployerProfile, OrganizationUser, StudentUser


class DashboardContractPendingTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(email="admin@dashboard-cp.test", password="pass")
        self.department = Department.objects.create(department_name="Katedra", department_code="K")
        self.subject = Subject.objects.create(subject_code="K/PRAX", subject_name="Praxe", department=self.department)
        org_user = OrganizationUser.objects.create(email="org@dashboard-cp.test", is_active=True)
        self.employer = EmployerProfile.objects.create(
            employer_id=org_user.id,
            company_name="Dashboard Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self._sp_counter = 0
        today = date.today()
        self.practice = Practice.objects.create(
            title="Praxe",
            employer=self.employer,
            subject=self.subject,
            start_date=today + timedelta(days=10),
            end_date=today + timedelta(days=100),
            available_positions=3,
            is_active=True,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
        )

    def _sp(self, state, contract_received_date=None):
        today = date.today()
        # Unikátní student: constraint dovoluje jen jednu aktivní přihlášku
        # na stejnou nabídku.
        self._sp_counter += 1
        student = StudentUser.objects.create(
            email=f"student{self._sp_counter}@dashboard-cp.test",
            os_cislo=f"DC{self._sp_counter}",
            is_active=True,
        )
        return StudentPractice.objects.create(
            user=student,
            practice=self.practice,
            approval_status=ApprovalStatus.PENDING,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=state,
            contract_received_date=contract_received_date,
            start_date=today,
            end_date=today + timedelta(days=30),
        )

    def test_contract_pending_counts_awaiting_contract_only(self):
        self._sp(StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self._sp(StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
        self._sp(StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self._sp(StudentPracticeWorkflowState.CONTRACTED)

        stats = DashboardService.get_stats_for_user(self.admin)

        self.assertEqual(stats["contract_pending_count"], 1)

    def test_thresholds_come_from_system_settings(self):
        system_settings = SystemSettings.get_solo()

        stats = DashboardService.get_stats_for_user(self.admin)

        self.assertEqual(stats["contract_overdue_days"], system_settings.practice_contract_overdue_days)
        self.assertEqual(stats["credit_alert_days"], system_settings.practice_credit_alert_days)
