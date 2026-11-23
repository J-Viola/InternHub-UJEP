"""WP-2 – akceptační nálezy backendu `student_practices`.

Pokrývá:
- A-L2-04 / A-L4-01 / A-L4-02 – „Nevyřízené“ seznamy podle `workflow_state`,
- A-L2-01 – minimální délka důvodu zamítnutí (serializer + API),
- A-L3-03 – in-app notifikace garantovi po nahrání dokumentu,
- H-04 / R-08 – zamítnutí zasmluvněné/ukončené praxe jen admin,
- H-05 – „znovu odeslat“ vyžaduje nový dokument,
- H-06 – výzva mentorovi k hodnocení při ENDED,
- A-L3-06 – diakritika auditních popisů,
- A-L3-04 – organizace smí na kartu praxe vlastní nabídky.
"""

from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from notifications.models import Notification
from rest_framework import status
from rest_framework.test import APIClient

from department.models import Department
from practices.models import Practice, ProgressStatus
from student_practices.models import (
    DocumentStatus,
    DocumentType,
    StudentPractice,
    StudentPracticeWorkflowState,
    UploadedDocument,
)
from student_practices.serializers import TransitionStudentPracticeSerializer
from student_practices.services import StudentPracticeService
from subject.models import Subject
from users.constants import ActionLogType
from users.models import (
    ActionLog,
    ApprovalStatus,
    DepartmentRole,
    EmployerProfile,
    OrganizationRole,
    OrganizationUser,
    ProfessorUser,
    StudentUser,
    User,
)


