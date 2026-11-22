"""Export — filtr akademického roku (1. 9. – 31. 8.) a jeho sloupec."""

import csv
import io
from datetime import date

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from api.export_service import ExportService
from practices.models import Practice, PracticeWorkflowState, ProgressStatus
from student_practices.models import StudentPractice
from users.models import ApprovalStatus, EmployerProfile, OrganizationRole, OrganizationUser, StudentUser


class AcademicYearExportTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = get_user_model().objects.create_superuser(email="akademicky@export.test", password="password123")
        self.client.force_authenticate(user=self.admin)

        self.org_user = OrganizationUser.objects.create(
            email="akademicky-org@export.test",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        self.employer = EmployerProfile.objects.create(
            employer_id=self.org_user.pk,
            company_name="Akademicky Export s.r.o.",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.student = StudentUser.objects.create(
            email="akademicky-student@export.test",
            first_name="Akademický",
            last_name="Student",
            is_active=True,
        )

        self.p_aug_2025 = self._practice("Hranice 31. 8. 2025", date(2025, 8, 31), year=2025)
        self.p_sep_2025 = self._practice("Hranice 1. 9. 2025", date(2025, 9, 1), year=2025)
        self.p_aug_2026 = self._practice("Hranice 31. 8. 2026", date(2026, 8, 31), year=2026)
        self.p_sep_2026 = self._practice("Hranice 1. 9. 2026", date(2026, 9, 1), year=2026)

    def _practice(self, title, start_date, year):
        practice = Practice.objects.create(
            title=title,
            employer=self.employer,
            start_date=start_date,
            end_date=date(start_date.year + 1, 6, 30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
            is_active=True,
        )
        StudentPractice.objects.create(
            user=self.student,
            practice=practice,
            start_date=practice.start_date,
            end_date=practice.end_date,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=4,
            year=year,
        )
        return practice

    def _csv_rows(self, query):
        response = self.client.get(f"/api/export-data/?format=csv{query}")
        self.assertEqual(response.status_code, 200)
        return list(csv.reader(io.StringIO(response.content.decode("utf-8"))))

    def test_academic_year_respects_boundaries(self):
        """2025/2026 = 1. 9. 2025 až 31. 8. 2026 včetně."""
        rows = self._csv_rows("&academic_year=2025")
        body = "\n".join(",".join(row) for row in rows)
        self.assertIn("Hranice 1. 9. 2025", body)
        self.assertIn("Hranice 31. 8. 2026", body)
        self.assertNotIn("Hranice 31. 8. 2025", body)
        self.assertNotIn("Hranice 1. 9. 2026", body)

    def test_academic_year_column_uses_practice_start_date(self):
        rows = self._csv_rows("&academic_year=2025")
        header, *data = rows
        col = header.index("Akademický rok")
        values = {row[3]: row[col] for row in data}
        self.assertEqual(values["Hranice 1. 9. 2025"], "2025/2026")
        self.assertEqual(values["Hranice 31. 8. 2026"], "2025/2026")

        all_rows = self._csv_rows("")
        header, *data = all_rows
        col = header.index("Akademický rok")
        values = {row[3]: row[col] for row in data}
        self.assertEqual(values["Hranice 31. 8. 2025"], "2024/2025")
        self.assertEqual(values["Hranice 1. 9. 2026"], "2026/2027")

    def test_academic_year_count_uses_same_filter(self):
        self.assertEqual(ExportService.get_count({"academic_year": 2025}, dept_ids=None), 2)

    def test_invalid_academic_year_returns_400(self):
        response = self.client.get("/api/export-data/?format=csv&academic_year=abc")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Neplatný akademický rok.")

    def test_old_year_parameter_still_works(self):
        rows = self._csv_rows("&year=2025")
        body = "\n".join(",".join(row) for row in rows)
        self.assertIn("Hranice 31. 8. 2025", body)
        self.assertIn("Hranice 1. 9. 2025", body)
        self.assertNotIn("Hranice 31. 8. 2026", body)
        self.assertNotIn("Hranice 1. 9. 2026", body)

    def test_async_export_applies_academic_year(self):
        from api.tasks import export_data_async

        export_id = "test-export-academic-year"
        cache.delete(f"export_{export_id}")
        export_data_async(export_id, {"academic_year": 2025}, "csv", self.admin.pk)

        self.assertEqual(cache.get(f"export_{export_id}_status"), "completed")
        body = cache.get(f"export_{export_id}")
        self.assertIn("Hranice 1. 9. 2025", body)
        self.assertIn("Hranice 31. 8. 2026", body)
        self.assertNotIn("Hranice 31. 8. 2025", body)
        self.assertNotIn("Hranice 1. 9. 2026", body)
