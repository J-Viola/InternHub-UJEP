"""WP-3 — async export 202, prázdný export 200, výběr sloupců a riziko smlouvy."""

import csv
import io
from datetime import date, timedelta
from unittest import mock

import openpyxl
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone

from api.dashboard_service import DashboardService
from api.models import SystemSettings
from student_practices.models import StudentPractice, StudentPracticeWorkflowState
from users.constants import ActionLogType
from users.models import ActionLog

from .test_export_rf21b import ExportRF21BTests

ASYNC_MESSAGE = "Export se zpracovává. Budete notifikováni po dokončení."


class ExportAsyncAcceptanceTests(ExportRF21BTests):
    def test_export_over_500_returns_202_with_bdd_message(self):
        """A-L5-04: velký export → 202 a zpráva přesně podle BDD UC10."""
        self.client.force_authenticate(self.org_a)
        from api.tasks import export_data_async as task

        with (
            mock.patch("api.export_service.ExportService.get_count", return_value=501),
            mock.patch.object(task, "delay") as delay,
        ):
            response = self.client.get("/api/export-data/?format=csv")

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data["status"], "processing")
        self.assertEqual(response.data["total_count"], 501)
        self.assertEqual(response.data["message"], ASYNC_MESSAGE)
        delay.assert_called_once()

    def test_export_over_500_passes_normalized_columns_to_task(self):
        """R-06: async větev předá view → Celery task zvolené sloupce."""
        self.client.force_authenticate(self.org_a)
        from api.tasks import export_data_async as task

        with (
            mock.patch("api.export_service.ExportService.get_count", return_value=501),
            mock.patch.object(task, "delay") as delay,
        ):
            response = self.client.get("/api/export-data/?format=csv&columns=garant,student")

        self.assertEqual(response.status_code, 202)
        delay.assert_called_once()
        # delay(export_id, filters, fmt, user_id, columns) — pořadí dle definice.
        self.assertEqual(delay.call_args.args[4], ["student", "garant"])


class ExportEmptyResultTests(ExportRF21BTests):
    def test_filter_without_rows_returns_empty_file_not_403(self):
        """A-11: uživatel s rozsahem, jehož filtr nic nevrátí → 200 + soubor jen s hlavičkou."""
        self.client.force_authenticate(self.org_a)

        csv_response = self.client.get("/api/export-data/?format=csv&institution=Nic")
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("attachment", csv_response["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8"))))
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), 13)

        xlsx_response = self.client.get("/api/export-data/?format=xlsx&institution=Nic")
        self.assertEqual(xlsx_response.status_code, 200)
        workbook = openpyxl.load_workbook(io.BytesIO(xlsx_response.content))
        sheet = workbook.active
        self.assertEqual(sheet.max_row, 1)
        self.assertEqual(sheet.max_column, 13)
        workbook.close()

    def test_user_without_scope_still_returns_403(self):
        """A-11: uživatel bez exportního rozsahu (nemá oprávnění/katedru) → 403 jako dosud."""
        plain_user = get_user_model().objects.create_user(email="wp3-bez-rozsahu@example.test", password="test-only")
        self.client.force_authenticate(plain_user)

        response = self.client.get("/api/export-data/?format=csv")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["detail"], "Pro váš účet neexistuje žádný exportní rozsah.")


