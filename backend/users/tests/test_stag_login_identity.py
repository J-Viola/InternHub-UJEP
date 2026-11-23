"""A-L1-07 — STAG login nesmí převzít identitu existujícího účtu.

Nález podle STAG identifikátoru (os. číslo) nesmí změnit login e-mail a jméno
smí jen doplnit, je-li prázdné. Výjimkou je anonymizovaný účet (GDPR), kterému
se identita ze STAGu obnovuje.
"""

from unittest import mock

import pytest
from django.test import override_settings

from users.constants import ActionLogType
from users.models import ActionLog, ProfessorUser, StudentUser
from users.services import get_or_create_stag_user


def _stag_data(os_cislo="S9101", email=None):
    return {
        "email": email or f"student_{os_cislo.lower()}@ujep.cz",
        "first_name": "Mock",
        "last_name": f"Student {os_cislo}",
        # get_or_create_stag_user dostává už první prvek ze stagUserInfo.
        "stagUserInfo": {
            "role": "ST",
            "roleNazev": "Student",
            "osCislo": os_cislo,
            "katedra": "KI",
            "ucitIdno": None,
        },
    }


@pytest.fixture
def stag_client():
    """STAG klient bez odchozích volání (doplňková data se nenačtou)."""
    with mock.patch("users.services.get_stag_client") as get_client:
        get_client.return_value.get_student_info.return_value = {}
        get_client.return_value.get_student_subjects.return_value = []
        get_client.return_value.get_teacher_subjects.return_value = []
        yield get_client


@pytest.mark.django_db
@override_settings(STAG_MOCK=True, DEMO_LOGIN=False)
def test_existing_account_keeps_login_email_and_name(stag_client):
    user = StudentUser.objects.create(
        email="petr.original@ujep.cz",
        first_name="Petr",
        last_name="Originál",
        os_cislo="S9101",
        is_active=True,
    )

    result = get_or_create_stag_user(_stag_data(os_cislo="S9101"), "mock-student:S9101")

    result.refresh_from_db()
    assert result.pk == user.pk
    assert result.email == "petr.original@ujep.cz"
    assert (result.first_name, result.last_name) == ("Petr", "Originál")

    # Neshoda e-mailu je zalogovaná, ale popis neobsahuje e-mailové adresy.
    mismatch = ActionLog.objects.filter(
        action_type=ActionLogType.UPDATE,
        object_type="StudentUser",
        object_id=user.pk,
    )
    assert mismatch.exists()
    assert all("@" not in log.action_description for log in mismatch)


@pytest.mark.django_db
@override_settings(STAG_MOCK=True, DEMO_LOGIN=False)
def test_missing_name_is_filled_from_stag(stag_client):
    user = StudentUser.objects.create(
        email="bez.jmena@ujep.cz",
        first_name="",
        last_name="",
        os_cislo="S9102",
        is_active=True,
    )

    get_or_create_stag_user(_stag_data(os_cislo="S9102"), "mock-student:S9102")

    user.refresh_from_db()
    assert user.email == "bez.jmena@ujep.cz"
    assert (user.first_name, user.last_name) == ("Mock", "Student S9102")


@pytest.mark.django_db
@override_settings(STAG_MOCK=True, DEMO_LOGIN=False)
def test_anonymized_account_is_restored_from_stag(stag_client):
    user = StudentUser.objects.create(
        email="anonymized_7@anonymized.local",
        first_name="Anonymized",
        last_name="User_7",
        os_cislo="S9103",
        is_active=False,
    )

    get_or_create_stag_user(_stag_data(os_cislo="S9103"), "mock-student:S9103")

    user.refresh_from_db()
    assert user.email == "student_s9103@ujep.cz"
    assert (user.first_name, user.last_name) == ("Mock", "Student S9103")
    assert user.is_active

    # Obnova je auditovaná, popis bez PII.
    log = ActionLog.objects.get(
        action_type=ActionLogType.UPDATE,
        object_type="StudentUser",
        object_id=user.pk,
    )
    assert log.action_description == "Obnova anonymizovaného účtu při STAG přihlášení."
    assert "@" not in log.action_description


@pytest.mark.django_db
@override_settings(STAG_MOCK=True, DEMO_LOGIN=False)
def test_anonymized_professor_is_restored_from_stag(stag_client):
    user = ProfessorUser.objects.create(
        email="anonymized_9@anonymized.local",
        first_name="Anonymized",
        last_name="User_9",
        ucit_idno="U9103",
        is_active=False,
    )
    stag_data = {
        "email": "teacher_u9103@ujep.cz",
        "first_name": "Mock",
        "last_name": "Teacher U9103",
        "stagUserInfo": {
            "role": "VY",
            "roleNazev": "Vyučující",
            "osCislo": None,
            "katedra": "KI",
            "ucitIdno": "U9103",
        },
    }

    get_or_create_stag_user(stag_data, "mock-teacher:U9103")

    user.refresh_from_db()
    assert user.email == "teacher_u9103@ujep.cz"
    assert (user.first_name, user.last_name) == ("Mock", "Teacher U9103")
    assert user.is_active

    log = ActionLog.objects.get(
        action_type=ActionLogType.UPDATE,
        object_type="ProfessorUser",
        object_id=user.pk,
    )
    assert log.action_description == "Obnova anonymizovaného účtu při STAG přihlášení."


@pytest.mark.django_db
@override_settings(STAG_MOCK=True, DEMO_LOGIN=False)
def test_existing_professor_keeps_login_email(stag_client):
    user = ProfessorUser.objects.create(
        email="karel.original@ujep.cz",
        first_name="Karel",
        last_name="Originál",
        ucit_idno="U9101",
        is_active=True,
    )
    stag_data = {
        "email": "teacher_u9101@ujep.cz",
        "first_name": "Mock",
        "last_name": "Teacher U9101",
        "stagUserInfo": {
            "role": "VY",
            "roleNazev": "Vyučující",
            "osCislo": None,
            "katedra": "KI",
            "ucitIdno": "U9101",
        },
    }

    result = get_or_create_stag_user(stag_data, "mock-teacher:U9101")

    result.refresh_from_db()
    assert result.pk == user.pk
    assert result.email == "karel.original@ujep.cz"
    assert (result.first_name, result.last_name) == ("Karel", "Originál")
