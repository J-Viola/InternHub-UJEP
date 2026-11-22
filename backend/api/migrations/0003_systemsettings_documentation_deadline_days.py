import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0002_system_settings"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="documentation_deadline_days",
            field=models.PositiveSmallIntegerField(
                default=15,
                help_text=(
                    "Počet dnů po ukončení praxe, do kdy se odevzdává závěrečná dokumentace; "
                    "později nahraný dokument se označí jako odevzdaný po termínu (1–365 dní)."
                ),
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(365),
                ],
                verbose_name="Lhůta odevzdání dokumentace (dny)",
            ),
        ),
    ]
