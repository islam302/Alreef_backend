import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def process_due_subscriptions_task():
    from django.conf import settings

    from apps.subscriptions.services import process_due_subscriptions

    if not getattr(settings, "SUBSCRIPTIONS_ENABLED", False):
        return 0

    results = process_due_subscriptions()
    if results:
        logger.info("Processed %s due subscription(s)", len(results))
    return len(results)