class WP02BaseTests(TestCase):
    """Společné fixture pro všechny WP-2 nálezy."""

    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(department_name="IT WP2", department_code="WP2")
        self.subject = Subject.objects.create(subject_name="Praxe WP2", subject_code="WP2/01", department=self.department)

        self.student = self._student("wp02-student@test.local")
        self.org_user = OrganizationUser.objects.create(
            email="wp02-org@test.local",
            first_name="Ola",
            last_name="Orgová",
            organization_role=OrganizationRole.OWNER,
            is_active=True,
        )
        self.employer = EmployerProfile.objects.create(
            employer_id=self.org_user.pk,
            company_name="WP2 Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.org_user.employer_profile = self.employer
        self.org_user.save()

        self.garant = ProfessorUser.objects.create(
            email="wp02-garant@test.local",
            first_name="Gustav",
            last_name="Garant",
            department=self.department,
            department_role=DepartmentRole.HEAD,
            is_garant_praxe=True,
            is_active=True,
        )
        self.subject.subject_manager = self.garant
        self.subject.save()

        self.practice = self._practice()
        self.admin = User.objects.create_user(
            email="wp02-admin@test.local",
            password="wp02-only-password",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )

    # --- factories ---------------------------------------------------
    def _student(self, email):
        return StudentUser.objects.create(email=email, first_name="Jan", last_name="Novák", is_active=True)

    def _practice(self, employer=None, title="WP2 praxe", is_external=False):
        return Practice.objects.create(
            title=title,
            employer=employer or self.employer,
            subject=self.subject,
            contact_user=self.org_user if (employer or self.employer) is self.employer else None,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            is_active=True,
            is_external=is_external,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
        )

    def make_sp(self, state, user=None, practice=None, approval_status=ApprovalStatus.PENDING, **extra):
        return StudentPractice.objects.create(
            user=user or self.student,
            practice=practice or self.practice,
            application_date=date.today(),
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            workflow_state=state,
            approval_status=approval_status,
            progress_status=ProgressStatus.NOT_STARTED,
            **extra,
        )

    def _ids(self, response):
        data = response.data
        items = data.get("results", []) if isinstance(data, dict) else data
        return {item["student_practice_id"] for item in items}

    def _transition(self, actor, sp, target, reason=""):
        self.client.force_authenticate(user=actor)
        return self.client.post(
            f"/api/student-practices/{sp.pk}/transition/",
            {"target_state": target.value, "reason": reason},
            format="json",
        )


# ---------------------------------------------------------------------
# 1) A-L2-04 / A-L4-01 / A-L4-02 — „Nevyřízené“ podle workflow_state
# ---------------------------------------------------------------------
class PendingListsTests(WP02BaseTests):
    def test_admin_pending_list_shows_only_actionable_states(self):
        applied = self.make_sp(StudentPracticeWorkflowState.APPLIED, user=self._student("wp02-a-applied@test.local"))
        awaiting_content = self.make_sp(
            StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, user=self._student("wp02-a-content@test.local")
        )
        prelim = self.make_sp(StudentPracticeWorkflowState.PRELIMINARY_APPROVED, user=self._student("wp02-a-prelim@test.local"))
        contracted = self.make_sp(StudentPracticeWorkflowState.CONTRACTED, user=self._student("wp02-a-contract@test.local"))
        rejected = self.make_sp(StudentPracticeWorkflowState.REJECTED, user=self._student("wp02-rejected@test.local"))

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/student-practices/admin-view/pending-practices/")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        ids = self._ids(response)
        self.assertIn(applied.pk, ids)
        self.assertIn(awaiting_content.pk, ids)
        self.assertNotIn(prelim.pk, ids)
        self.assertNotIn(contracted.pk, ids)
        self.assertNotIn(rejected.pk, ids)

        # Po přechodu do PRELIMINARY_APPROVED řádek zmizí a jiné stavy se nevrací.
        StudentPractice.objects.filter(pk=applied.pk).update(workflow_state=StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
        after = self._ids(self.client.get("/api/student-practices/admin-view/pending-practices/"))
        self.assertNotIn(applied.pk, after)
        self.assertIn(awaiting_content.pk, after)
        self.assertNotIn(prelim.pk, after)

    def test_professor_pending_list_shows_only_actionable_states(self):
        applied = self.make_sp(StudentPracticeWorkflowState.APPLIED, user=self._student("wp02-p-applied@test.local"))
        awaiting_content = self.make_sp(
            StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, user=self._student("wp02-p-content@test.local")
        )
        prelim = self.make_sp(StudentPracticeWorkflowState.PRELIMINARY_APPROVED, user=self._student("wp02-p-prelim@test.local"))

        self.client.force_authenticate(user=self.garant)
        response = self.client.get("/api/student-practices/professor-applications/")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        ids = self._ids(response)
        self.assertIn(applied.pk, ids)
        self.assertIn(awaiting_content.pk, ids)
        self.assertNotIn(prelim.pk, ids)

        StudentPractice.objects.filter(pk=applied.pk).update(workflow_state=StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
        after = self._ids(self.client.get("/api/student-practices/professor-applications/"))
        self.assertNotIn(applied.pk, after)
        self.assertIn(awaiting_content.pk, after)

    def test_organization_pending_list_shows_only_preliminary_approved(self):
        prelim = self.make_sp(StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
        applied = self.make_sp(StudentPracticeWorkflowState.APPLIED, user=self._student("wp02-applied@test.local"))

        self.client.force_authenticate(user=self.org_user)
        response = self.client.get("/api/student-practices/organization-applications/")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        ids = self._ids(response)
        self.assertIn(prelim.pk, ids)
        self.assertNotIn(applied.pk, ids)

        StudentPractice.objects.filter(pk=prelim.pk).update(workflow_state=StudentPracticeWorkflowState.AWAITING_CONTRACT)
        after = self._ids(self.client.get("/api/student-practices/organization-applications/"))
        self.assertNotIn(prelim.pk, after)
        self.assertNotIn(applied.pk, after)


# ---------------------------------------------------------------------
# 2) A-L2-01 — důvod zamítnutí min. 10 znaků na serveru
# ---------------------------------------------------------------------
class RejectionReasonLengthTests(WP02BaseTests):
    def test_serializer_requires_ten_characters_for_rejecting_targets(self):
        for target in (
            StudentPracticeWorkflowState.REJECTED,
            StudentPracticeWorkflowState.CONTENT_REJECTED,
            StudentPracticeWorkflowState.DOCUMENTS_REJECTED,
        ):
            with self.subTest(target=target.name):
                short = TransitionStudentPracticeSerializer(data={"target_state": target.value, "reason": "   krátké   "})
                self.assertFalse(short.is_valid())
                self.assertIn("alespoň 10 znaků", str(short.errors["reason"]))

                ok = TransitionStudentPracticeSerializer(data={"target_state": target.value, "reason": "  1234567890  "})
                self.assertTrue(ok.is_valid(), ok.errors)

    def test_serializer_keeps_required_message_for_empty_reason(self):
        missing = TransitionStudentPracticeSerializer(data={"target_state": StudentPracticeWorkflowState.REJECTED.value, "reason": "   "})
        self.assertFalse(missing.is_valid())
        self.assertIn("Důvod zamítnutí je povinný.", str(missing.errors["reason"]))

    def test_api_rejects_short_reason_with_400(self):
        sp = self.make_sp(StudentPracticeWorkflowState.APPLIED)

        response = self._transition(self.garant, sp, StudentPracticeWorkflowState.REJECTED, reason="krátký")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("alespoň 10 znaků", str(response.data))
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.APPLIED)

        ok = self._transition(self.garant, sp, StudentPracticeWorkflowState.REJECTED, reason="Dostatečně dlouhý důvod")
        self.assertEqual(ok.status_code, status.HTTP_200_OK, ok.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.REJECTED)


# ---------------------------------------------------------------------
# 3) A-L3-03 — in-app notifikace garantovi po nahrání dokumentu
# ---------------------------------------------------------------------
class GarantDocumentUploadedNotificationTests(WP02BaseTests):
    def test_upload_creates_in_app_notification_for_garant(self):
        sp = self.make_sp(StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        doc = UploadedDocument.objects.create(document_type=DocumentType.CONTENT, status=DocumentStatus.PENDING)
        StudentPractice.objects.filter(pk=sp.pk).update(content_document=doc)

        self.client.force_authenticate(user=self.student)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"/api/student-practices/upload-document/{doc.pk}",
                {"document": SimpleUploadedFile("obsah.pdf", b"%PDF-1.4 wp02", content_type="application/pdf")},
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        notification = Notification.objects.get(verb="DOCUMENT_UPLOADED", recipient=self.garant)
        self.assertEqual(notification.target, doc)
        self.assertEqual(notification.url, f"/karta-praxe/{sp.pk}")
        self.assertIn("Jan Novák", notification.message)


# ---------------------------------------------------------------------
# 4) H-04 / R-08 — zamítnutí zasmluvněné/ukončené praxe jen admin
# ---------------------------------------------------------------------
class AdminOnlyTerminalRejectionTests(WP02BaseTests):
    def test_garant_cannot_reject_contracted_or_ended(self):
        for state in (StudentPracticeWorkflowState.CONTRACTED, StudentPracticeWorkflowState.ENDED):
            with self.subTest(state=state.name):
                sp = self.make_sp(state, user=self._student(f"wp02-{state.name.lower()}@test.local"))

                response = self._transition(self.garant, sp, StudentPracticeWorkflowState.REJECTED, reason="Dostatečně dlouhý důvod")

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, response.data)
                self.assertIn("vyhrazeno administrátorovi", str(response.data))
                sp.refresh_from_db()
                self.assertEqual(sp.workflow_state, state)

    def test_organization_cannot_reject_contracted(self):
        sp = self.make_sp(StudentPracticeWorkflowState.CONTRACTED)

        response = self._transition(self.org_user, sp, StudentPracticeWorkflowState.REJECTED, reason="Dostatečně dlouhý důvod")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, response.data)
        self.assertIn("vyhrazeno administrátorovi", str(response.data))
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTRACTED)

    def test_admin_can_reject_contracted_and_ended(self):
        for state in (StudentPracticeWorkflowState.CONTRACTED, StudentPracticeWorkflowState.ENDED):
            with self.subTest(state=state.name):
                sp = self.make_sp(state, user=self._student(f"wp02-admin-{state.name.lower()}@test.local"))

                response = self._transition(self.admin, sp, StudentPracticeWorkflowState.REJECTED, reason="Dostatečně dlouhý důvod")

                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                sp.refresh_from_db()
                self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.REJECTED)


