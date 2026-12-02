import csv
import io
from datetime import date

import openpyxl
from openpyxl.styles import Font, PatternFill

from student_practices.models import StudentPractice


def _academic_year_label(start_date) -> str:
    """Označení akademického roku (1. 9. – 31. 8.) pro dané datum, např. „2025/2026“."""
    if start_date is None:
        return ""
    start_year = start_date.year if start_date.month >= 9 else start_date.year - 1
    return f"{start_year}/{start_year + 1}"


# Definice sloupců exportu na jednom místě: (klíč pro `columns`, česká hlavička).
# Klíče jsou stabilní ASCII snake_case — přebírá je FE (WP-8).
EXPORT_COLUMNS = [
    ("student_practice_id", "ID přihlášky"),
    ("student", "Student"),
    ("student_email", "Email studenta"),
    ("practice_title", "Praxe"),
    ("organization", "Organizace"),
    ("subject", "Obor / Předmět"),
    ("workflow_state", "Stav"),
    ("application_date", "Datum přihlášky"),
    ("start_date", "Termín od"),
    ("end_date", "Termín do"),
    ("hours_completed", "Dokončené hodiny"),
    ("garant", "Garant"),
    ("academic_year", "Akademický rok"),
]

EXPORT_COLUMN_KEYS = tuple(key for key, _ in EXPORT_COLUMNS)


