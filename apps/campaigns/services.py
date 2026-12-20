"""Campaign logic: who the shop can reach, who agreed, and starting a send."""

import logging

from django.db import transaction
from django.utils import timezone

from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.frontend_links import canonical_storefront_url
from apps.notifications.whatsapp import to_e164

from . import meta
from .models import (
    Campaign,
    CampaignAudience,
    CampaignRecipient,
    CampaignStatus,
    ConsentSource,
    TemplateStatus,
    WhatsAppContact,
    WhatsAppTemplate,
)

logger = logging.getLogger(__name__)

NAME_TOKEN = "{name}"


# --------------------------------------------------------------------------
# Numbers and consent
# --------------------------------------------------------------------------
def known_numbers() -> dict[str, dict]:
    """
    Every customer number the shop holds, keyed by E.164: from accounts, from
    orders (guests included) and from the contact form, with the newest name.
    """
    from apps.content.models import ContactMessage
    from apps.orders.models import Order
    from apps.users.models import User

    found: dict[str, dict] = {}

    def add(raw, name, source, user_id=None):
        phone = to_e164(raw)
        if not phone:
            return
        row = found.setdefault(phone, {"name": "", "user_id": None, "sources": set(), "orders": 0})
        if name and not row["name"]:
            row["name"] = " ".join(str(name).split())[:150]
        if user_id and not row["user_id"]:
            row["user_id"] = user_id
        row["sources"].add(source)
        if source == "order":
            row["orders"] += 1

    for order in Order.objects.order_by("-created_at").values("customer_phone", "customer_name", "user_id"):
        add(order["customer_phone"], order["customer_name"], "order", order["user_id"])
    for user in User.objects.filter(is_staff=False).exclude(phone=None).values("id", "phone", "first_name", "last_name"):
        add(user["phone"], f"{user['first_name']} {user['last_name']}".strip(), "account", user["id"])
    for message in ContactMessage.objects.order_by("-created_at").values("phone", "name"):
        add(message["phone"], message["name"], "contact")
    return found


def accounts_without_orders(known: dict[str, dict]) -> list[str]:
    """Numbers of customer accounts with no order, neither on the account nor on the number."""
    from apps.orders.models import Order

    buyers = set(Order.objects.exclude(user=None).values_list("user_id", flat=True))
    return [
        phone for phone, row in known.items()
        if "account" in row["sources"] and not row["orders"] and row["user_id"] not in buyers
    ]


def sync_contacts() -> dict[str, dict]:
    """Make sure every known number has a contact row; returns the known numbers."""
    numbers = known_numbers()
    existing = set(WhatsAppContact.objects.filter(phone__in=list(numbers)).values_list("phone", flat=True))
    WhatsAppContact.objects.bulk_create(
        [
            WhatsAppContact(phone=phone, name=row["name"], user_id=row["user_id"])
            for phone, row in numbers.items() if phone not in existing
        ],
        ignore_conflicts=True,
    )
    return numbers


def record_consent(*, phone, name: str = "", user=None, source: str = ConsentSource.STAFF, note: str = "") -> WhatsAppContact | None:
    """Someone agreed to offers on WhatsApp. Returns None for a number WhatsApp cannot reach."""
    e164 = to_e164(phone)
    if not e164:
        return None
    contact, _ = WhatsAppContact.objects.get_or_create(phone=e164, defaults={"name": (name or "")[:150]})
    contact.opted_in = True
    contact.opted_in_at = timezone.now()
    contact.opted_in_source = source
    contact.opted_out_at = None
    if name and not contact.name:
        contact.name = name[:150]
    if user is not None and contact.user_id is None:
        contact.user = user
    if note:
        contact.note = note[:255]
    contact.save()
    return contact


def record_opt_out(contact: WhatsAppContact, note: str = "") -> WhatsAppContact:
    contact.opted_in = False
    contact.opted_out_at = timezone.now()
    if note:
        contact.note = note[:255]
    contact.save()
    return contact


def audience_queryset(audience: str):
    contacts = WhatsAppContact.objects.filter(opted_out_at__isnull=True)
    if audience == CampaignAudience.OPTED_IN:
        contacts = contacts.filter(opted_in=True)
    return contacts


def audience_counts() -> dict:
    sync_contacts()
    return {
        CampaignAudience.OPTED_IN: audience_queryset(CampaignAudience.OPTED_IN).count(),
        CampaignAudience.ALL: audience_queryset(CampaignAudience.ALL).count(),
        "opted_out": WhatsAppContact.objects.filter(opted_out_at__isnull=False).count(),
    }


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
STATUSES = {choice.value for choice in TemplateStatus}


@transaction.atomic
def sync_templates() -> int:
    rows = meta.list_templates()
    now = timezone.now()
    for row in rows:
        status = row["status"] if row["status"] in STATUSES else TemplateStatus.OTHER
        WhatsAppTemplate.objects.update_or_create(
            name=row["name"], language=row["language"],
            defaults={**{k: v for k, v in row.items() if k not in ("name", "language", "status")}, "status": status, "synced_at": now},
        )
    seen = {(row["name"], row["language"]) for row in rows}
    # Deleted in WhatsApp Manager: keep the row (old campaigns point at it), mark it unusable.
    for template in WhatsAppTemplate.objects.exclude(status=TemplateStatus.DISABLED):
        if (template.name, template.language) not in seen:
            template.status = TemplateStatus.DISABLED
            template.save(update_fields=["status", "updated_at"])
    return len(rows)