# ---------------------------------------------------------------------
# 5) H-05 — „znovu odeslat“ vyžaduje nový dokument
# ---------------------------------------------------------------------
class ResubmitRequiresNewDocumentTests(WP02BaseTests):
    def setUp(self):
        super().setUp()
        self.practice.is_external = True
        self.practice.save()
        self.content = UploadedDocument.objects.create(document_type=DocumentType.CONTENT, status=DocumentStatus.PENDING)
        self.sp = self.make_sp(
            StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL,
            content_document=self.content,
        )
        # garant zamítne obsah (zapíše ActionLog přechodu = čas zamítnutí)
        StudentPracticeService.transition_student_practice_state(
            self.sp,
            StudentPracticeWorkflowState.CONTENT_REJECTED,
            self.garant,
            reason="Obsah neodpovídá studijnímu programu.",
        )
        self.sp.refresh_from_db()

    def test_resubmit_without_new_document_is_rejected(self):
        response = self._transition(self.student, self.sp, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, reason="Opraveno.")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Před opětovným odesláním nahrajte opravený dokument.", str(response.data))
        self.sp.refresh_from_db()
        self.assertEqual(self.sp.workflow_state, StudentPracticeWorkflowState.CONTENT_REJECTED)

    def test_resubmit_after_new_document_upload_succeeds(self):
        self.client.force_authenticate(user=self.student)
        upload = self.client.post(
            f"/api/student-practices/upload-document/{self.content.pk}",
            {"document": SimpleUploadedFile("obsah_oprava.pdf", b"%PDF-1.4 oprava", content_type="application/pdf")},
        )
        self.assertEqual(upload.status_code, status.HTTP_201_CREATED, upload.data)

        response = self._transition(self.student, self.sp, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, reason="Opraveno.")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.sp.refresh_from_db()
        self.assertEqual(self.sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL)

    def _attach_new_document(self, document_type):
        document = UploadedDocument.objects.create(
            document_type=document_type,
            status=DocumentStatus.PENDING,
            uploaded_at=timezone.now(),
        )
        field = {
            DocumentType.CONTRACT: "contract_document",
            DocumentType.FEEDBACK: "feedback_document",
        }[document_type]
        StudentPractice.objects.filter(pk=self.sp.pk).update(**{field: document})
        return document

    def test_new_contract_or_feedback_document_does_not_unlock_resubmit(self):
        """H-05: nový dokument odemyká jen u content dokumentu, ne smlouva/zpráva."""
        for document_type in (DocumentType.CONTRACT, DocumentType.FEEDBACK):
            with self.subTest(document_type=document_type.name):
                self._attach_new_document(document_type)

                response = self._transition(
                    self.student, self.sp, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, reason="Opraveno."
                )

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
                self.assertIn("Před opětovným odesláním nahrajte opravený dokument.", str(response.data))
                self.sp.refresh_from_db()
                self.assertEqual(self.sp.workflow_state, StudentPracticeWorkflowState.CONTENT_REJECTED)

    def test_practice_change_does_not_unlock_resubmit(self):
        """H-05: změna nabídky (practice.save) opětovné odeslání neodemyká."""
        self.practice.title = "Upravená nabídka po zamítnutí"
        self.practice.save()

        response = self._transition(self.student, self.sp, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL, reason="Opraveno.")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        self.assertIn("Před opětovným odesláním nahrajte opravený dokument.", str(response.data))
        self.sp.refresh_from_db()
        self.assertEqual(self.sp.workflow_state, StudentPracticeWorkflowState.CONTENT_REJECTED)

    def test_service_allows_explicit_bypass(self):
        sp = StudentPracticeService.transition_student_practice_state(
            self.sp,
            StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL,
            self.student,
            reason="Opraveno.",
            require_new_document=False,
        )
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL)


