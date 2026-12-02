"""WP-14 / R-04 — opravná smyčka dokumentů podle BDD.

UC13 AC-LC-08 (smluvní dokumenty) a UC15 AC-LM-07 (závěrečné dokumenty):
po nahrání opravy ve stavu DOCUMENTS_REJECTED se praxe vrací tam, odkud
přišla — závěrečné dokumenty do ENDED, smluvní do AWAITING_DOCUMENTS.
Upload nikdy neschvaluje: dokument zůstává PENDING a rozhoduje garant.

Mezistav DOCUMENTS_RESUBMITTED už nevzniká; existující záznamy v něm ale
musí jít dokončit (stav i jeho odchozí hrany zůstávají).
"""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from notifications.models import Notification

from student_practices.models import (
    DocumentStatus,
    DocumentType,
    Evaluation,
    StudentPractice,
    StudentPracticeWorkflowState,
)
from student_practices.tests.test_bl03_workflow import BL03FixtureMixin
from users.constants import ActionLogType
from users.models import ActionLog, ApprovalStatus


class RepairLoopBddTests(BL03FixtureMixin, TestCase):
    def _sp_with_rejected_document(self, *, doc_type, contracted=False):
        sp = self.make_sp(self.owner_student, state=StudentPracticeWorkflowState.DOCUMENTS_REJECTED)
        if contracted:
            # Oprava po ukončení: praxe už byla zasmluvněná.
            StudentPractice.objects.filter(pk=sp.pk).update(approval_status=ApprovalStatus.APPROVED)
            sp.refresh_from_db()
        doc = self.make_doc(sp, doc_type=doc_type, status=DocumentStatus.REJECTED)
        return sp, doc

    def _upload(self, doc, actor=None):
        self.client.force_authenticate(user=actor or self.owner_student)
        return self.client.post(
            f"/api/student-practices/upload-document/{doc.pk}",
            {"document": SimpleUploadedFile("oprava.pdf", b"%PDF-1.4 wp14 repair", content_type="application/pdf")},
        )

    def _review(self, actor, doc, status, note=None):
        self.client.force_authenticate(user=actor)
        payload = {"status": status.value}
        if note is not None:
            payload["review_note"] = note
        return self.client.patch(
            f"/api/student-practices/review-document/{doc.pk}",
            payload,
            format="json",
        )

    # ------------------------------------------------------------------
    # 1) závěrečné dokumenty → ENDED
    # ------------------------------------------------------------------

    def test_final_document_repair_returns_to_ended_and_stays_pending(self):
        """UC15 AC-LM-07: oprava závěrečného dokumentu vrátí praxi do Ukončeno;
        dokument zůstává PENDING (upload ≠ approval) a garant dostane notifikaci."""
        sp, feedback = self._sp_with_rejected_document(doc_type=DocumentType.FEEDBACK, contracted=True)
        with self.captureOnCommitCallbacks(execute=True):
            response = self._upload(feedback)

        self.assertEqual(response.status_code, 201, response.data)
        sp.refresh_from_db()
        feedback.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)
        self.assertEqual(feedback.status, DocumentStatus.PENDING)
        self.assertEqual(feedback.review_note, "")
        self.assertTrue(
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                action_type=ActionLogType.STATE_TRANSITION,
                action_description__contains="DOCUMENTS_REJECTED -> ENDED",
            ).exists()
        )
        # Notifikace garantovi po nahrání opravy zůstává (WP-2, in-app).
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.garant,
                verb="DOCUMENT_UPLOADED",
            ).exists()
        )

    def test_final_document_repair_never_enters_documents_resubmitted(self):
        """R-04: mezistav DOCUMENTS_RESUBMITTED už při nahrání opravy nevzniká."""
        sp, feedback = self._sp_with_rejected_document(doc_type=DocumentType.FEEDBACK, contracted=True)
        self.assertEqual(self._upload(feedback).status_code, 201)

        sp.refresh_from_db()
        self.assertNotEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED)
        self.assertFalse(
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                action_description__contains="DOCUMENTS_RESUBMITTED",
            ).exists()
        )

    def test_final_repair_full_loop_to_completed(self):
        """Celá smyčka: oprava FEEDBACK → ENDED + PENDING; COMPLETED bez
        schváleného FEEDBACK selže; po review APPROVED + evaluaci projde."""
        sp, feedback = self._sp_with_rejected_document(doc_type=DocumentType.FEEDBACK, contracted=True)
        self.assertEqual(self._upload(feedback).status_code, 201)
        sp.refresh_from_db()
        feedback.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)
        self.assertEqual(feedback.status, DocumentStatus.PENDING)

        # Hodnocení existuje, ale FEEDBACK ještě není schválený → dokončení neprojde.
        Evaluation.objects.create(student_practice=sp, evaluated_by=self.garant)
        blocked = self.transition(self.garant, sp, StudentPracticeWorkflowState.COMPLETED)
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("FEEDBACK", str(blocked.data))
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

        # Garant schválí opravu → teprve pak jde praxi dokončit.
        self.assertEqual(self._review(self.garant, feedback, DocumentStatus.APPROVED).status_code, 200)
        feedback.refresh_from_db()
        self.assertEqual(feedback.status, DocumentStatus.APPROVED)
        done = self.transition(self.garant, sp, StudentPracticeWorkflowState.COMPLETED, reason="Zápočet udělen")
        self.assertEqual(done.status_code, 200, done.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.COMPLETED)

    # ------------------------------------------------------------------
    # 2) smluvní dokumenty → AWAITING_DOCUMENTS
    # ------------------------------------------------------------------

    def test_contract_document_repair_returns_to_awaiting_documents(self):
        """UC13 AC-LC-08: oprava smluvního dokumentu vrátí praxi do
        „Čeká na schválení dokumentů“; dokument zůstává PENDING."""
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT)
        response = self._upload(contract)

        self.assertEqual(response.status_code, 201, response.data)
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
        self.assertEqual(contract.status, DocumentStatus.PENDING)
        self.assertTrue(
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
                action_description__contains="DOCUMENTS_REJECTED -> AWAITING_DOCUMENTS",
            ).exists()
        )

    def test_contract_document_repair_after_contracting_returns_to_ended(self):
        """Smlouva opravovaná až po ukončení vrací praxi do ENDED (odkud přišla)."""
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT, contracted=True)
        self.assertEqual(self._upload(contract).status_code, 201)

        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

    # ------------------------------------------------------------------
    # 3) garant rozhoduje odtud jako při prvním nahrání
    # ------------------------------------------------------------------

    def test_garant_approves_contract_repair_to_contracted(self):
        """Po opravě smlouvy garant schválí dokument → CONTRACTED (stávající pravidla)."""
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT)
        StudentPractice.objects.filter(pk=sp.pk).update(school_approved=True, employer_approved=True)
        self.assertEqual(self._upload(contract).status_code, 201)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)

        response = self._review(self.garant, contract, DocumentStatus.APPROVED)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(contract.status, DocumentStatus.APPROVED)
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.CONTRACTED)

    def test_garant_rejects_contract_repair_back_to_documents_rejected(self):
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT)
        self.assertEqual(self._upload(contract).status_code, 201)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)

        response = self._review(self.garant, contract, DocumentStatus.REJECTED, "Chybí razítko")

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_REJECTED)
        self.assertEqual(sp.rejection_reason, "Chybí razítko")
        self.assertEqual(contract.status, DocumentStatus.REJECTED)

    def test_garant_rejects_final_repair_back_to_documents_rejected(self):
        sp, feedback = self._sp_with_rejected_document(doc_type=DocumentType.FEEDBACK, contracted=True)
        self.assertEqual(self._upload(feedback).status_code, 201)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

        response = self._review(self.garant, feedback, DocumentStatus.REJECTED, "Chybí podpis garanta")

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_REJECTED)

    def test_repair_loop_is_unlimited(self):
        """Opakovaná oprava: upload → ENDED/AWAITING_DOCUMENTS, review zamítne → DR."""
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT)
        for round_no in range(2):
            self.assertEqual(self._upload(contract).status_code, 201)
            sp.refresh_from_db()
            self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.AWAITING_DOCUMENTS)
            self.assertEqual(
                self._review(self.garant, contract, DocumentStatus.REJECTED, f"kolo {round_no}").status_code,
                200,
            )
            sp.refresh_from_db()
            self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_REJECTED)

    # ------------------------------------------------------------------
    # 4) existující záznam v DOCUMENTS_RESUBMITTED jde dokončit
    # ------------------------------------------------------------------

    def test_legacy_documents_resubmitted_record_can_be_completed(self):
        """Stav 13 už nevzniká, ale starý záznam se schválením opravy dokončí."""
        sp = self.make_sp(
            self.owner_student,
            state=StudentPracticeWorkflowState.DOCUMENTS_RESUBMITTED,
        )
        StudentPractice.objects.filter(pk=sp.pk).update(approval_status=ApprovalStatus.APPROVED)
        sp.refresh_from_db()
        feedback = self.make_doc(sp, doc_type=DocumentType.FEEDBACK, status=DocumentStatus.PENDING)

        response = self._review(self.garant, feedback, DocumentStatus.APPROVED)

        self.assertEqual(response.status_code, 200, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.ENDED)

    # ------------------------------------------------------------------
    # 5) přechod dělá jen vlastník-student
    # ------------------------------------------------------------------

    def test_non_owner_upload_keeps_documents_rejected(self):
        """Organizace smí doklad nahrát, ale stav neposune (T2c ownership)."""
        sp, contract = self._sp_with_rejected_document(doc_type=DocumentType.CONTRACT)

        response = self._upload(contract, actor=self.org_user)

        self.assertEqual(response.status_code, 201, response.data)
        sp.refresh_from_db()
        self.assertEqual(sp.workflow_state, StudentPracticeWorkflowState.DOCUMENTS_REJECTED)


