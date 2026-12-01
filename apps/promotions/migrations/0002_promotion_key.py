from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("promotions", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="promotion",
            name="key",
            field=models.CharField(blank=True, editable=False, max_length=40, null=True, unique=True),
        ),
    ]