class ExportColumnsTests(ExportRF21BTests):
    def test_default_exports_all_columns_in_definition_order(self):
        self.client.force_authenticate(self.org_a)
        response = self.client.get("/api/export-data/?format=csv")

        self.assertEqual(response.status_code, 200)
        header = next(csv.reader(io.StringIO(response.content.decode("utf-8"))))
        self.assertEqual(
            header,
            [
                "ID přihlášky",
                "Student",
                "Email studenta",
                "Praxe",
                "Organizace",
                "Obor / Předmět",
                "Stav",
                "Datum přihlášky",
                "Termín od",
                "Termín do",
                "Dokončené hodiny",
                "Garant",
                "Akademický rok",
            ],
        )

    def test_csv_subset_uses_definition_order_not_parameter_order(self):
        self.client.force_authenticate(self.org_a)
        response = self.client.get("/api/export-data/?format=csv&columns=garant,student,organization,start_date,end_date,workflow_state")

        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8"))))
        self.assertEqual(rows[0], ["Student", "Organizace", "Stav", "Termín od", "Termín do", "Garant"])
        self.assertEqual(len(rows[1]), 6)

    def test_xlsx_subset_contains_only_selected_columns(self):
        self.client.force_authenticate(self.org_a)
        response = self.client.get("/api/export-data/?format=xlsx&columns=student,garant")

        self.assertEqual(response.status_code, 200)
        workbook = openpyxl.load_workbook(io.BytesIO(response.content))
        sheet = workbook.active
        self.assertEqual([cell.value for cell in sheet[1]], ["Student", "Garant"])
        self.assertEqual(sheet.max_column, 2)
        workbook.close()

    def test_unknown_column_returns_400(self):
        self.client.force_authenticate(self.org_a)
        response = self.client.get("/api/export-data/?format=csv&columns=student,neznamy")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Neznámý sloupec exportu: neznamy.")

    def test_async_task_receives_columns(self):
        from api.tasks import export_data_async

        export_id = "wp3-columns-async"
        cache.delete(f"export_{export_id}")
        export_data_async(export_id, {}, "csv", self.org_a.pk, ["organization", "student"])

        self.assertEqual(cache.get(f"export_{export_id}_status"), "completed")
        rows = list(csv.reader(io.StringIO(cache.get(f"export_{export_id}"))))
        self.assertEqual(rows[0], ["Student", "Organizace"])
        self.assertEqual(len(rows[1]), 2)


class DashboardContractOverdueRiskTests(ExportRF21BTests):
    def _admin(self):
        return get_user_model().objects.create_superuser(email="wp3-admin@example.test", password="test-only")

    def _awaiting_contract(self, sp, days_ago=None):
        StudentPractice.objects.filter(pk=sp.pk).update(
            workflow_state=StudentPracticeWorkflowState.AWAITING_CONTRACT,
            # Staré application_date dřívější chyba brala jako prodlení samo o sobě.
            application_date=date.today() - timedelta(days=30),
            # Explicitní updated_at: fallback nesmí rozhodovat o riziku.
            # U „starého“ případu je updated_at čerstvý a prodlení dokládá jen ActionLog.
            updated_at=timezone.now(),
        )
        if days_ago is not None:
            ActionLog.objects.create(
                object_type="StudentPractice",
                object_id=sp.pk,
                action_type=ActionLogType.STATE_TRANSITION,
                action_description="PRELIMINARY_APPROVED -> AWAITING_CONTRACT",
                action_date=timezone.now() - timedelta(days=days_ago),
            )

    def test_fresh_awaiting_contract_is_not_risk(self):
        """A-L5-01: čerstvá AWAITING_CONTRACT není riziko."""
        self._awaiting_contract(self.sp_a)

        stats = DashboardService.get_stats_for_user(self._admin())

        ids = {item["student_practice_id"] for item in stats["at_risk_items"]}
        self.assertNotIn(self.sp_a.pk, ids)

    def test_overdue_awaiting_contract_is_risk_with_reason(self):
        """A-L5-01: AWAITING_CONTRACT déle než practice_contract_overdue_days je riziko."""
        overdue_days = SystemSettings.get_solo().practice_contract_overdue_days
        self._awaiting_contract(self.sp_a, days_ago=overdue_days + 3)

        stats = DashboardService.get_stats_for_user(self._admin())

        item = next(item for item in stats["at_risk_items"] if item["student_practice_id"] == self.sp_a.pk)
        self.assertEqual(item["risk_type"], "MISSING_DOCUMENTS")
        self.assertEqual(item["risk_reason"], f"Smlouva po termínu déle než {overdue_days} dní.")
