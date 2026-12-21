from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("promotions", "0002_promotion_key"),
    ]

    operations = [
        migrations.AddField(
            model_name="promotion",
            name="per_variant",
            field=models.BooleanField(
                default=False,
                help_text="Buy X get Y: count the pairs within each product size, never across sizes or products",
            ),
        ),
        migrations.AddField(
            model_name="promotion",
            name="combinable_with_coupons",
            field=models.BooleanField(
                default=True,
                help_text="Off: skipped whenever a coupon is applied — the coupon is used instead",
            ),
        ),
    ]