# ---------------------------------------------------------------------
# 6) H-06 — výzva mentorovi k hodnocení při ENDED
# ---------------------------------------------------------------------
class EvaluationRequestedOnEndedTests(WP02BaseTests):
    def test_command_asks_contact_user_for_evaluation(self):
        self.practice.start_date = date.today() - timedelta(days=30)
        self.practice.end_date = date.today() - timedelta(days=1)
        self.practice.save()
        sp = self.make_sp(StudentPracticeWorkflowState.STARTED)

        call_command("auto_start_end_practices")

        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

        notification = Notification.objects.get(verb="EVALUATION_REQUESTED")
        self.assertEqual(notification.recipient, self.org_user)
        self.assertEqual(notification.url, f"/evaluace/{sp.pk}")
        self.assertIn("Jan Novák", notification.message)
        self.assertIn("skončila", notification.message)
        self.assertTrue(
            Notification.objects.filter(verb="PRACTICE_ENDED", recipient=self.student).exists(),
            "Notifikace studentovi PRACTICE_ENDED musí zůstat.",
        )

    def test_missing_student_does_not_notify_mentor(self):
        """H-06: bez studenta (smazaný/anonymizovaný účet) se mentor neoslovuje."""
        self.practice.start_date = date.today() - timedelta(days=30)
        self.practice.end_date = date.today() - timedelta(days=1)
        self.practice.save()
        sp = StudentPractice.objects.create(
            user=None,
            practice=self.practice,
            application_date=date.today(),
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            workflow_state=StudentPracticeWorkflowState.STARTED,
            approval_status=ApprovalStatus.PENDING,
            progress_status=ProgressStatus.NOT_STARTED,
        )

        call_command("auto_start_end_practices")

        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)
        self.assertFalse(Notification.objects.filter(verb="EVALUATION_REQUESTED").exists())


