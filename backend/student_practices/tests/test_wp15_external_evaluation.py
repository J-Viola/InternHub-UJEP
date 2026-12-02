"""WP-15 / R-10: hodnocení individuální praxe externím mentorem bez přihlášení.

Pokrývá podepsaný token (30 dní), veřejné GET/POST endpointy, e-mail mentrovi
při přechodu do ENDED u externí praxe a dohledatelnost na kartě praxe.
"""

import time
from datetime import date, timedelta
from unittest.mock import patch

from django.core import mail, signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from department.models import Department
from practices.models import ExternalEmployerInfo, Practice, ProgressStatus
from student_practices.models import (
    Evaluation,
    StudentPractice,
    StudentPracticeWorkflowState,
)
from student_practices.services import StudentPracticeService
from subject.models import Subject
from users.models import (
    ApprovalStatus,
    EmployerProfile,
    OrganizationRole,
    OrganizationUser,
    StudentUser,
)

SALT = "external-evaluation"


class ExternalEvaluationBaseTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(department_name="IT", department_code="IT")
        self.subject = Subject.objects.create(subject_name="Praxe", subject_code="PRX", department=self.department)

        self.student = StudentUser.objects.create(
            email="student@wp15.test",
            first_name="Jan",
            last_name="Novák",
            is_active=True,
        )
        self.external_info = ExternalEmployerInfo.objects.create(
            name="Externí firma s.r.o.",
            contact_name="Mentor Externí",
            contact_email="mentor@external.test",
            created_by=self.student,
        )
        self.practice = Practice.objects.create(
            title="Individuální praxe",
            subject=self.subject,
            is_external=True,
            external_employer=self.external_info,
            contact_email="fallback@external.test",
            start_date=date.today() - timedelta(days=60),
            end_date=date.today() - timedelta(days=10),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            available_positions=1,
        )
        self.sp = StudentPractice.objects.create(
            user=self.student,
            practice=self.practice,
            start_date=date.today() - timedelta(days=60),
            end_date=date.today() - timedelta(days=10),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            workflow_state=StudentPracticeWorkflowState.ENDED,
            school_approved=True,
            employer_approved=True,
            hours_completed=140,
        )

    def _token(self, sp=None):
        sp = sp if sp is not None else self.sp
        return signing.dumps({"sp": sp.student_practice_id}, salt=SALT)

    def _url(self, token=None):
        token = token if token is not None else self._token()
        return f"/api/student-practices/external-evaluation/{token}/"

    def _pdf(self, name="evaluation.pdf"):
        return SimpleUploadedFile(name, b"%PDF-1.4 fake pdf", content_type="application/pdf")

    def _payload(self, **overrides):
        data = {
            "expertise_rating": 5,
            "expertise_comment": "Výborná odbornost.",
            "communication_rating": 4,
            "communication_comment": "Dobrá komunikace.",
            "initiative_rating": 5,
            "initiative_comment": "Velmi aktivní.",
            "overall_comment": "Doporučuji.",
            "hours_completed": 140,
            "pdf_file": self._pdf(),
        }
        data.update(overrides)
        return data

    def _end_via_service(self, sp):
        return StudentPracticeService.transition_student_practice_state(
            sp,
            StudentPracticeWorkflowState.ENDED,
            actor=self.student,
            check_role=False,
        )


