"""Dráha A — chybějící funkce pro UAT (TC-08-01, TC-13-07, TC-15-07, TC-08-02).

Pokryté rozhodnutí:
- 2A: datum fyzického přijetí smlouvy (jen škola) + potvrzení v AWAITING_DOCUMENTS
  zároveň schválí nahranou smlouvu.
- 4: review smlouvy bez osy organizace / s plnou kapacitou vrátí blocked_reason.
- 6: PRELIMINARY_APPROVED → AWAITING_CONTRACT smí jen organizace/admin.
- 4B: schválení opravy v DOCUMENTS_RESUBMITTED vrací praxi tam, odkud přišla.
- Štítek „Smlouva po termínu“: contract_overdue v kartě praxe.
"""

from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from notifications.models import Notification
from rest_framework.test import APIClient
from test_support.contracts import approve_contract_document

from department.models import Department
from practices.models import Practice, PracticeWorkflowState, ProgressStatus
from student_practices.models import (
    DocumentStatus,
    DocumentType,
    StudentPractice,
    StudentPracticeWorkflowState,
    UploadedDocument,
)
from subject.models import Subject
from users.action_log import ActionLogService
from users.constants import ActionLogType
from users.models import (
    ActionLog,
    ApprovalStatus,
    EmployerProfile,
    OrganizationRole,
    OrganizationUser,
    ProfessorUser,
    StudentUser,
    UserSubject,
    UserSubjectType,
)


