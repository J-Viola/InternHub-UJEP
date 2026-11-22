"""Přehled katedry (/sprava-stazi): všechny nestornované přihlášky katedry.

Rozhodnutí 3: garant vidí stejně jako admin endpoint i přihlášky mimo
approval_status=APPROVED (čekající na zasmluvnění/dokumenty, zamítnuté).
"""

from datetime import date, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from department.models import Department
from practices.models import Practice, PracticeWorkflowState, ProgressStatus
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from subject.models import Subject
from users.action_log import ActionLogService
from users.constants import ActionLogType
from users.models import (
    ApprovalStatus,
    EmployerProfile,
    OrganizationUser,
    ProfessorUser,
    StudentUser,
    User,
)


class DepartmentOverviewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(department_name="Katedra A", department_code="KA")
        self.other_department = Department.objects.create(department_name="Katedra B", department_code="KB")
        self.subject = Subject.objects.create(subject_code="KA/PRAX", subject_name="Praxe", department=self.department)
        self.other_subject = Subject.objects.create(subject_code="KB/PRAX", subject_name="Praxe B", department=self.other_department)

        org_user = OrganizationUser.objects.create(email="org@dept-overview.test", is_active=True)
        self.employer = EmployerProfile.objects.create(
            employer_id=org_user.id,
            company_name="Overview Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self._sp_counter = 0
        self.garant = ProfessorUser.objects.create_user(
            email="garant@dept-overview.test",
            password="pass",
            first_name="G",
            last_name="Garant",
            is_active=True,
            department=self.department,
            is_garant_praxe=True,
        )
        self.practice = self._practice(self.subject, "Praxe katedry A")
        self.other_practice = self._practice(self.other_subject, "Praxe katedry B")
        self.url = reverse("practices:staff-practices-department-overview")

    def _practice(self, subject, title, is_cancelled=False):
        today = date.today()
        return Practice.objects.create(
            title=title,
            description="Testovací praxe",
            employer=self.employer,
            subject=subject,
            start_date=today + timedelta(days=10),
            end_date=today + timedelta(days=100),
            available_positions=3,
            is_active=True,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
            is_cancelled=is_cancelled,
        )

    def _student_practice(self, state, practice=None, is_cancelled=False, approval_status=ApprovalStatus.PENDING):
        today = date.today()
        # Unikátní student: constraint dovoluje jen jednu aktivní přihlášku
        # na stejnou nabídku.
        self._sp_counter += 1
        student = StudentUser.objects.create(
            email=f"student{self._sp_counter}@dept-overview.test",
            os_cislo=f"DO{self._sp_counter}",
            is_active=True,
        )
        return StudentPractice.objects.create(
            user=student,
            practice=practice or self.practice,
            approval_status=approval_status,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=state,
            start_date=today,
            end_date=today + timedelta(days=30),
            is_cancelled=is_cancelled,
        )

    def _log_awaiting_contract(self, sp, days_ago):
        ActionLogService.log(
            user=None,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Změna stavu přihlášky ID {sp.student_practice_id}: PRELIMINARY_APPROVED -> AWAITING_CONTRACT",
        )
        from users.models import ActionLog

        ActionLog.objects.filter(object_id=sp.student_practice_id, action_type=ActionLogType.STATE_TRANSITION).update(
            action_date=timezone.now() - timedelta(days=days_ago)
        )

    def _overview(self):
        self.client.force_authenticate(user=self.garant)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data["approved_practices"]

    def test_list_contains_all_non_cancelled_department_applications(self):
        states = [
            StudentPracticeWorkflowState.APPLIED,
            StudentPracticeWorkflowState.AWAITING_CONTRACT,
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
            StudentPracticeWorkflowState.REJECTED,
            StudentPracticeWorkflowState.CONTRACTED,
        ]
        practices = [self._student_practice(state) for state in states]
        cancelled_sp = self._student_practice(StudentPracticeWorkflowState.APPLIED, is_cancelled=True)
        cancelled_offer = self._practice(self.subject, "Stornovaná nabídka", is_cancelled=True)
        cancelled_offer_sp = self._student_practice(StudentPracticeWorkflowState.APPLIED, practice=cancelled_offer)
        foreign_sp = self._student_practice(StudentPracticeWorkflowState.APPLIED, practice=self.other_practice)

        ids = {item["student_practice_id"] for item in self._overview()}

        for sp in practices:
            self.assertIn(sp.student_practice_id, ids)
        self.assertNotIn(cancelled_sp.student_practice_id, ids)
        self.assertNotIn(cancelled_offer_sp.student_practice_id, ids)
        self.assertNotIn(foreign_sp.student_practice_id, ids)

    def test_contract_overdue_uses_annotation_without_query_per_row(self):
        overdue = self._student_practice(StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self._log_awaiting_contract(overdue, days_ago=8)
        fresh = self._student_practice(StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self._log_awaiting_contract(fresh, days_ago=1)

        items = {item["student_practice_id"]: item for item in self._overview()}
        self.assertTrue(items[overdue.student_practice_id]["contract_overdue"])
        self.assertFalse(items[fresh.student_practice_id]["contract_overdue"])

        # Zahřátí cache (SystemSettings) a ActionLog zápisu z view.
        self._overview()
        with CaptureQueriesContext(connection) as one_row:
            self._overview()

        for _ in range(4):
            sp = self._student_practice(StudentPracticeWorkflowState.AWAITING_CONTRACT)
            self._log_awaiting_contract(sp, days_ago=1)
        with CaptureQueriesContext(connection) as five_rows:
            self._overview()

        self.assertEqual(len(five_rows), len(one_row))

    def test_admin_overview_contract_overdue_does_not_scale_queries(self):
        admin = User.objects.create_user(
            email="admin@dept-overview.test", password="pass", is_active=True, is_staff=True, is_superuser=True
        )
        self.client.force_authenticate(user=admin)
        url = reverse("practices:admin-practices")

        overdue = self._student_practice(StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self._log_awaiting_contract(overdue, days_ago=8)

        # Zahřátí cache (SystemSettings) a kontrola anotace v admin přehledu.
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        item = next(item for item in response.data["approved_practices"] if item["student_practice_id"] == overdue.student_practice_id)
        self.assertTrue(item["contract_overdue"])

        with CaptureQueriesContext(connection) as one_row:
            self.client.get(url)

        for _ in range(4):
            sp = self._student_practice(StudentPracticeWorkflowState.AWAITING_CONTRACT)
            self._log_awaiting_contract(sp, days_ago=1)
        with CaptureQueriesContext(connection) as five_rows:
            self.client.get(url)

        self.assertEqual(len(five_rows), len(one_row))
