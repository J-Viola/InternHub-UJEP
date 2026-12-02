"""R-10/WP-15: hodnocení individuální praxe externím mentorem bez přihlášení.

Externí mentor se v systému neregistruje. Po ukončení individuální praxe
dostane e-mailem podepsaný odkaz (platnost 30 dní), otevře veřejný formulář
a odešle hodnocení; evaluace pak existuje bez uživatele (``evaluated_by`` je
NULL) a její autor je uložen v ``external_evaluator_name``.
"""

import logging

from django.conf import settings
from django.core import signing
from django.db import transaction
from notifications.services import EmailService

from student_practices.models import (
    Evaluation,
    StudentPractice,
    StudentPracticeWorkflowState,
)

logger = logging.getLogger(__name__)

SALT = "external-evaluation"
TOKEN_MAX_AGE = 30 * 24 * 3600
INVALID_LINK_DETAIL = "Odkaz je neplatný nebo vypršel."
ALREADY_EVALUATED_DETAIL = "Hodnocení už bylo odesláno."


class ExternalEvaluationError(Exception):
    """Chyba veřejného odkazu; ``status_code`` určuje HTTP odpověď."""

    def __init__(self, detail, status_code=400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def make_external_evaluation_token(student_practice):
    """Podepsaný token vázaný na konkrétní přihlášku praxe."""
    return signing.dumps({"sp": student_practice.student_practice_id}, salt=SALT)


def make_external_evaluation_url(student_practice):
    token = make_external_evaluation_token(student_practice)
    return f"{settings.FRONTEND_URL}/evaluace-externi/{token}"


def external_evaluator_contact(student_practice):
    """Vrátí (e-mail, jméno) externího mentora s fallbacky dle R-10."""
    practice = student_practice.practice
    if practice is None:
        return "", ""
    external_info = practice.external_employer
    email = (getattr(external_info, "contact_email", "") or "") or practice.contact_email or ""
    # `Practice.contact_name` model nemá — reálný fallback jména mentora je
    # `mentor_name` (getattr drží kompatibilitu, kdyby pole někdy vzniklo).
    name = (getattr(external_info, "contact_name", "") or "") or getattr(practice, "contact_name", "") or practice.mentor_name or ""
    return email, name


def resolve_external_evaluation(token):
    """Ověří token a vrátí přihlášku, pro kterou lze hodnocení odeslat.

    Neplatný/expirovaný token i praxe mimo rozsah (neexistuje, není externí,
    není ENDED) vrací stejnou chybu bez jakýchkoli dat o praxi.
    """
    try:
        payload = signing.loads(token, max_age=TOKEN_MAX_AGE, salt=SALT)
    except (signing.BadSignature, signing.SignatureExpired):
        raise ExternalEvaluationError(INVALID_LINK_DETAIL)

    sp_id = payload.get("sp") if isinstance(payload, dict) else None
    if sp_id is None:
        raise ExternalEvaluationError(INVALID_LINK_DETAIL)

    student_practice = StudentPractice.objects.select_related("practice__external_employer", "user").filter(pk=sp_id).first()
    if student_practice is None:
        raise ExternalEvaluationError(INVALID_LINK_DETAIL)

    # Použitý odkaz hlásí „už odesláno“ i po přechodu praxe do COMPLETED —
    # existence evaluace se proto kontroluje dřív než stav ENDED.
    if Evaluation.objects.filter(student_practice=student_practice).exists():
        raise ExternalEvaluationError(ALREADY_EVALUATED_DETAIL)

    practice = student_practice.practice
    if practice is None or not practice.is_external or student_practice.workflow_state != StudentPracticeWorkflowState.ENDED:
        raise ExternalEvaluationError(INVALID_LINK_DETAIL)

    return student_practice


def schedule_external_evaluation_email(student_practice):
    """Naplánuje e-mail mentorovi po commitu přechodu do ENDED.

    Jen pro individuální praxi a jen pokud hodnocení ještě neexistuje
    (idempotence — opakovaný přechod e-mail nezdvojí).
    """
    practice = student_practice.practice
    if practice is None or not practice.is_external:
        return
    if Evaluation.objects.filter(student_practice=student_practice).exists():
        return
    transaction.on_commit(lambda: EmailService.notify_external_evaluator(student_practice.student_practice_id))
