from django.db import migrations

from apps.content.policy_pages import disclose_cod_fee


def forwards(apps, schema_editor):
    # Cash on delivery has a collection fee; say so beside the deposit.
    disclose_cod_fee(apps.get_model("content", "Page"), apps.get_model("content", "PageSection"))


class Migration(migrations.Migration):
    dependencies = [("content", "0011_privacy_policy_analytics")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