class UATMissingFeaturesMixin:
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(department_name="A KI", department_code="AKI")
        self.subject = Subject.objects.create(subject_name="A praxe", subject_code="A/BOP", department=self.department)

        self.org_user = OrganizationUser.objects.create(
            email="org@uat-a.test",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        self.employer = EmployerProfile.objects.create(
            employer_id=self.org_user.pk,
            company_name="A Org s.r.o.",
            approval_status=ApprovalStatus.APPROVED,
        )
        self.org_user.employer_profile = self.employer
        self.org_user.save()

        self.student = StudentUser.objects.create(
            email="student@uat-a.test",
            first_name="A",
            last_name="Student",
            is_active=True,
        )
        self.garant = ProfessorUser.objects.create_user(
            email="garant@uat-a.test",
            password="uat-a-password",
            first_name="A",
            last_name="Garant",
            is_active=True,
            department=self.department,
            is_garant_praxe=True,
        )
        self.subject.subject_manager_id = self.garant.pk
        self.subject.save(update_fields=["subject_manager"])

    def make_practice(self, *, title="A praxe", available_positions=5, external=False):
        return Practice.objects.create(
            title=title,
            description="Syntetická praxe pro dráhu A",
            employer=None if external else self.employer,
            subject=self.subject,
            contact_user=self.org_user,
            is_external=external,
            start_date=date.today() + timedelta(days=10),
            end_date=date.today() + timedelta(days=40),
            is_active=True,
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=PracticeWorkflowState.OPEN_FOR_APPLICATIONS,
            available_positions=available_positions,
        )

    def make_sp(
        self,
        *,
        practice=None,
        state=StudentPracticeWorkflowState.APPLIED,
        approval_status=ApprovalStatus.PENDING,
        user=None,
    ):
        # Reálný tok: školní osa drží už od APPLIED→PRELIMINARY_APPROVED,
        # employer osa od PRELIMINARY_APPROVED→AWAITING_CONTRACT. Fixtura to
        # respektuje, aby confirm testy neměřily nereálný stav.
        axes = {}
        if state in (StudentPracticeWorkflowState.AWAITING_CONTRACT, StudentPracticeWorkflowState.AWAITING_DOCUMENTS):
            axes = {"school_approved": True, "employer_approved": True}
        return StudentPractice.objects.create(
            user=user or self.student,
            practice=practice or self.make_practice(),
            workflow_state=state,
            approval_status=approval_status,
            progress_status=ProgressStatus.NOT_STARTED,
            application_date=date.today() - timedelta(days=30),
            start_date=date.today(),
            end_date=date.today() + timedelta(days=30),
            **axes,
        )

    def attach_document(self, sp, doc_type=DocumentType.CONTRACT, *, status=DocumentStatus.PENDING, with_file=True):
        document = SimpleUploadedFile("smlouva.pdf", b"%PDF-1.4 uat-a", content_type="application/pdf") if with_file else None
        doc = UploadedDocument.objects.create(document_type=doc_type, status=status, document=document)
        setattr(sp, f"{doc_type.name.lower()}_document", doc)
        sp.save(update_fields=[f"{doc_type.name.lower()}_document"])
        return doc

    def confirm(self, actor, sp, payload=None):
        self.client.force_authenticate(user=actor)
        return self.client.post(
            f"/api/student-practices/{sp.student_practice_id}/confirm-contract/",
            payload or {},
            format="json",
        )

    def review(self, actor, document, status):
        self.client.force_authenticate(user=actor)
        return self.client.patch(
            f"/api/student-practices/review-document/{document.pk}",
            {"status": status},
            format="json",
        )

    def transition(self, actor, sp, target_state, reason=""):
        self.client.force_authenticate(user=actor)
        return self.client.post(
            f"/api/student-practices/{sp.student_practice_id}/transition/",
            {"target_state": target_state.value, "reason": reason},
            format="json",
        )


class ConfirmContractDateTests(UATMissingFeaturesMixin, TestCase):
    """TC-08-01 / bod 2b: datum fyzického přijetí smlouvy z payloadu."""

    def test_school_actor_saves_received_date_and_contracts(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)
        StudentPractice.objects.filter(pk=sp.pk).update(employer_approved=True)
        approve_contract_document(sp)
        received = date.today() - timedelta(days=2)

        response = self.confirm(self.garant, sp, {"contract_received_date": received.isoformat()})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["blocked_reason"])
        self.assertEqual(response.data["workflow_state"], "CONTRACTED")
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTRACTED)
        self.assertEqual(timezone.localtime(sp.contract_received_date).date(), received)

    def test_future_received_date_rejected(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)

        response = self.confirm(
            self.garant,
            sp,
            {"contract_received_date": (date.today() + timedelta(days=1)).isoformat()},
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("budoucnosti", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self.assertIsNone(sp.contract_received_date)

    def test_received_date_before_application_rejected(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)

        response = self.confirm(
            self.garant,
            sp,
            {"contract_received_date": (date.today() - timedelta(days=31)).isoformat()},
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("před podáním přihlášky", response.data["detail"])
        sp.refresh_from_db()
        self.assertIsNone(sp.contract_received_date)

    def test_explicit_date_overwrites_automatic_date_when_not_contracted(self):
        # Obě osy drží (reálný tok), ale smlouva není nahraná a schválená —
        # praxe zůstává ve AWAITING_DOCUMENTS a datum se má přepsat.
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.attach_document(sp, with_file=False)

        first = self.confirm(self.garant, sp)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(first.data["blocked_reason"], "CONTRACT_NOT_APPROVED")
        sp.refresh_from_db()
        self.assertIsNotNone(sp.contract_received_date)

        received = date.today() - timedelta(days=5)
        second = self.confirm(self.garant, sp, {"contract_received_date": received.isoformat()})

        self.assertEqual(second.status_code, 200, second.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.assertEqual(timezone.localtime(sp.contract_received_date).date(), received)

    def test_student_cannot_send_received_date(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)

        response = self.confirm(self.student, sp, {"contract_received_date": date.today().isoformat()})

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("může zadat jen garant", response.data["detail"])


class ConfirmContractInAwaitingDocumentsTests(UATMissingFeaturesMixin, TestCase):
    """TC-08-01 / rozhodnutí 2A: potvrzení ve AWAITING_DOCUMENTS schválí smlouvu."""

    def test_confirm_approves_uploaded_contract_and_contracts(self):
        # Reálný tok: obě osy už drží z předchozích kroků, smlouva je nahraná
        # a PENDING → garantovo potvrzení ji schválí a praxe přejde do CONTRACTED.
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.assertTrue(sp.school_approved)
        self.assertTrue(sp.employer_approved)
        contract = self.attach_document(sp, with_file=True)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.confirm(self.garant, sp, {"contract_received_date": date.today().isoformat()})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["blocked_reason"])
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(contract.status, DocumentStatus.APPROVED)
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTRACTED)
        self.assertEqual(sp.approval_status, ApprovalStatus.APPROVED)
        self.assertEqual(timezone.localtime(sp.contract_received_date).date(), date.today())
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLogType.DOCUMENT_REVIEW,
                object_type="UploadedDocument",
                object_id=contract.pk,
            ).exists()
        )
        self.assertEqual(
            Notification.objects.filter(recipient=self.student, verb="APPLICATION_CONTRACTED").count(),
            1,
        )

    def test_confirm_without_uploaded_file_does_not_approve_contract(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        contract = self.attach_document(sp, with_file=False)

        response = self.confirm(self.garant, sp)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "CONTRACT_NOT_APPROVED")
        self.assertIn("smlouva ještě není", response.data["detail"])
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.assertEqual(contract.status, DocumentStatus.PENDING)

    def test_awaiting_contract_without_contract_returns_blocked_reason(self):
        # Obě osy drží (reálný tok), ale smlouva ještě není nahraná → A-11.
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)

        response = self.confirm(self.garant, sp)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "CONTRACT_NOT_APPROVED")
        self.assertIn("smlouva ještě není", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self.assertIsNotNone(sp.contract_received_date)


class DocumentReviewBlockedReasonTests(UATMissingFeaturesMixin, TestCase):
    """TC-13-07 / bod 4: review smlouvy bez osy organizace vrátí důvod."""

    def test_review_without_employer_axis_returns_blocked_reason(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        StudentPractice.objects.filter(pk=sp.pk).update(employer_approved=False)
        contract = self.attach_document(sp, status=DocumentStatus.PENDING)

        response = self.review(self.garant, contract, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "AXES_INCOMPLETE")
        self.assertIn("čeká na schválení organizací", response.data["detail"])
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.assertTrue(sp.school_approved)
        self.assertEqual(contract.status, DocumentStatus.APPROVED)


class PreliminaryApprovalRoleTests(UATMissingFeaturesMixin, TestCase):
    """Rozhodnutí 6: PRELIMINARY_APPROVED → AWAITING_CONTRACT smí jen organizace."""

    def test_garant_cannot_approve_application_to_awaiting_contract(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.PRELIMINARY_APPROVED)

        response = self.transition(self.garant, sp, StudentPracticeWorkflowState.AWAITING_CONTRACT)

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("schvaluje organizace", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.PRELIMINARY_APPROVED)
        self.assertFalse(sp.school_approved)

    def test_organization_can_approve_application_to_awaiting_contract(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.PRELIMINARY_APPROVED)

        response = self.transition(self.org_user, sp, StudentPracticeWorkflowState.AWAITING_CONTRACT)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_CONTRACT)
        self.assertTrue(sp.employer_approved)


class RepairLoopApprovalTests(UATMissingFeaturesMixin, TestCase):
    """Legacy (R-04): dokončení záznamů, které ještě vznikly ve stavu
    DOCUMENTS_RESUBMITTED — schválení opravy je automaticky posune dál."""

    def test_feedback_approval_after_end_returns_to_ended(self):
        sp = self.make_sp(
            state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
            approval_status=ApprovalStatus.APPROVED,
        )
        feedback = self.attach_document(sp, DocumentType.FEEDBACK, status=DocumentStatus.PENDING)

        response = self.review(self.garant, feedback, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.student,
                verb="DOCUMENTS_RESUBMITTED_APPROVED",
            ).exists()
        )

    def test_contract_approval_before_contracting_advances_to_contracted(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)
        StudentPractice.objects.filter(pk=sp.pk).update(school_approved=True, employer_approved=True)
        contract = self.attach_document(sp, DocumentType.CONTRACT, status=DocumentStatus.PENDING)

        response = self.review(self.garant, contract, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data.get("blocked_reason"))
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTRACTED)
        self.assertEqual(sp.approval_status, ApprovalStatus.APPROVED)
        self.assertIsNotNone(sp.contract_received_date)

    def test_repair_review_by_subject_teacher_without_vy_vk_advances(self):
        """Review smí i vyučující předmětu bez VY/VK; automatický posun 4B
        nesmí roli znovu vynucovat."""
        teacher = ProfessorUser.objects.create_user(
            email="teacher@uat-a.test",
            password="uat-a-password",
            first_name="A",
            last_name="Teacher",
            is_active=True,
            department=self.department,
        )
        UserSubject.objects.create(user=teacher, subject=self.subject, role=UserSubjectType.Professor)
        sp = self.make_sp(
            state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
            approval_status=ApprovalStatus.APPROVED,
        )
        feedback = self.attach_document(sp, DocumentType.FEEDBACK, status=DocumentStatus.PENDING)

        response = self.review(teacher, feedback, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

    def test_contract_repair_after_end_with_approved_feedback_returns_to_ended(self):
        sp = self.make_sp(
            state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
            approval_status=ApprovalStatus.APPROVED,
        )
        self.attach_document(sp, DocumentType.FEEDBACK, status=DocumentStatus.APPROVED)
        contract = self.attach_document(sp, DocumentType.CONTRACT, status=DocumentStatus.PENDING)

        response = self.review(self.garant, contract, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

    def test_feedback_approval_before_contracting_stays_in_review(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)
        feedback = self.attach_document(sp, DocumentType.FEEDBACK, status=DocumentStatus.PENDING)

        response = self.review(self.garant, feedback, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)

    def test_contract_repair_before_contracting_without_org_axis_returns_blocked(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)
        contract = self.attach_document(sp, DocumentType.CONTRACT, status=DocumentStatus.PENDING)

        response = self.review(self.garant, contract, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "AXES_INCOMPLETE")
        self.assertIn("čeká na schválení organizací", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)

    def test_contract_repair_before_contracting_with_full_capacity_returns_blocked(self):
        practice = self.make_practice(available_positions=1)
        other_student = StudentUser.objects.create(email="other@uat-a.test", first_name="A", last_name="Other", is_active=True)
        self.make_sp(user=other_student, practice=practice, state=StudentPracticeWorkflowState.CONTRACTED)
        sp = self.make_sp(practice=practice, state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)
        StudentPractice.objects.filter(pk=sp.pk).update(school_approved=True, employer_approved=True)
        contract = self.attach_document(sp, DocumentType.CONTRACT, status=DocumentStatus.PENDING)

        response = self.review(self.garant, contract, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "CAPACITY_FULL")
        self.assertIn("kapacita partnera je ale plně obsazena", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)

    def test_repair_blocked_by_other_rejected_document(self):
        # Jeden opravný dokument už nahrán (PENDING), druhý je stále REJECTED.
        sp = self.make_sp(
            state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
            approval_status=ApprovalStatus.APPROVED,
        )
        self.attach_document(sp, DocumentType.CONTRACT, status=DocumentStatus.REJECTED)
        content = self.attach_document(sp, DocumentType.CONTENT, status=DocumentStatus.PENDING)

        response = self.review(self.garant, content, DocumentStatus.APPROVED.value)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["blocked_reason"], "OTHER_DOCUMENTS_REJECTED")
        self.assertIn("jiný dokument je stále zamítnutý", response.data["detail"])
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)


class ContractOverdueCardTests(UATMissingFeaturesMixin, TestCase):
    """TC-08-02 / bod 4: karta praxe posílá contract_overdue."""

    def test_card_exposes_contract_overdue(self):
        sp = self.make_sp(state=StudentPracticeWorkflowState.AWAITING_CONTRACT)
        ActionLogService.log(
            user=None,
            action_type=ActionLogType.STATE_TRANSITION,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Změna stavu přihlášky ID {sp.student_practice_id}: PRELIMINARY_APPROVED -> AWAITING_CONTRACT",
        )
        old = timezone.now() - timedelta(days=8)
        ActionLog.objects.filter(
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            action_type=ActionLogType.STATE_TRANSITION,
        ).update(action_date=old)
        StudentPractice.objects.filter(pk=sp.pk).update(updated_at=old)

        self.client.force_authenticate(user=self.student)
        response = self.client.get(f"/api/student-practices/{sp.student_practice_id}")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["student_practice_status"]["contract_overdue"])
