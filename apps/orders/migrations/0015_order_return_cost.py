from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0014_order_first_source_heard_from"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="return_cost",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
    ]