# ---------------------------------------------------------------------
# 7) A-L3-06 — diakritika auditních popisů
# ---------------------------------------------------------------------
class AuditDiacriticsTests(WP02BaseTests):
    def test_cancel_description_has_diacritics(self):
        sp = self.make_sp(StudentPracticeWorkflowState.CONTRACTED)

        StudentPracticeService.cancel_student_practice(sp, self.garant, "Zdravotní důvody")

        log = ActionLog.objects.filter(object_id=sp.pk, action_type=ActionLogType.STORNO).latest("action_date")
        self.assertIn("Stornovaná přihláška", log.action_description)
        self.assertIn("původní stav", log.action_description)

    def test_approve_and_reject_descriptions_have_diacritics(self):
        sp = self.make_sp(StudentPracticeWorkflowState.APPLIED)
        StudentPracticeService.transition_student_practice_state(sp, StudentPracticeWorkflowState.PRELIMINARY_APPROVED, self.garant)
        approve_log = ActionLog.objects.filter(object_id=sp.pk, action_type=ActionLogType.APPROVE).latest("action_date")
        self.assertIn("Katedra schválila přihlášku", approve_log.action_description)
        self.assertIn("přechod", approve_log.action_description)

        other = self.make_sp(StudentPracticeWorkflowState.APPLIED, user=self._student("wp02-reject-log@test.local"))
        StudentPracticeService.transition_student_practice_state(
            other, StudentPracticeWorkflowState.REJECTED, self.garant, reason="Dostatečně dlouhý důvod"
        )
        reject_log = ActionLog.objects.filter(object_id=other.pk, action_type=ActionLogType.REJECT).latest("action_date")
        self.assertIn("Přihláška", reject_log.action_description)
        self.assertIn("zamítnuta", reject_log.action_description)
        self.assertIn("přechod", reject_log.action_description)

    def test_reapply_and_auto_transition_descriptions_have_diacritics(self):
        sp = self.make_sp(StudentPracticeWorkflowState.AWAITING_CONTRACT)
        StudentPracticeService.transition_to_awaiting_documents_after_contract_upload(sp, self.garant)

        log = ActionLog.objects.filter(
            object_id=sp.pk, action_type=ActionLogType.STATE_TRANSITION, action_description__contains="uploadu"
        ).latest("action_date")
        self.assertIn("Automaticky přechod", log.action_description)
        self.assertIn("smluvního dokumentu", log.action_description)


