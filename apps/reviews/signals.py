"""
An image leaves storage with its row. Django never deletes files itself, and
/media/ is served straight by nginx, so a deleted chat screenshot or a
rejected review's photo stayed public at its old URL.
"""

from django.db.models.signals import post_delete, pre_save
from django.dispatch import receiver

from apps.reviews.models import ChatScreenshot, ReviewImage


def _delete_file(field_file):
    if field_file and field_file.name:
        field_file.storage.delete(field_file.name)


@receiver(post_delete, sender=ChatScreenshot)
@receiver(post_delete, sender=ReviewImage)
def delete_image_file(sender, instance, **kwargs):
    _delete_file(instance.image)


@receiver(pre_save, sender=ChatScreenshot)
@receiver(pre_save, sender=ReviewImage)
def delete_replaced_image_file(sender, instance, **kwargs):
    if not instance.pk:
        return
    old = sender.objects.filter(pk=instance.pk).values_list("image", flat=True).first()
    if old and old != instance.image.name:
        instance.image.storage.delete(old)
