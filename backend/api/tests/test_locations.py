"""Katalog — volby lokality vrací jen města nabídek viditelných v katalogu."""

from datetime import date
from importlib import import_module

from django.apps import apps as django_apps
from django.test import TestCase
from rest_framework.test import APIClient

from practices.models import Practice, PracticeWorkflowState, ProgressStatus
from users.models import ApprovalStatus, EmployerProfile, OrganizationRole, OrganizationUser


class UniqueLocationsTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        org_user = OrganizationUser.objects.create(
            email="lokality-org@example.test",
            is_active=True,
            organization_role=OrganizationRole.OWNER,
        )
        self.employer = EmployerProfile.objects.create(
            employer_id=org_user.pk,
            company_name="Lokality s.r.o.",
            city="Praha",
            address="Dlouhá 5, Praha",
            approval_status=ApprovalStatus.APPROVED,
        )

        self._practice("Viditelná Ústí", "Ústí nad Labem")
        self._practice("Viditelná Liberec", "Liberec")
        self._practice("Neaktivní Brno", "Brno", is_active=False)
        self._practice("Stornovaná Ostrava", "Ostrava", is_cancelled=True)
        self._practice("Neotevřená Plzeň", "Plzeň", workflow_state=PracticeWorkflowState.PENDING_CONTENT_APPROVAL)
        self._practice("Bez města", "")

    def _practice(self, title, city, is_active=True, is_cancelled=False, workflow_state=None):
        return Practice.objects.create(
            title=title,
            employer=self.employer,
            city=city,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
            approval_status=ApprovalStatus.APPROVED,
            progress_status=ProgressStatus.NOT_STARTED,
            workflow_state=(PracticeWorkflowState.OPEN_FOR_APPLICATIONS if workflow_state is None else workflow_state),
            is_active=is_active,
            is_cancelled=is_cancelled,
        )

    def test_returns_only_catalog_cities_sorted_and_without_addresses(self):
        response = self.client.get("/api/code-lists/locations/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), ["Liberec", "Ústí nad Labem"])
        self.assertNotIn("Dlouhá 5, Praha", response.json())

    def test_data_migration_copies_employer_city(self):
        practice = Practice.objects.get(title="Bez města")
        self.assertEqual(practice.city, "")
        self.assertEqual(self.employer.city, "Praha")

        migration = import_module("practices.migrations.0016_copy_employer_city_to_practice")
        migration.copy_employer_city_to_practice(django_apps, None)

        practice.refresh_from_db()
        self.assertEqual(practice.city, "Praha")
        response = self.client.get("/api/code-lists/locations/")
        self.assertEqual(response.json(), ["Liberec", "Praha", "Ústí nad Labem"])
