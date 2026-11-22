from django.db import migrations


def copy_employer_city_to_practice(apps, schema_editor):
    """Doplní prázdné ``Practice.city`` z města firmy (``EmployerProfile.city``)."""
    Practice = apps.get_model("practices", "Practice")
    practices = Practice.objects.filter(city="").exclude(employer__isnull=True).exclude(employer__city="").select_related("employer")
    for practice in practices.iterator():
        practice.city = practice.employer.city
        practice.save(update_fields=["city"])


class Migration(migrations.Migration):
    dependencies = [("practices", "0015_practice_semester_and_skill_categories")]

    operations = [
        migrations.RunPython(copy_employer_city_to_practice, migrations.RunPython.noop),
    ]