class PendingRepairListsTests(BL03FixtureMixin, TestCase):
    """R-04/WP-14: čekající oprava (doklad PENDING) zůstává v „Nevyřízených“."""

    ADMIN_URL = "/api/student-practices/admin-view/pending-practices/"
    PROFESSOR_URL = "/api/student-practices/professor-applications/"

    def _sp_with_doc(self, state, doc_type, doc_status, *, is_cancelled=False):
        practice = self.make_practice(title=f"WP14 list {state.name} {doc_type.name} {doc_status.name}")
        sp = self.make_sp(self.owner_student, practice=practice, state=state, is_cancelled=is_cancelled)
        self.make_doc(sp, doc_type=doc_type, status=doc_status)
        return sp

    @staticmethod
    def _ids(response):
        data = response.data
        items = data.get("results", []) if isinstance(data, dict) else data
        return {item["student_practice_id"] for item in items}

    def _assert_pending_repair_visible(self, url, actor):
        awaiting_pending = self._sp_with_doc(
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS, DocumentType.CONTRACT, DocumentStatus.PENDING
        )
        ended_pending = self._sp_with_doc(StudentPracticeWorkflowState.ENDED, DocumentType.FEEDBACK, DocumentStatus.PENDING)
        awaiting_clean = self._sp_with_doc(
            StudentPracticeWorkflowState.AWAITING_DOCUMENTS, DocumentType.CONTRACT, DocumentStatus.APPROVED
        )
        ended_clean = self._sp_with_doc(StudentPracticeWorkflowState.ENDED, DocumentType.FEEDBACK, DocumentStatus.APPROVED)
        cancelled_pending = self._sp_with_doc(
            StudentPracticeWorkflowState.ENDED,
            DocumentType.FEEDBACK,
            DocumentStatus.PENDING,
            is_cancelled=True,
        )

        self.client.force_authenticate(user=actor)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200, response.data)
        ids = self._ids(response)
        self.assertIn(awaiting_pending.pk, ids)
        self.assertIn(ended_pending.pk, ids)
        self.assertNotIn(awaiting_clean.pk, ids)
        self.assertNotIn(ended_clean.pk, ids)
        self.assertNotIn(cancelled_pending.pk, ids)

    def test_admin_pending_list_includes_pending_document_repairs(self):
        self._assert_pending_repair_visible(self.ADMIN_URL, self.admin)

    def test_professor_pending_list_includes_pending_document_repairs(self):
        self._assert_pending_repair_visible(self.PROFESSOR_URL, self.garant)

    def test_actionable_states_stay_in_pending_lists(self):
        practice = self.make_practice(title="WP14 list APPLIED")
        applied = self.make_sp(self.owner_student, practice=practice, state=StudentPracticeWorkflowState.APPLIED)

        self.client.force_authenticate(user=self.admin)
        self.assertIn(applied.pk, self._ids(self.client.get(self.ADMIN_URL)))
        self.client.force_authenticate(user=self.garant)
        self.assertIn(applied.pk, self._ids(self.client.get(self.PROFESSOR_URL)))
