"""
WhatsApp marketing campaigns, sent through Meta's official WhatsApp Cloud API.

WhatsApp only lets a business start a conversation with a template Meta has
approved, and only with people who agreed to hear from it. So:

- `WhatsAppContact` is one phone number the shop knows and whether its owner
  agreed to offers (and how, and when) or asked to stop.
- `WhatsAppTemplate` mirrors a template in WhatsApp Manager: its wording,
  whether it carries a picture, and whether Meta approved it.
- `Campaign` is one send: a template, the picture for this send, who gets it.
- `CampaignRecipient` is one message of a campaign and what happened to it.
"""

import os
import uuid

from django.conf import settings
from django.db import models

from apps.core.models import BaseModel
from apps.core.validators import validate_image_file


def campaign_image_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()[:8]
    return f"campaigns/{uuid.uuid4().hex}{ext}"


class ConsentSource(models.TextChoices):
    CHECKOUT = "checkout", "Ticked the box at checkout"
    ACCOUNT = "account", "Switched it on in their account"
    STAFF = "staff", "Told the shop (recorded by staff)"


class WhatsAppContact(BaseModel):
    phone = models.CharField(max_length=20, unique=True, help_text="E.164, e.g. +201001234567")
    name = models.CharField(max_length=150, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    opted_in = models.BooleanField(default=False)
    opted_in_at = models.DateTimeField(null=True, blank=True)
    opted_in_source = models.CharField(max_length=16, choices=ConsentSource.choices, blank=True)
    # Once someone asks to stop, no campaign reaches them again until they
    # opt in anew — whatever audience a campaign picks.
    opted_out_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.phone


class TemplateStatus(models.TextChoices):
    APPROVED = "APPROVED", "Approved"
    PENDING = "PENDING", "Pending review"
    REJECTED = "REJECTED", "Rejected"
    PAUSED = "PAUSED", "Paused"
    DISABLED = "DISABLED", "Disabled"
    OTHER = "OTHER", "Other"


class WhatsAppTemplate(BaseModel):
    name = models.CharField(max_length=512)
    language = models.CharField(max_length=16, default="ar")
    category = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=16, choices=TemplateStatus.choices, default=TemplateStatus.PENDING)
    meta_id = models.CharField(max_length=64, blank=True)
    header_format = models.CharField(max_length=16, blank=True, help_text="IMAGE, TEXT, VIDEO, DOCUMENT or blank")
    body_text = models.TextField(blank=True)
    footer_text = models.CharField(max_length=60, blank=True)
    body_variables = models.PositiveSmallIntegerField(default=0)
    rejected_reason = models.CharField(max_length=255, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        unique_together = [("name", "language")]

    def __str__(self):
        return f"{self.name} ({self.language})"


class CampaignAudience(models.TextChoices):
    OPTED_IN = "opted_in", "Only people who agreed to offers"
    ALL = "all", "Every number the shop has (except those who asked to stop)"


class CampaignStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENDING = "sending", "Sending"
    DONE = "done", "Done"
    CANCELLED = "cancelled", "Cancelled"


class Campaign(BaseModel):
    title = models.CharField(max_length=150)
    template = models.ForeignKey(WhatsAppTemplate, on_delete=models.PROTECT, related_name="campaigns")
    image = models.ImageField(upload_to=campaign_image_path, validators=[validate_image_file], null=True, blank=True)
    # One value per {{n}} in the template body, in order. "{name}" becomes the
    # recipient's first name.
    body_params = models.JSONField(default=list, blank=True)
    audience = models.CharField(max_length=16, choices=CampaignAudience.choices, default=CampaignAudience.OPTED_IN)
    status = models.CharField(max_length=16, choices=CampaignStatus.choices, default=CampaignStatus.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class RecipientStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    SENT = "sent", "Accepted by WhatsApp"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped"


class CampaignRecipient(BaseModel):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="recipients")
    contact = models.ForeignKey(WhatsAppContact, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    phone = models.CharField(max_length=20)
    name = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=16, choices=RecipientStatus.choices, default=RecipientStatus.QUEUED, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    provider_message_id = models.CharField(max_length=128, blank=True)
    error = models.CharField(max_length=500, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        unique_together = [("campaign", "phone")]