class ExternalEvaluationTokenTests(ExternalEvaluationBaseTests):
    def test_valid_token_get_returns_only_form_data(self):
        response = self.client.get(self._url())

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(response.data.keys()),
            {
                "practice_title",
                "student_name",
                "employer_name",
                "contact_name",
                "start_date",
                "end_date",
                "hours_completed",
            },
        )
        self.assertEqual(response.data["practice_title"], "Individuální praxe")
        self.assertEqual(response.data["student_name"], "Jan Novák")
        self.assertEqual(response.data["employer_name"], "Externí firma s.r.o.")
        self.assertEqual(response.data["contact_name"], "Mentor Externí")
        self.assertEqual(response.data["hours_completed"], 140)

    def test_valid_token_post_creates_evaluation_without_user(self):
        response = self.client.post(self._url(), self._payload(), format="multipart")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        evaluation = Evaluation.objects.get(student_practice=self.sp)
        self.assertIsNone(evaluation.evaluated_by)
        self.assertEqual(evaluation.external_evaluator_name, "Mentor Externí")
        self.assertEqual(evaluation.expertise_rating, 5)
        self.assertEqual(evaluation.hours_completed, 140)
        self.assertTrue(evaluation.pdf_file)
        self.assertTrue(evaluation.pdf_protokol)
        self.assertTrue(response.data["evaluation_id"])

    def test_expired_token_is_rejected(self):
        # Podepiš token s časem posunutým o 31 dní do minulosti — ověřuje se
        # skutečný max_age v signing.loads, ne jen podvržený timestamp.
        past = time.time() - 31 * 24 * 3600
        with patch("django.core.signing.time.time", return_value=past):
            token = self._token()

        response = self.client.get(self._url(token))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], "Odkaz je neplatný nebo vypršel.")
        self.assertNotIn("practice_title", response.data)

    def test_invalid_token_is_rejected_without_leaking_data(self):
        response = self.client.get(self._url("nesmyslny-token"))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], "Odkaz je neplatný nebo vypršel.")
        self.assertNotIn("student_name", response.data)

    def test_already_evaluated_token_is_rejected(self):
        Evaluation.objects.create(student_practice=self.sp, evaluated_by=None, external_evaluator_name="Mentor")

        response = self.client.get(self._url())

        self.assertEqual(response.data["detail"], "Hodnocení už bylo odesláno.")
        self.assertNotIn("practice_title", response.data)

    def test_already_evaluated_token_still_reports_used_after_completed(self):
        token = self._token()
        Evaluation.objects.create(student_practice=self.sp, evaluated_by=None, external_evaluator_name="Mentor")
        self.sp.workflow_state = StudentPracticeWorkflowState.COMPLETED
        self.sp.save(update_fields=["workflow_state"])

        response = self.client.get(self._url(token))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], "Hodnocení už bylo odesláno.")
        self.assertNotIn("practice_title", response.data)

    def test_practice_not_ended_is_rejected(self):
        self.sp.workflow_state = StudentPracticeWorkflowState.STARTED
        self.sp.save(update_fields=["workflow_state"])

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], "Odkaz je neplatný nebo vypršel.")

    def test_non_external_practice_is_rejected(self):
        org_user = OrganizationUser.objects.create(
            email="org@wp15.test",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        employer = EmployerProfile.objects.create(
            employer_id=org_user.id,
            company_name="Katalogová firma",
            approval_status=ApprovalStatus.APPROVED,
        )
        practice = Practice.objects.create(
            title="Katalogová praxe",
            employer=employer,
            subject=self.subject,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            available_positions=1,
        )
        sp = StudentPractice.objects.create(
            user=self.student,
            practice=practice,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            workflow_state=StudentPracticeWorkflowState.ENDED,
            school_approved=True,
            employer_approved=True,
        )

        response = self.client.get(self._url(self._token(sp)))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], "Odkaz je neplatný nebo vypršel.")

    def test_duplicate_post_creates_only_one_evaluation(self):
        first = self.client.post(self._url(), self._payload(), format="multipart")
        second = self.client.post(self._url(), self._payload(), format="multipart")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertIn(second.status_code, (status.HTTP_400_BAD_REQUEST, status.HTTP_409_CONFLICT))
        self.assertEqual(second.data["detail"], "Hodnocení už bylo odesláno.")
        self.assertEqual(Evaluation.objects.filter(student_practice=self.sp).count(), 1)

    def test_post_requires_pdf(self):
        payload = self._payload()
        payload.pop("pdf_file")

        response = self.client.post(self._url(), payload, format="multipart")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Evaluation.objects.filter(student_practice=self.sp).exists())

    def test_post_rejects_non_pdf_file(self):
        response = self.client.post(
            self._url(),
            self._payload(pdf_file=self._pdf("evaluation.docx")),
            format="multipart",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Evaluation.objects.filter(student_practice=self.sp).exists())

    def test_post_rejects_rating_out_of_range(self):
        response = self.client.post(
            self._url(),
            self._payload(expertise_rating=6),
            format="multipart",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Evaluation.objects.filter(student_practice=self.sp).exists())

    def test_card_exposes_external_evaluator(self):
        Evaluation.objects.create(
            student_practice=self.sp,
            evaluated_by=None,
            external_evaluator_name="Mentor Externí",
        )
        self.client.force_authenticate(user=self.student)

        response = self.client.get(f"/api/student-practices/{self.sp.student_practice_id}")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.data["evaluation"])
        self.assertEqual(response.data["evaluation"]["external_evaluator_name"], "Mentor Externí")
        self.assertIsNone(response.data["evaluation"]["evaluated_by_name"])


