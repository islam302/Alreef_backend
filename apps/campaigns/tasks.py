"""Sending a campaign in the background, one message at a time, at a pace Meta accepts."""

import logging
import time

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from . import meta
from .models import Campaign, CampaignRecipient, CampaignStatus, RecipientStatus
from .services import body_for, image_url

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
PAUSE_SECONDS = 0.25  # well under the Cloud API's per-second limit


@shared_task(bind=True, max_retries=10, default_retry_delay=60)
def send_campaign_task(self, campaign_id: int):
    campaign = Campaign.objects.select_related("template").filter(pk=campaign_id).first()
    if campaign is None or campaign.status != CampaignStatus.SENDING:
        return
    template = campaign.template
    picture = image_url(campaign) if template.header_format == "IMAGE" else ""
    retry_later = False

    for recipient_id in list(campaign.recipients.filter(status=RecipientStatus.QUEUED).values_list("id", flat=True)):
        # Re-read the campaign each time: staff may have stopped it mid-send.
        if Campaign.objects.filter(pk=campaign.pk, status=CampaignStatus.SENDING).count() == 0:
            return
        with transaction.atomic():
            recipient = CampaignRecipient.objects.select_for_update(skip_locked=True).filter(
                pk=recipient_id, status=RecipientStatus.QUEUED,
            ).first()
            if recipient is None:
                continue
            # Someone who asked to stop after the list was made is not messaged.
            if recipient.contact_id and recipient.contact.opted_out_at:
                recipient.status = RecipientStatus.SKIPPED
                recipient.error = "طلب ما يوصلوش رسايل"
                recipient.save(update_fields=["status", "error", "updated_at"])
                continue
            payload = meta.build_message(
                to=recipient.phone, template_name=template.name, language=template.language,
                body=body_for(campaign, recipient.name), image_url=picture,
            )
            result = meta.send(payload)
            recipient.attempts += 1
            if result["success"]:
                recipient.status = RecipientStatus.SENT
                recipient.provider_message_id = result["provider_message_id"][:128]
                recipient.sent_at = timezone.now()
                recipient.error = ""
            elif result["retryable"] and recipient.attempts < MAX_ATTEMPTS:
                recipient.error = result["error"][:500]
                retry_later = True
            else:
                recipient.status = RecipientStatus.FAILED
                recipient.error = result["error"][:500]
            recipient.save()
        time.sleep(PAUSE_SECONDS)

    if retry_later:
        if self.request.retries < self.max_retries:
            raise self.retry()
        # Out of tries: what is still waiting failed, so the campaign can close.
        campaign.recipients.filter(status=RecipientStatus.QUEUED).update(
            status=RecipientStatus.FAILED, updated_at=timezone.now(),
        )
    Campaign.objects.filter(pk=campaign.pk, status=CampaignStatus.SENDING).update(
        status=CampaignStatus.DONE, finished_at=timezone.now(), updated_at=timezone.now(),
    )
