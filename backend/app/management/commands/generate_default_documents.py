"""A-L4-04 — vygeneruje výchozí šablony dokumentů praxe (DOCX).

Šablony čte `DocumentHelper.create_default_document` z
`settings.MEDIA_ROOT/default_documents/` (`student_practices/models.py`), takže
command zapisuje na stejné místo. Obsah tvoří existující generátory
(`templates/documents/*_generator.py`) s neutrálními placeholdery — žádná
osobní data, pole k vyplnění.

Idempotentní: existující neprázdné šablony přeskakuje, `--force` je přepíše.
Prázdné (0 B) soubory regeneruje vždy. DB nepotřebuje.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from templates.documents.content_generator import ContentGenerator
from templates.documents.contract_generator import ContractGenerator
from templates.documents.feedback_generator import FeedbackGenerator

# Neutrální placeholdery — šablona bez osobních dat, pole k vyplnění.
STUDENT_NAME = "[Jméno a příjmení studenta]"
EMPLOYER_NAME = "[Název organizace]"
PRACTICE_TITLE = "[Název praxe]"
DATE_PLACEHOLDER_START = "[datum zahájení]"
DATE_PLACEHOLDER_END = "[datum ukončení]"


def _contract_template() -> bytes:
    buffer = ContractGenerator.generate(
        student_name=STUDENT_NAME,
        student_birth_date="[datum narození]",
        student_birth_place="[místo narození]",
        student_address="[adresa bydliště]",
        student_email="[e-mail]",
        student_phone="[telefon]",
        student_os_cislo="[osobní číslo]",
        student_field="[obor / studijní program]",
        student_year=1,
        employer_name=EMPLOYER_NAME,
        employer_address="[sídlo organizace]",
        employer_ico="[IČO]",
        employer_contact="[kontaktní osoba]",
        employer_email="[e-mail]",
        practice_title=PRACTICE_TITLE,
        practice_description="[náplň práce – doplní poskytovatel praxe]",
        practice_start_date=DATE_PLACEHOLDER_START,
        practice_end_date=DATE_PLACEHOLDER_END,
        practice_hours="[počet]",
        subject_name="[Předmět]",
        subject_code="[kód předmětu]",
    )
    return buffer.getvalue()


def _content_template() -> bytes:
    buffer = ContentGenerator.generate(
        title=PRACTICE_TITLE,
        description="[popis činností]",
        responsibilities="[konkrétní odpovědnosti]",
        hours="[počet]",
    )
    return buffer.getvalue()


def _feedback_template() -> bytes:
    buffer = FeedbackGenerator.generate(
        student_name=STUDENT_NAME,
        practice_title=PRACTICE_TITLE,
    )
    return buffer.getvalue()


TEMPLATES = {
    "default_contract.docx": _contract_template,
    "default_content.docx": _content_template,
    "default_feedback.docx": _feedback_template,
}


class Command(BaseCommand):
    help = "Vygeneruje výchozí šablony dokumentů praxe do MEDIA_ROOT/default_documents/."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Přepíše i existující neprázdné šablony.",
        )

    def handle(self, *args, **options):
        # Stejné místo, odkud šablony čte DocumentHelper.create_default_document.
        target_dir = Path(settings.MEDIA_ROOT) / "default_documents"
        target_dir.mkdir(parents=True, exist_ok=True)

        created = skipped = 0
        for file_name, build in TEMPLATES.items():
            path = target_dir / file_name
            if path.exists() and path.stat().st_size > 0 and not options["force"]:
                skipped += 1
                self.stdout.write(f"Přeskočeno (existuje): {path}")
                continue

            path.write_bytes(build())
            created += 1
            self.stdout.write(self.style.SUCCESS(f"Vygenerováno: {path}"))

        self.stdout.write(self.style.SUCCESS(f"Hotovo: {created} vygenerováno, {skipped} přeskočeno ({target_dir})."))