def _escape_formula_cell(value):
    """Prefix spreadsheet formula-leading text with an apostrophe."""
    if isinstance(value, str) and (value.startswith(("=", "+", "-", "@", "\t", "\r")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        return f"'{value}"
    return value


def _garant_names_for_practice(practice, memo=None):
    """
    Vrátí jména garantů dané praxe spojená čárkou.

    Prázdný řetězec, pokud žádného garanta nelze určit.
    ``memo`` (dict) cacheuje výsledek dle (subject_manager_id, department_id) —
    rezoluce na nich závisí, takže export řádků s N praxemi provede jen
    omezený počet dotazů (review B1: N+1 fix).
    """
    if practice is None:
        return ""
    try:
        from notifications.services import NotificationService

        key = None
        subject = practice.subject if practice.subject_id else None
        if subject is not None:
            key = (subject.subject_manager_id, subject.department_id)
            if memo is not None and key in memo:
                return memo[key]

        recipients = NotificationService.resolve_garant_recipients(practice)
        result = ", ".join(r.full_name for r in recipients if getattr(r, "full_name", ""))
        if memo is not None and key is not None:
            memo[key] = result
        return result
    except Exception:
        return ""


class ExportService:
    @staticmethod
    def get_scope_filters(user):
        """
        Vrátí trojici (dept_ids, employer, owner_user) pro role-based
        scoping exportu.

        Fail-closed kontrakt (BE-003 / MAJOR-2):
        - superuser → (None, None, None) — jediný neomezený rozsah
        - user=None / neznámá role → ([], None, None) — prázdný rozsah
        - StudentUser → ([], None, user) — PŘESNÁ množina vlastních
          přihlášek; nikdy katedrní data vrstevníků (žádný department-wide)
        - jinak je dept_ids VŽDY seznam (může být prázdný); prázdný seznam
          bez employer a bez owner_user znamená prázdný rozsah — volající
          musí vrátit 403, NIKDY neomezený queryset

        - garant / profesor katedry → jen praxe svého departmentu
          (practice.subject.department); primárně user.department,
          doplňkově departmenty z user_subjects
        - organizace → jen praxe vlastní employer_profile
        """
        if user is None:
            return [], None, None
        if user.is_superuser:
            return None, None, None

        from users.models import ProfessorUser, StudentUser

        dept_ids: list[int] = []
        employer = None
        owner_user = None

        if isinstance(user, ProfessorUser):
            if user.department_id:
                dept_ids.append(user.department_id)
            # Fallback: departmenty, na kterých uživatel učí
            if hasattr(user, "user_subjects"):
                dept_ids.extend(user.user_subjects.values_list("subject__department_id", flat=True).distinct())
            dept_ids = list(dict.fromkeys(d for d in dept_ids if d))
        elif isinstance(user, StudentUser):
            # Přesná autorizovaná množina = jen vlastní přihlášky studenta.
            # Katedra z jeho předmětů by zahrnula cizí vrstevníky (MAJOR-2).
            owner_user = user

        if hasattr(user, "employer_profile") and user.employer_profile:
            employer = user.employer_profile

        return dept_ids, employer, owner_user

    @staticmethod
    def apply_scope(qs, dept_ids: list[int] | None = None, employer=None, owner_user=None):
        """
        Aplikuje role scope na queryset exportu. Fail-closed (BE-003):

        - (None, None, None) = superuser → queryset bez omezení
        - prázdný rozsah (žádný department ani employer ani vlastník)
          → ``qs.none()``
        - owner_user (student) → přesně jeho vlastní přihlášky
        - jinak filtr departmentu a/nebo employer
        """
        if dept_ids is None and employer is None and owner_user is None:
            return qs
        if not dept_ids and employer is None and owner_user is None:
            return qs.none()
        if owner_user is not None:
            qs = qs.filter(user_id=owner_user.pk)
        if dept_ids:
            qs = qs.filter(practice__subject__department_id__in=dept_ids)
        if employer is not None:
            qs = qs.filter(practice__employer=employer)
        return qs

    @staticmethod
    def apply_filters(qs, filters: dict):
        """Společné filtry exportu — synchronní export, get_count i async task."""
        if filters.get("year"):
            qs = qs.filter(year=filters["year"])
        academic_year = filters.get("academic_year")
        if academic_year:
            # academic_year = počáteční rok, např. 2025 → 1. 9. 2025 – 31. 8. 2026.
            academic_year = int(academic_year)
            qs = qs.filter(practice__start_date__range=(date(academic_year, 9, 1), date(academic_year + 1, 8, 31)))
        if filters.get("workflow_state") is not None:
            qs = qs.filter(workflow_state=filters["workflow_state"])
        if filters.get("subject_id"):
            qs = qs.filter(practice__subject_id=filters["subject_id"])
        if filters.get("employer_id"):
            qs = qs.filter(practice__employer_id=filters["employer_id"])
        if filters.get("institution"):
            qs = qs.filter(practice__employer__company_name__icontains=filters["institution"])
        return qs

    @staticmethod
    def get_count(filters: dict, dept_ids: list[int] | None = None, employer=None, owner_user=None) -> int:
        """Vrátí počet záznamů pro dané filtry s role scopingem (prázdný rozsah = 0)."""
        qs = StudentPractice.objects.filter(is_cancelled=False)
        qs = ExportService.apply_scope(qs, dept_ids, employer, owner_user)
        qs = ExportService.apply_filters(qs, filters)
        return qs.count()

    @staticmethod
    def resolve_columns(columns=None) -> list[str]:
        """
        Normalizuje výběr sloupců (``?columns=a,b``) do pořadí definice.

        ``None``/prázdný výběr = všechny sloupce. Neznámý klíč → ``ValueError``
        s českou hláškou (view z ní dělá 400).
        """
        if columns is None:
            return list(EXPORT_COLUMN_KEYS)
        if isinstance(columns, str):
            requested = [part.strip() for part in columns.split(",") if part.strip()]
        else:
            requested = [str(part).strip() for part in columns if str(part).strip()]
        if not requested:
            return list(EXPORT_COLUMN_KEYS)
        for key in requested:
            if key not in EXPORT_COLUMN_KEYS:
                raise ValueError(f"Neznámý sloupec exportu: {key}.")
        selected = set(requested)
        return [key for key in EXPORT_COLUMN_KEYS if key in selected]

    @staticmethod
    def column_headers(column_keys) -> list[str]:
        """České hlavičky pro zvolené klíče sloupců (v daném pořadí)."""
        labels = dict(EXPORT_COLUMNS)
        return [labels[key] for key in column_keys]

    @staticmethod
    def _export_rows(queryset, column_keys=None):
        """Sdílená iterace řádků exportu (XLSX i CSV) pro zvolené sloupce."""
        if column_keys is None:
            column_keys = EXPORT_COLUMN_KEYS
        memo = {}
        for sp in queryset.select_related(
            "user",
            "practice",
            "practice__employer",
            "practice__subject",
            "practice__subject__subject_manager",
            "registration",
        ):
            subject_name = ""
            if sp.practice and sp.practice.subject_id:
                try:
                    subject_name = sp.practice.subject.subject_name
                except Exception:
                    pass

            values = {
                "student_practice_id": sp.student_practice_id,
                "student": sp.user.full_name if sp.user else "",
                "student_email": sp.user.email if sp.user else "",
                "practice_title": sp.practice.title if sp.practice else "",
                "organization": sp.practice.employer.company_name if sp.practice and sp.practice.employer else "",
                "subject": subject_name,
                "workflow_state": sp.workflow_status_label,
                "application_date": str(sp.application_date) if sp.application_date else "",
                "start_date": str(sp.practice.start_date) if sp.practice and sp.practice.start_date else "",
                "end_date": str(sp.practice.end_date) if sp.practice and sp.practice.end_date else "",
                "hours_completed": sp.hours_completed or 0,
                "garant": _garant_names_for_practice(sp.practice, memo) if "garant" in column_keys else "",
                "academic_year": _academic_year_label(sp.practice.start_date if sp.practice else None),
            }
            yield [_escape_formula_cell(values[key]) for key in column_keys]

    @staticmethod
    def generate_xlsx(queryset, columns=None) -> bytes:
        column_keys = ExportService.resolve_columns(columns)
        headers = ExportService.column_headers(column_keys)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Odborné praxe"

        # Style header
        ws.append(headers)
        header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

        for row in ExportService._export_rows(queryset, column_keys):
            ws.append(row)

        # Auto-adjust column width
        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

        out = io.BytesIO()
        wb.save(out)
        bytes_data = out.getvalue()
        out.close()
        return bytes_data

    @staticmethod
    def generate_csv(queryset, columns=None) -> str:
        column_keys = ExportService.resolve_columns(columns)
        output = io.StringIO()
        writer = csv.writer(output)

        writer.writerow(ExportService.column_headers(column_keys))

        for row in ExportService._export_rows(queryset, column_keys):
            writer.writerow(row)

        return output.getvalue()