# ---------------------------------------------------------------------
# 8) A-L3-04 — organizace na kartu praxe vlastní nabídky
# ---------------------------------------------------------------------
class OrganizationByPracticeAccessTests(WP02BaseTests):
    def _make_org_user(self, email, role, employer=None):
        """Organizační uživatel s danou rolí; bez zaměstnavatele založí vlastní firmu."""
        org_user = OrganizationUser.objects.create(
            email=email,
            first_name="Ola",
            last_name="Orgová",
            organization_role=role,
            is_active=True,
        )
        if employer is None:
            employer = EmployerProfile.objects.create(
                employer_id=org_user.pk,
                company_name=f"Firma {email}",
                approval_status=ApprovalStatus.APPROVED,
            )
        org_user.employer_profile = employer
        org_user.save()
        return org_user

    def _assert_by_practice_and_card(self, actor, practice, student_practice, expected_status):
        self.client.force_authenticate(user=actor)
        applications = self.client.get(f"/api/student-practices/by-practice/{practice.practice_id}")
        card = self.client.get(f"/api/student-practices/{student_practice.pk}")
        self.assertEqual(applications.status_code, expected_status, applications.data)
        self.assertEqual(card.status_code, expected_status, card.data)
        return applications, card

    def test_own_organization_reads_applications_and_card(self):
        """Vlastník i mentor (INSERTER) téže organizace vidí přihlášky i kartu praxe."""
        application = self.make_sp(StudentPracticeWorkflowState.ENDED, approval_status=ApprovalStatus.APPROVED)
        mentor = self._make_org_user("wp02-mentor@test.local", OrganizationRole.INSERTER, employer=self.employer)

        for actor in (self.org_user, mentor):
            with self.subTest(actor=actor.email, role=actor.organization_role.name):
                applications, card = self._assert_by_practice_and_card(actor, self.practice, application, status.HTTP_200_OK)
                self.assertEqual(self._ids(applications), {application.pk})
                self.assertIn("student_practice_status", card.data)

    def test_foreign_organization_denied_applications_and_card(self):
        """OWNER jiné organizace nesmí na přihlášky ani kartu cizí praxe."""
        application = self.make_sp(StudentPracticeWorkflowState.APPLIED)
        foreign_owner = self._make_org_user("wp02-foreign-owner@test.local", OrganizationRole.OWNER)

        for response in self._assert_by_practice_and_card(foreign_owner, self.practice, application, status.HTTP_403_FORBIDDEN):
            self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_foreign_mentor_denied_applications_and_card(self):
        """INSERTER (mentor) jiné firmy nesmí na přihlášky ani kartu cizí praxe."""
        application = self.make_sp(StudentPracticeWorkflowState.APPLIED)
        foreign_mentor = self._make_org_user("wp02-foreign-mentor@test.local", OrganizationRole.INSERTER)

        for response in self._assert_by_practice_and_card(foreign_mentor, self.practice, application, status.HTTP_403_FORBIDDEN):
            self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_superuser_reads_any_practice_applications_and_card(self):
        """P3-3: superuser je vyhodnocen dřív než větev organizace (i bez vlastní nabídky)."""
        application = self.make_sp(StudentPracticeWorkflowState.APPLIED)
        foreign_employer = EmployerProfile.objects.create(
            company_name="Admin Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        admin_org_user = OrganizationUser.objects.create_superuser(
            email="wp02-org-admin@test.local",
            password="wp02-only-password",
            employer_profile=foreign_employer,
        )

        applications, card = self._assert_by_practice_and_card(admin_org_user, self.practice, application, status.HTTP_200_OK)
        self.assertEqual(self._ids(applications), {application.pk})
        self.assertIn("student_practice_status", card.data)

    def test_organization_reads_own_practice_applications_including_ended(self):
        ended = self.make_sp(StudentPracticeWorkflowState.ENDED, approval_status=ApprovalStatus.APPROVED)

        self.client.force_authenticate(user=self.org_user)
        response = self.client.get(f"/api/student-practices/by-practice/{self.practice.practice_id}")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        rows = response.data["results"] if isinstance(response.data, dict) else response.data
        self.assertEqual([row["student_practice_id"] for row in rows], [ended.pk])
        self.assertEqual(rows[0]["student_practice_id"], ended.pk)

    def test_organization_cannot_read_foreign_practice(self):
        foreign_org = OrganizationUser.objects.create(
            email="wp02-foreign-org@test.local",
            first_name="Fremd",
            last_name="Org",
            organization_role=OrganizationRole.OWNER,
            is_active=True,
        )
        foreign_employer = EmployerProfile.objects.create(
            employer_id=foreign_org.pk,
            company_name="Foreign Corp",
            approval_status=ApprovalStatus.APPROVED,
        )
        foreign_org.employer_profile = foreign_employer
        foreign_org.save()
        foreign_practice = self._practice(employer=foreign_employer, title="Cizí praxe")

        self.client.force_authenticate(user=self.org_user)
        response = self.client.get(f"/api/student-practices/by-practice/{foreign_practice.practice_id}")

        self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_professor_and_garant_access_unchanged(self):
        self.make_sp(StudentPracticeWorkflowState.APPLIED)

        self.client.force_authenticate(user=self.garant)
        response = self.client.get(f"/api/student-practices/by-practice/{self.practice.practice_id}")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(len(self._ids(response)), 1)

    def test_anonymous_is_denied(self):
        response = APIClient().get(f"/api/student-practices/by-practice/{self.practice.practice_id}")
        self.assertIn(response.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))
