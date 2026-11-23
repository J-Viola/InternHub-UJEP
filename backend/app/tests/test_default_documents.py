"""A-L4-04 — výchozí dokumenty praxe nesmí být 0 B.

(a) verzované šablony v repu (`backend/storage/default_documents/`) musí být
    platné a neprázdné DOCX soubory s očekávaným obsahem — test čte skutečnou
    cestu v repu, ne testovací MEDIA_ROOT (ten si `app/tests/conftest.py`
    přesouvá do tmp).
(b) management command `generate_default_documents` je umí vygenerovat do
    `settings.MEDIA_ROOT/default_documents/` (idempotentně, s `--force` přepíše).
"""

import zipfile
from io import BytesIO, StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from docx import Document

# backend/app/tests/test_default_documents.py -> parents[2] == backend
BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DEFAULT_DOCUMENTS = BACKEND_DIR / "storage" / "default_documents"
TEMPLATE_NAMES = (
    "default_contract.docx",
    "default_content.docx",
    "default_feedback.docx",
)

# Očekávané texty z generátorů — prázdná kostra DOCX je nesmí projít.
EXPECTED_TEXTS = {
    "default_contract.docx": (
        "SMLOUVA O ZAJIŠTĚNÍ ODBORNÉ PRAXE",
        "[Jméno a příjmení studenta]",
        "[počet]",
    ),
    "default_content.docx": (
        "Pracovní náplň odborné praxe",
        "[Název praxe]",
        "[popis činností]",
    ),
    "default_feedback.docx": (
        "Hodnocení odborné praxe",
        "[Jméno a příjmení studenta]",
    ),
}


def _document_text(path: Path) -> str:
    document = Document(BytesIO(path.read_bytes()))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def _assert_valid_docx(path: Path) -> None:
    assert path.is_file(), f"Šablona {path} chybí."
    assert path.stat().st_size > 0, f"Šablona {path} je prázdná (0 B)."
    assert zipfile.is_zipfile(path), f"Šablona {path} není platný DOCX (ZIP)."
    with zipfile.ZipFile(path) as archive:
        assert "word/document.xml" in archive.namelist()
    # python-docx musí soubor umět otevřít (nejde o pouhý ZIP).
    Document(BytesIO(path.read_bytes()))


def _assert_template_content(path: Path, expected_texts: tuple[str, ...]) -> None:
    text = _document_text(path)
    for expected in expected_texts:
        assert expected in text, f"Šablona {path} neobsahuje očekávaný text {expected!r}."


@pytest.mark.parametrize("file_name", TEMPLATE_NAMES)
def test_repo_default_templates_are_valid_docx(file_name):
    """(a) Verzované šablony v repu mají obsah a jsou platné DOCX."""
    path = REPO_DEFAULT_DOCUMENTS / file_name
    _assert_valid_docx(path)
    _assert_template_content(path, EXPECTED_TEXTS[file_name])


def test_command_generates_templates_into_media_root(tmp_path, settings):
    """(b) Command vytvoří tři platné DOCX do prázdného dočasného MEDIA_ROOT."""
    # Adresář, na který autouse fixture v app/tests/conftest.py nesahá.
    settings.MEDIA_ROOT = tmp_path / "generated_media"
    target_dir = Path(settings.MEDIA_ROOT) / "default_documents"
    assert not target_dir.exists(), "Cílový adresář má být před během prázdný."

    output = StringIO()
    call_command("generate_default_documents", stdout=output)

    for file_name in TEMPLATE_NAMES:
        _assert_valid_docx(target_dir / file_name)
        _assert_template_content(target_dir / file_name, EXPECTED_TEXTS[file_name])
        assert file_name in output.getvalue(), "Command má vypsat vygenerované soubory."


def test_command_is_idempotent_and_force_overwrites(tmp_path, settings):
    """Opakovaný běh bez `--force` soubory nemění, `--force` je přepíše."""
    settings.MEDIA_ROOT = tmp_path / "generated_media"
    target_dir = Path(settings.MEDIA_ROOT) / "default_documents"
    assert not target_dir.exists(), "Cílový adresář má být před běhy prázdný."

    call_command("generate_default_documents")
    before = {name: (target_dir / name).read_bytes() for name in TEMPLATE_NAMES}

    call_command("generate_default_documents")
    after_second_run = {name: (target_dir / name).read_bytes() for name in TEMPLATE_NAMES}
    assert after_second_run == before, "Běh bez --force nesmí existující šablony přepisovat."

    # Poškozený (prázdný) soubor se bez --force regeneruje.
    (target_dir / TEMPLATE_NAMES[0]).write_bytes(b"")
    call_command("generate_default_documents")
    _assert_valid_docx(target_dir / TEMPLATE_NAMES[0])

    # `--force` přepíše i platné soubory.
    (target_dir / TEMPLATE_NAMES[1]).write_bytes(b"sentinel")
    call_command("generate_default_documents", "--force")
    _assert_valid_docx(target_dir / TEMPLATE_NAMES[1])
    _assert_template_content(target_dir / TEMPLATE_NAMES[1], EXPECTED_TEXTS[TEMPLATE_NAMES[1]])