def create_template(*, name: str, language: str, body: str, footer: str = "", image=None) -> WhatsAppTemplate:
    name = (name or "").strip().lower()
    if not meta.TEMPLATE_NAME.match(name):
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "اسم القالب لازم يكون حروف إنجليزي صغيرة وأرقام و _ بس، زي offer_ramadan.")
    if WhatsAppTemplate.objects.filter(name=name, language=language).exists():
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "فيه قالب بنفس الاسم واللغة. اختار اسم تاني.")
    body = (body or "").strip()
    if not body:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "اكتب نص الرسالة.")
    image_payload = None
    if image is not None:
        image.seek(0)
        image_payload = (image.read(), getattr(image, "content_type", "") or "image/jpeg")
    result = meta.create_template(name=name, language=language, body=body, footer=(footer or "").strip(), image=image_payload)
    return WhatsAppTemplate.objects.create(
        name=name, language=language, category=result["category"], meta_id=result["meta_id"],
        status=result["status"] if result["status"] in STATUSES else TemplateStatus.PENDING,
        header_format="IMAGE" if image is not None else "", body_text=body, footer_text=(footer or "")[:60],
        body_variables=meta.count_variables(body), synced_at=timezone.now(),
    )


# --------------------------------------------------------------------------
# Campaigns
# --------------------------------------------------------------------------
def first_name(name: str) -> str:
    return (name or "").strip().split(" ")[0] if (name or "").strip() else "حضرتك"


def body_for(campaign: Campaign, name: str) -> list[str]:
    return [first_name(name) if str(value).strip() == NAME_TOKEN else str(value) for value in campaign.body_params or []]


def preview_text(template: WhatsAppTemplate, params: list, name: str = "أحمد") -> str:
    text = template.body_text or ""
    for index, value in enumerate(params or [], start=1):
        filled = first_name(name) if str(value).strip() == NAME_TOKEN else str(value)
        text = text.replace(f"{{{{{index}}}}}", filled)
    return text


def image_url(campaign: Campaign) -> str:
    return canonical_storefront_url(campaign.image.url) if campaign.image else ""


def validate_campaign(campaign: Campaign):
    template = campaign.template
    if template.status != TemplateStatus.APPROVED:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "القالب لسه Meta ما وافقتش عليه، فمينفعش نبعت بيه.")
    if template.header_format == "IMAGE" and not campaign.image:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "القالب ده فيه صورة، ارفع صورة للحملة.")
    if template.header_format not in ("", "IMAGE"):
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "القالب ده فيه فيديو أو ملف أو عنوان نصي، والحملات بتدعم الصورة بس.")
    if len(campaign.body_params or []) != template.body_variables:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"القالب محتاج {template.body_variables} قيمة للفراغات في النص.")
    if any(not str(v).strip() for v in campaign.body_params or []):
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "املا كل الفراغات في نص الرسالة.")


def start_campaign(campaign: Campaign) -> Campaign:
    """Fix the list of recipients and queue the send. Only a draft starts, and only once."""
    from .tasks import send_campaign_task

    if not meta.is_configured():
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "واتساب الرسمي لسه مش متوصّل على السيرفر.")
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().select_related("template").get(pk=campaign.pk)
        if campaign.status != CampaignStatus.DRAFT:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "الحملة دي اتبعتت قبل كده.")
        validate_campaign(campaign)
        sync_contacts()
        contacts = list(audience_queryset(campaign.audience))
        if not contacts:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "مفيش حد في الجمهور ده.")
        CampaignRecipient.objects.bulk_create(
            [CampaignRecipient(campaign=campaign, contact=c, phone=c.phone, name=c.name) for c in contacts],
            ignore_conflicts=True,
        )
        campaign.status = CampaignStatus.SENDING
        campaign.started_at = timezone.now()
        campaign.save(update_fields=["status", "started_at", "updated_at"])
        transaction.on_commit(lambda: send_campaign_task.delay(campaign.pk))
    return campaign


def cancel_campaign(campaign: Campaign) -> Campaign:
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign.pk)
        if campaign.status not in (CampaignStatus.DRAFT, CampaignStatus.SENDING):
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "الحملة خلصت خلاص.")
        campaign.recipients.filter(status="queued").update(status="skipped", error="الحملة اتوقفت")
        campaign.status = CampaignStatus.CANCELLED
        campaign.finished_at = timezone.now()
        campaign.save(update_fields=["status", "finished_at", "updated_at"])
    return campaign


def campaign_counts(campaign: Campaign) -> dict:
    from django.db.models import Count

    rows = dict(campaign.recipients.values_list("status").annotate(n=Count("id")))
    return {"total": sum(rows.values()), **{key: rows.get(key, 0) for key in ("queued", "sent", "failed", "skipped")}}
