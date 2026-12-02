"""WP-13 — editace individuální praxe po zamítnutí obsahu (R-03, TC-15-03)."""

import io
import zipfile
from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from notifications.models import Notification
from rest_framework import status
from rest_framework.test import APIClient

from department.models import Department
from practices.models import ProgressStatus
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from subject.models import Subject
from users.models import ApprovalStatus, ProfessorUser, StagRole, StagRoleEnum, StudentUser


def _pdf(name="detaily.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4 obsah", content_type="application/pdf")


def _docx(name="detaily.docx"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    buffer.seek(0)
    return SimpleUploadedFile(
        name,
        buffer.read(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


class WP13Base(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.dept = Department.objects.create(department_name="Informatika", department_code="KI")
        self.subject = Subject.objects.create(subject_name="Praxe", subject_code="KI/PRAX", department=self.dept, min_hours=480)

        self.student = StudentUser.objects.create(email="student@wp13.test", first_name="Stu", last_name="Dent", is_active=True)
        self.other_student = StudentUser.objects.create(email="other@wp13.test", first_name="Ji", last_name="Ný", is_active=True)

        vy_role, _ = StagRole.objects.get_or_create(role=StagRoleEnum.VY, defaults={"role_name": "Vyučující"})
        self.garant = ProfessorUser.objects.create(
            email="garant@wp13.test",
            first_name="Ga",
            last_name="Rant",
            is_active=True,
            stag_role=vy_role,
            department=self.dept,
            is_garant_praxe=True,
        )
        self.subject.subject_manager = self.garant
        self.subject.save(update_fields=["subject_manager"])

    def _payload(self, **overrides):
        data = {
            "employer_name": "Externí Firma s.r.o.",
            "contact_person": "Jan Novák",
            "contact_email": "jan@firma.cz",
            "ico": "12345678",
            "address": "Náměstí 1, Praha",
            "contact_phone": "+420123456789",
            "external_details_file": _pdf(),
            "subject_id": self.subject.subject_id,
            "title": "Individuální praxe",
            "description": "Popis praxe",
            "responsibilities": "Náplň praxe",
            "available_positions": 1,
            "start_date": (date.today() + timedelta(days=10)).strftime("%d.%m.%Y"),
            "coefficient": 1.0,
        }
        data.update(overrides)
        return data

    def _create_external(self, student=None):
        student = student or self.student
        self.client.force_authenticate(user=student)
        response = self.client.post("/api/practices/external/", self._payload())
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        return StudentPractice.objects.get(practice_id=response.data["practice_id"])

    def _reject_content(self, sp, reason="Obsah neodpovídá studijnímu programu."):
        self.client.force_authenticate(user=self.garant)
        response = self.client.post(
            f"/api/student-practices/{sp.pk}/transition/",
            {"target_state": StudentPracticeWorkflowState.CONTENT_REJECTED.value, "reason": reason},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTENT_REJECTED)
        return sp


class WP13ExternalUpdateTests(WP13Base):
    """TC-15-03: student upraví parametry praxe → Čeká na schválení obsahu."""

    def test_owner_updates_rejected_practice_and_resubmits(self):
        sp = self._create_external()
        sp = self._reject_content(sp)
        Notification.objects.filter(recipient=self.garant).delete()

        self.client.force_authenticate(user=self.student)
        payload = self._payload(
            employer_name="Nová Firma a.s.",
            title="Upravená individuální praxe",
            responsibilities="Upravená náplň praxe",
        )
        payload.pop("external_details_file")  # příloha se při úpravě nemění → volitelná
        response = self.client.put(f"/api/practices/external/{sp.pk}/", payload)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL)
        sp.practice.refresh_from_db()
        self.assertEqual(sp.practice.title, "Upravená individuální praxe")
        self.assertEqual(sp.practice.external_employer.name, "Nová Firma a.s.")
        self.assertEqual(sp.practice.external_employer.contact_name, "Jan Novák")

        notification = Notification.objects.filter(
            recipient=self.garant,
            verb="CONTENT_RESUBMITTED",
            object_id=sp.student_practice_id,
        ).first()
        self.assertIsNotNone(notification, "garant má dostat notifikaci o opětovném odeslání")

    def test_update_without_new_file_keeps_existing_attachment(self):
        """P1: PUT bez nové přílohy (explicitní null) nesmí smazat uložený soubor."""
        sp = self._create_external()
        sp = self._reject_content(sp)
        sp.practice.refresh_from_db()
        original_name = sp.practice.external_details_file.name
        self.assertTrue(original_name)

        self.client.force_authenticate(user=self.student)
        payload = self._payload(title="Upravená praxe bez nové přílohy")
        payload["external_details_file"] = None
        response = self.client.put(f"/api/practices/external/{sp.pk}/", payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        sp.practice.refresh_from_db()
        self.assertEqual(sp.practice.title, "Upravená praxe bez nové přílohy")
        self.assertEqual(sp.practice.external_details_file.name, original_name)
        self.assertTrue(sp.practice.external_details_file.storage.exists(original_name))

    def test_second_application_cannot_edit_practice(self):
        """P2a: druhá přihláška na tutéž praxi (i v CONTENT_REJECTED) úpravu nesmí."""
        sp = self._create_external()
        sp = self._reject_content(sp)

        second = StudentPractice.objects.create(
            user=self.other_student,
            practice=sp.practice,
            application_date=date.today(),
            start_date=sp.practice.start_date,
            end_date=sp.practice.end_date,
            workflow_state=StudentPracticeWorkflowState.CONTENT_REJECTED,
            approval_status=ApprovalStatus.PENDING,
            progress_status=ProgressStatus.NOT_STARTED,
        )

        self.client.force_authenticate(user=self.other_student)
        response = self.client.put(f"/api/practices/external/{second.pk}/", self._payload(title="Cizí úprava"))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("vytvořil", str(response.data))
        sp.practice.refresh_from_db()
        self.assertEqual(sp.practice.title, "Individuální praxe")

    def test_endpoints_without_id_return_405(self):
        """P3: GET/PUT/PATCH na external/ bez id vrací 405, ne 500."""
        self.client.force_authenticate(user=self.student)
        url = "/api/practices/external/"

        self.assertEqual(self.client.get(url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.client.put(url, self._payload()).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.client.patch(url, {"title": "x"}).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_prefill_returns_external_employer_data(self):
        sp = self._create_external()
        sp = self._reject_content(sp)

        self.client.force_authenticate(user=self.student)
        response = self.client.get(f"/api/practices/external/{sp.pk}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["employer_name"], "Externí Firma s.r.o.")
        self.assertEqual(response.data["contact_email"], "jan@firma.cz")
        self.assertEqual(response.data["workflow_status"], "CONTENT_REJECTED")
        self.assertEqual(response.data["subject_id"], self.subject.subject_id)
        self.assertEqual(response.data["title"], "Individuální praxe")

    def test_foreign_student_is_forbidden(self):
        sp = self._create_external()
        sp = self._reject_content(sp)

        self.client.force_authenticate(user=self.other_student)
        response = self.client.put(
            f"/api/practices/external/{sp.pk}/",
            self._payload(title="Cizí úprava"),
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        sp.practice.refresh_from_db()
        self.assertEqual(sp.practice.title, "Individuální praxe")

    def test_update_in_other_state_is_rejected(self):
        sp = self._create_external()  # AWAITING_CONTENT_APPROVAL

        self.client.force_authenticate(user=self.student)
        response = self.client.put(f"/api/practices/external/{sp.pk}/", self._payload(title="Předčasná úprava"))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        sp.practice.refresh_from_db()
        self.assertEqual(sp.practice.title, "Individuální praxe")

    def test_docx_attachment_is_rejected(self):
        sp = self._create_external()
        sp = self._reject_content(sp)

        self.client.force_authenticate(user=self.student)
        response = self.client.put(
            f"/api/practices/external/{sp.pk}/",
            self._payload(external_details_file=_docx()),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Povolený formát přílohy je pouze PDF.", str(response.data))
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTENT_REJECTED)
