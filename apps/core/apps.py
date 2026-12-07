from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = "Core"

    def ready(self):
        # Makes every ModelSerializer render djmoney MoneyField model fields
        # as a plain decimal amount instead of crashing on `str(Money(...))`.
        from djmoney.contrib.django_rest_framework import register_money_field

        register_money_field()

        from django.db.models.signals import post_save

        post_save.connect(_webp_after_save, dispatch_uid="core.webp_after_save")


_HAS_IMAGES: dict = {}


def _webp_after_save(sender, instance, raw=False, **kwargs):
    """Write WebP copies of a saved instance's images once its transaction
    commits (apps.core.webp). Models without an image field return at once."""
    if raw:
        return
    has = _HAS_IMAGES.get(sender)
    if has is None:
        from django.db.models import ImageField

        has = _HAS_IMAGES[sender] = any(isinstance(f, ImageField) for f in sender._meta.get_fields())
    if not has:
        return
    from django.db import transaction

    from apps.core.webp import write_for_instance

    transaction.on_commit(lambda: write_for_instance(instance))
