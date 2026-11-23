"""WP-1 — akceptační nálezy A-L1-01/A-L1-02/A-L1-04/A-L1-08/A-L3-06/C-01/C-05/R-09."""

import io
import zipfile
from datetime import date, timedelta

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from department.models import Department
from practices.models import ApplicationClosureReason, Practice, PracticeWorkflowState, ProgressStatus
from subject.models import Subject
from users.models import (
    ActionLog,
    ApprovalStatus,
    EmployerProfile,
    OrganizationRole,
    OrganizationUser,
    ProfessorUser,
    StagRole,
    StagRoleEnum,
    StudentUser,
    User,
)


def _practice(title, employer, subject, start=None, end=None, **kwargs):
    defaults = {
        "description": "Popis",
        "workflow_state": PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
        "approval_status": ApprovalStatus.APPROVED,
        "progress_status": ProgressStatus.NOT_STARTED,
        "is_active": True,
    }
    defaults.update(kwargs)
    return Practice.objects.create(
        title=title,
        employer=employer,
        subject=subject,
        start_date=start,
        end_date=end,
        **defaults,
    )


class WP01Base(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.dept = Department.objects.create(department_name="Informatika", department_code="KI")
        self.subject = Subject.objects.create(subject_name="Praxe", subject_code="KI/PRAX", department=self.dept, min_hours=480)

        self.org_user = OrganizationUser.objects.create(
            email="org@wp01.test",
            password="pass",
            first_name="Org",
            last_name="Owner",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        self.employer = EmployerProfile.objects.create(
            employer_id=self.org_user.id,
            company_name="WP01 Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.org_user.employer_profile = self.employer
        self.org_user.save(update_fields=["employer_profile"])

        self.other_org_user = OrganizationUser.objects.create(
            email="other-org@wp01.test",
            password="pass",
            first_name="Other",
            last_name="Owner",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        self.other_employer = EmployerProfile.objects.create(
            employer_id=self.other_org_user.id,
            company_name="Other Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.other_org_user.employer_profile = self.other_employer
        self.other_org_user.save(update_fields=["employer_profile"])

        self.student = StudentUser.objects.create(
            email="student@wp01.test",
            first_name="Stu",
            last_name="Dent",
            is_active=True,
        )

        vy_role, _ = StagRole.objects.get_or_create(role=StagRoleEnum.VY, defaults={"role_name": "Vyučující"})
        self.professor = ProfessorUser.objects.create(
            email="prof@wp01.test",
            first_name="Pro",
            last_name="Fesor",
            is_active=True,
            stag_role=vy_role,
            department=self.dept,
            is_garant_praxe=True,
        )

        other_dept = Department.objects.create(department_name="Jiná", department_code="JIN")
        self.foreign_professor = ProfessorUser.objects.create(
            email="foreign-prof@wp01.test",
            first_name="Cizí",
            last_name="Profesor",
            is_active=True,
            stag_role=vy_role,
            department=other_dept,
            is_garant_praxe=True,
        )

        # kontaktní osoba nabídky (pro e-maily)
        self.subject.subject_manager = self.professor
        self.subject.save(update_fields=["subject_manager"])


class WP01DurationFilterTests(WP01Base):
    """A-L1-04 / R-07 — Délka v měsících ze start_date/end_date."""

    def setUp(self):
        super().setUp()
        today = date.today()
        self.short = _practice("Krátká 45 dní", self.employer, self.subject, today + timedelta(days=10), today + timedelta(days=55))
        self.boundary = _practice("Přesně 60 dní", self.employer, self.subject, today + timedelta(days=10), today + timedelta(days=70))
        self.long = _practice("Dlouhá 130 dní", self.employer, self.subject, today + timedelta(days=10), today + timedelta(days=140))
        self.no_dates = _practice("Bez dat", self.employer, self.subject, None, None)

    def _titles(self, params):
        self.client.force_authenticate(user=self.student)
        response = self.client.get("/api/practices/student/", params)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.data["results"] if "results" in response.data else response.data
        return {item["title"] for item in data}

    def test_min_duration_is_months_of_real_date_range(self):
        self.assertEqual(self._titles({"min_duration": 1}), {"Krátká 45 dní", "Přesně 60 dní", "Dlouhá 130 dní"})
        self.assertEqual(self._titles({"min_duration": 3}), {"Dlouhá 130 dní"})

    def test_max_duration_is_months_of_real_date_range(self):
        self.assertEqual(self._titles({"max_duration": 2}), {"Krátká 45 dní", "Přesně 60 dní"})
        self.assertEqual(self._titles({"max_duration": 1}), set())

    def test_min_and_max_duration_combined(self):
        self.assertEqual(self._titles({"min_duration": 1, "max_duration": 3}), {"Krátká 45 dní", "Přesně 60 dní"})

    def test_offers_without_dates_are_excluded(self):
        self.assertNotIn("Bez dat", self._titles({"min_duration": 1}))
        self.assertNotIn("Bez dat", self._titles({"max_duration": 6}))


class WP01EmailTests(WP01Base):
    """A-L1-01 — jeden e-mail na událost."""

    def _practice_payload(self):
        return {
            "subject_id": self.subject.subject_id,
            "title": "Nová nabídka",
            "description": "Popis",
            "responsibilities": "Náplň",
            "mentor_name": "Jan Mentor",
            "contact_email": "mentor@wp01.test",
            "start_date": (date.today() + timedelta(days=10)).strftime("%d.%m.%Y"),
        }

    def test_create_practice_sends_only_localized_email(self):
        self.client.force_authenticate(user=self.org_user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/api/practices/employer/", self._practice_payload())
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(len(mail.outbox), 1, [m.subject for m in mail.outbox])
        self.assertEqual(mail.outbox[0].subject, "Nová nabídka praxe ke schválení")

    def test_approve_sends_single_localized_email(self):
        practice = _practice(
            "Čeká na schválení",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
            workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
        )
        self.client.force_authenticate(user=self.professor)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"/api/practices/staff/{practice.practice_id}/approve/",
                {"approval_status": dict(ApprovalStatus.choices()).get(ApprovalStatus.APPROVED)},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(len(mail.outbox), 1, [m.subject for m in mail.outbox])
        self.assertIn("Stav Vaší nabídky praxe", mail.outbox[0].subject)

    def test_transition_reject_sends_single_email_with_reason(self):
        practice = _practice(
            "Zamítnutí přes transition",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
            workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
        )
        self.client.force_authenticate(user=self.professor)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"/api/practices/{practice.practice_id}/transition/",
                {"target_state": PracticeWorkflowState.CONTENT_REJECTED.value, "reason": "Nevhodný popis"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(len(mail.outbox), 1, [m.subject for m in mail.outbox])
        self.assertEqual(mail.outbox[0].subject, "Stav Vaší nabídky praxe: Zamítnuta")
        self.assertIn("Zamítnutí přes transition", mail.outbox[0].body)
        self.assertIn("Důvod: Nevhodný popis", mail.outbox[0].body)

    def test_apply_sends_single_email_to_contact_person(self):
        practice = _practice(
            "Otevřená nabídka",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
            available_positions=5,
        )
        self.client.force_authenticate(user=self.student)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/api/practices/student/apply/", {"practice": practice.practice_id}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        contact_emails = [message for message in mail.outbox if self.org_user.email in message.to]
        self.assertEqual(len(contact_emails), 1, [m.subject for m in mail.outbox])
        self.assertIn("Nová přihláška na praxi", contact_emails[0].subject)


class WP01TransitionRejectionTests(WP01Base):
    """C-01 / A-L1-02 / H-11 — zamítnutí inzerátu přes transition."""

    def setUp(self):
        super().setUp()
        self.practice = _practice(
            "Ke schválení",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
            workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
        )

    def test_transition_reject_requires_and_keeps_reason(self):
        self.client.force_authenticate(user=self.professor)
        url = f"/api/practices/{self.practice.practice_id}/transition/"
        missing = self.client.post(url, {"target_state": PracticeWorkflowState.CONTENT_REJECTED.value}, format="json")
        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Důvod zamítnutí je povinný.", str(missing.data))

        response = self.client.post(
            url,
            {"target_state": PracticeWorkflowState.CONTENT_REJECTED.value, "reason": "Chybí náplň"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.practice.refresh_from_db()
        self.assertEqual(self.practice.workflow_state, PracticeWorkflowState.CONTENT_REJECTED)
        self.assertEqual(self.practice.approval_status, ApprovalStatus.REJECTED)
        log = ActionLog.objects.filter(
            object_type="Practice",
            object_id=self.practice.pk,
            action_description__contains="CONTENT_REJECTED",
        ).latest("action_id")
        self.assertIn("Chybí náplň", log.action_description)

    def test_transition_approve_sets_approval_approved(self):
        self.client.force_authenticate(user=self.professor)
        response = self.client.post(
            f"/api/practices/{self.practice.practice_id}/transition/",
            {"target_state": PracticeWorkflowState.CONTENT_APPROVED.value},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.practice.refresh_from_db()
        self.assertEqual(self.practice.approval_status, ApprovalStatus.APPROVED)

    def test_transition_reject_foreign_department_forbidden(self):
        self.client.force_authenticate(user=self.foreign_professor)
        response = self.client.post(
            f"/api/practices/{self.practice.practice_id}/transition/",
            {"target_state": PracticeWorkflowState.CONTENT_REJECTED.value, "reason": "Cizí katedra"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_old_approve_endpoint_rejects_rejection(self):
        self.client.force_authenticate(user=self.professor)
        response = self.client.post(
            f"/api/practices/staff/{self.practice.practice_id}/approve/",
            {"approval_status": dict(ApprovalStatus.choices()).get(ApprovalStatus.REJECTED)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("/transition/", response.data["detail"])
        self.practice.refresh_from_db()
        self.assertEqual(self.practice.approval_status, ApprovalStatus.PENDING)

    def test_old_approve_endpoint_has_no_hardcoded_audit_reason(self):
        self.client.force_authenticate(user=self.professor)
        response = self.client.post(
            f"/api/practices/staff/{self.practice.practice_id}/approve/",
            {"approval_status": dict(ApprovalStatus.choices()).get(ApprovalStatus.APPROVED)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        log = ActionLog.objects.filter(
            object_type="Practice",
            object_id=self.practice.pk,
            action_description__contains="-> CONTENT_APPROVED",
        ).latest("action_id")
        self.assertNotIn("Schváleno přes starý approve endpoint", log.action_description)
        self.assertNotIn("důvod:", log.action_description)
        self.assertNotIn("duvod:", log.action_description)


class WP01PendingDetailTests(WP01Base):
    """A-L1-08 (DK-04) — detail čekající nabídky."""

    def setUp(self):
        super().setUp()
        self.practice = _practice(
            "Čekající nabídka",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
            workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
        )
        self.url = f"/api/practices/student/{self.practice.practice_id}/"

    def test_garant_gets_pending_detail(self):
        self.client.force_authenticate(user=self.professor)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Čekající nabídka")

    def test_owner_organization_gets_pending_detail(self):
        self.client.force_authenticate(user=self.org_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Čekající nabídka")

    def test_same_employer_non_contact_organization_gets_pending_detail(self):
        """Organizační uživatel stejného employeru (ne contact_user) vidí detail."""
        colleague = OrganizationUser.objects.create(
            email="colleague@wp01.test",
            password="pass",
            first_name="Kol",
            last_name="Lega",
            is_active=True,
            organization_role=OrganizationRole.INSERTER,
        )
        colleague.employer_profile = self.employer
        colleague.save(update_fields=["employer_profile"])
        self.assertNotEqual(self.practice.contact_user_id, colleague.pk)

        self.client.force_authenticate(user=colleague)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Čekající nabídka")

    def test_foreign_professor_gets_404(self):
        self.client.force_authenticate(user=self.foreign_professor)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_foreign_student_gets_404(self):
        self.client.force_authenticate(user=self.student)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_foreign_organization_gets_404(self):
        self.client.force_authenticate(user=self.other_org_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_cancelled_offer_is_404_even_for_owner(self):
        self.practice.is_cancelled = True
        self.practice.save(update_fields=["is_cancelled"])
        self.client.force_authenticate(user=self.org_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class WP01ManualCloseIsActiveTests(WP01Base):
    """C-05 / H-08 — ruční uzavření nesmí nastavit is_active=False."""

    def setUp(self):
        super().setUp()
        self.practice = _practice(
            "Otevřená nabídka",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            contact_user=self.org_user,
        )

    def test_close_applications_keeps_offer_active(self):
        # is_active je nullable — explicitně NULL, uzavření ho musí nastavit na True.
        self.practice.is_active = None
        self.practice.save(update_fields=["is_active"])

        self.client.force_authenticate(user=self.professor)
        response = self.client.post(f"/api/practices/{self.practice.practice_id}/close-applications/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.practice.refresh_from_db()
        self.assertEqual(self.practice.workflow_state, PracticeWorkflowState.CLOSED_FOR_APPLICATIONS)
        self.assertEqual(self.practice.closed_reason, ApplicationClosureReason.MANUAL)
        self.assertIs(self.practice.is_active, True)

    def test_transition_close_keeps_offer_active(self):
        self.practice.is_active = None
        self.practice.save(update_fields=["is_active"])

        self.client.force_authenticate(user=self.professor)
        response = self.client.post(
            f"/api/practices/{self.practice.practice_id}/transition/",
            {"target_state": PracticeWorkflowState.CLOSED_FOR_APPLICATIONS.value},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.practice.refresh_from_db()
        self.assertIs(self.practice.is_active, True)

    def test_closed_offer_stays_in_organization_overview(self):
        self.client.force_authenticate(user=self.professor)
        self.client.post(f"/api/practices/{self.practice.practice_id}/close-applications/", {}, format="json")

        self.client.force_authenticate(user=self.org_user)
        response = self.client.get("/api/practices/employer/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.data["results"] if "results" in response.data else response.data
        ids = {item["practice_id"] for item in data}
        self.assertIn(self.practice.practice_id, ids)


class WP01AuditDiacriticsTests(WP01Base):
    """A-L3-06 — diakritika auditních popisů v practices/."""

    def test_transition_log_has_diacritics(self):
        practice = _practice(
            "Přechod",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
            workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
        )
        self.client.force_authenticate(user=self.professor)
        self.client.post(
            f"/api/practices/{practice.practice_id}/transition/",
            {"target_state": PracticeWorkflowState.CONTENT_REJECTED.value, "reason": "Důvod test"},
            format="json",
        )
        log = ActionLog.objects.filter(
            object_type="Practice",
            object_id=practice.pk,
            action_description__contains="CONTENT_REJECTED",
        ).latest("action_id")
        self.assertIn("Přechod stavu praxe", log.action_description)
        self.assertIn("(důvod: Důvod test)", log.action_description)

    def test_cancel_log_has_diacritics(self):
        practice = _practice(
            "Storno",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
        )
        admin = User.objects.create_user(email="admin@wp01.test", password="pass", is_active=True, is_staff=True, is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.post(f"/api/practices/{practice.practice_id}/cancel/", {"reason": "Rušení"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        log = ActionLog.objects.filter(object_type="Practice", object_id=practice.pk).latest("action_id")
        self.assertIn("Stornována praxe", log.action_description)

    def test_close_log_has_diacritics(self):
        practice = _practice(
            "Uzavření",
            self.employer,
            self.subject,
            date.today() + timedelta(days=10),
            date.today() + timedelta(days=100),
        )
        self.client.force_authenticate(user=self.professor)
        self.client.post(f"/api/practices/{practice.practice_id}/close-applications/", {}, format="json")
        log = ActionLog.objects.filter(object_type="Practice", object_id=practice.pk).latest("action_id")
        self.assertIn("Uzavření sběru přihlášek praxe", log.action_description)
        self.assertIn("z důvodu MANUAL", log.action_description)


class WP01ExternalAttachmentTests(WP01Base):
    """R-09 — příloha individuální praxe jen PDF."""

    def _payload(self, uploaded_file):
        return {
            "employer_name": "Externí Firma s.r.o.",
            "external_details_file": uploaded_file,
            "subject_id": self.subject.subject_id,
            "title": "Externí praxe",
            "description": "Popis",
            "start_date": date.today().strftime("%d.%m.%Y"),
        }

    @staticmethod
    def _docx():
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", "<w:document/>")
        buffer.seek(0)
        return SimpleUploadedFile(
            "detaily.docx",
            buffer.read(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def test_docx_attachment_is_rejected(self):
        self.client.force_authenticate(user=self.student)
        response = self.client.post("/api/practices/external/", self._payload(self._docx()))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Povolený formát přílohy je pouze PDF.", str(response.data))

    def test_pdf_attachment_is_accepted(self):
        self.client.force_authenticate(user=self.student)
        pdf = SimpleUploadedFile("detaily.pdf", b"%PDF-1.4 obsah", content_type="application/pdf")
        response = self.client.post("/api/practices/external/", self._payload(pdf))
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