class ExternalEvaluationEmailTests(ExternalEvaluationBaseTests):
    def test_email_with_link_sent_on_ended_for_external_practice(self):
        self.sp.workflow_state = StudentPracticeWorkflowState.STARTED
        self.sp.save(update_fields=["workflow_state"])

        with self.captureOnCommitCallbacks(execute=True):
            self._end_via_service(self.sp)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["mentor@external.test"])
        self.assertIn("/evaluace-externi/", message.body)
        token = message.body.split("/evaluace-externi/")[1].split()[0].strip()
        signed = signing.loads(token, salt=SALT, max_age=30 * 24 * 3600)
        self.assertEqual(signed["sp"], self.sp.student_practice_id)

    def test_no_email_for_catalogue_practice(self):
        org_user = OrganizationUser.objects.create(
            email="org2@wp15.test",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        employer = EmployerProfile.objects.create(
            employer_id=org_user.id,
            company_name="Katalogová firma",
            approval_status=ApprovalStatus.APPROVED,
        )
        practice = Practice.objects.create(
            title="Katalogová praxe",
            employer=employer,
            subject=self.subject,
            contact_email="kontakt@katalog.test",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            available_positions=1,
        )
        sp = StudentPractice.objects.create(
            user=self.student,
            practice=practice,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.IN_PROGRESS,
            workflow_state=StudentPracticeWorkflowState.STARTED,
            school_approved=True,
            employer_approved=True,
        )

        with self.captureOnCommitCallbacks(execute=True):
            self._end_via_service(sp)

        self.assertEqual(len(mail.outbox), 0)

    def test_command_auto_end_sends_email_for_external_practice(self):
        self.sp.workflow_state = StudentPracticeWorkflowState.STARTED
        self.sp.practice.end_date = date.today()
        self.sp.practice.save(update_fields=["end_date"])
        self.sp.end_date = date.today()
        self.sp.save(update_fields=["workflow_state", "end_date"])

        with self.captureOnCommitCallbacks(execute=True):
            call_command("auto_start_end_practices")

        self.sp.refresh_from_db()
        self.assertEqual(self.sp.workflow_state, StudentPracticeWorkflowState.ENDED)
        self.assertTrue(any(m.to == ["mentor@external.test"] for m in mail.outbox))
        self.assertTrue(any("/evaluace-externi/" in m.body for m in mail.outbox))

    def test_email_uses_fallback_address_and_name(self):
        self.external_info.contact_email = ""
        self.external_info.contact_name = ""
        self.external_info.save(update_fields=["contact_email", "contact_name"])
        self.practice.mentor_name = "Náhradní Mentor"
        self.practice.save(update_fields=["mentor_name"])
        self.sp.workflow_state = StudentPracticeWorkflowState.STARTED
        self.sp.save(update_fields=["workflow_state"])

        with self.captureOnCommitCallbacks(execute=True):
            self._end_via_service(self.sp)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["fallback@external.test"])
        self.assertIn("Náhradní Mentor", mail.outbox[0].body)

    def test_email_not_sent_when_evaluation_already_exists(self):
        Evaluation.objects.create(
            student_practice=self.sp,
            evaluated_by=None,
            external_evaluator_name="Mentor Externí",
        )
        self.sp.workflow_state = StudentPracticeWorkflowState.STARTED
        self.sp.save(update_fields=["workflow_state"])

        with self.captureOnCommitCallbacks(execute=True):
            self._end_via_service(self.sp)

        self.assertEqual(len(mail.outbox), 0)
