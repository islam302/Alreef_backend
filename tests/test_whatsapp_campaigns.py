"""WhatsApp campaigns: who agreed, templates, and sending through the Cloud API (Meta faked)."""

import io
import uuid
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.campaigns import meta, services
from apps.campaigns.models import (
    Campaign,
    CampaignAudience,
    CampaignRecipient,
    CampaignStatus,
    ConsentSource,
    TemplateStatus,
    WhatsAppContact,
    WhatsAppTemplate,
)
from apps.campaigns.tasks import send_campaign_task
from apps.orders.models import Order

pytestmark = pytest.mark.django_db

BASE = "/api/v1/admin-api/whatsapp"


@pytest.fixture
def meta_on(settings):
    settings.WHATSAPP_ACCESS_TOKEN = "test-token"
    settings.WHATSAPP_PHONE_NUMBER_ID = "111"
    settings.WHATSAPP_BUSINESS_ACCOUNT_ID = "222"
    settings.WHATSAPP_APP_ID = "333"
    settings.CANONICAL_STOREFRONT_URL = "https://www.alref.net"
    return settings


def _png(name="offer.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 150, 30)).save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def _response(status=200, body=None):
    response = mock.Mock()
    response.status_code = status
    response.json.return_value = body if body is not None else {}
    return response


def _place(client, product, address, shipping_setup, extra=None):
    client.post("/api/v1/cart/items/", {"variant_id": product["variant"].id, "quantity": 1}, format="json")
    payload = {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"}
    payload.update(extra or {})
    response = client.post("/api/v1/checkout/", payload, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


@pytest.fixture
def approved(db):
    return WhatsAppTemplate.objects.create(
        name="offer_winter", language="ar", category="MARKETING", status=TemplateStatus.APPROVED,
        header_format="IMAGE", body_text="أهلاً {{1}}، خصم {{2}} على كل العسل.", body_variables=2,
    )


def _contact(phone, opted_in=False, name="", opted_out=False):
    from django.utils import timezone

    return WhatsAppContact.objects.create(
        phone=phone, name=name, opted_in=opted_in, opted_out_at=timezone.now() if opted_out else None,
    )


# ---------------------------------------------------------------- consent
def test_checkout_box_records_consent(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    order = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup, {"whatsapp_offers": True})
    contact = WhatsAppContact.objects.get(phone="+201001234567")
    assert contact.opted_in and contact.opted_in_source == ConsentSource.CHECKOUT
    assert order.order_number in contact.note


def test_no_box_no_consent(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    assert not WhatsAppContact.objects.filter(opted_in=True).exists()


def test_known_numbers_merge_orders_and_accounts(authenticated_client, product_with_variant_and_stock, address, shipping_setup, user):
    _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    user.phone = "+201112223334"
    user.save()
    numbers = services.sync_contacts()
    assert "+201001234567" in numbers and numbers["+201001234567"]["orders"] == 1
    assert "account" in numbers["+201112223334"]["sources"]
    assert WhatsAppContact.objects.count() == 2
    assert not WhatsAppContact.objects.filter(opted_in=True).exists()  # knowing a number is not consent


def test_no_orders_lists_accounts_that_never_ordered(staff_client, authenticated_client, product_with_variant_and_stock, address, shipping_setup, user):
    from apps.users.models import User

    # The buyer's account number differs from the one on the order: still a buyer.
    _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    user.phone = "+201112223334"
    user.save()
    User.objects.create_user(email="new@example.com", password="SuperSecret123", first_name="منى", phone="+201223334445")
    quitter = User.objects.create_user(email="stop@example.com", password="SuperSecret123", phone="+201223334446")
    services.sync_contacts()
    services.record_opt_out(WhatsAppContact.objects.get(phone=quitter.phone))

    rows = staff_client.get(f"{BASE}/contacts/", {"show": "no_orders"}).json()["data"]
    assert [r["phone"] for r in rows] == ["+201223334445"]


def test_staff_consent_needs_a_note_and_opt_out_wins(staff_client):
    contact = _contact("+201001112223")
    assert staff_client.post(f"{BASE}/contacts/{contact.id}/consent/", {}, format="json").status_code == 400
    ok = staff_client.post(f"{BASE}/contacts/{contact.id}/consent/", {"note": "وافق في الشات"}, format="json")
    assert ok.status_code == 200 and ok.json()["data"]["opted_in"] is True
    assert services.audience_queryset(CampaignAudience.OPTED_IN).count() == 1
    staff_client.post(f"{BASE}/contacts/{contact.id}/opt-out/", {}, format="json")
    assert services.audience_queryset(CampaignAudience.OPTED_IN).count() == 0
    assert services.audience_queryset(CampaignAudience.ALL).count() == 0


def test_staff_adds_a_number_with_consent(staff_client):
    response = staff_client.post(f"{BASE}/contacts/", {"phone": "0100 555 6677", "name": "سارة", "note": "في الفرع"}, format="json")
    assert response.status_code == 201
    assert WhatsAppContact.objects.get(phone="+201005556677").opted_in
    bad = staff_client.post(f"{BASE}/contacts/", {"phone": "0403331234", "note": "x"}, format="json")
    assert bad.status_code == 400  # a landline cannot get WhatsApp


def test_customers_cannot_reach_any_of_it(api_client, authenticated_client):
    for client, code in ((api_client, 401), (authenticated_client, 403)):
        assert client.get(f"{BASE}/status/").status_code == code
        assert client.get(f"{BASE}/contacts/").status_code == code
        assert client.get(f"{BASE}/campaigns/").status_code == code


def test_status_says_what_is_missing(staff_client):
    data = staff_client.get(f"{BASE}/status/").json()["data"]
    assert data["configured"] is False and "WHATSAPP_ACCESS_TOKEN" in data["missing"]


# ---------------------------------------------------------------- templates
def test_create_template_with_picture(staff_client, meta_on):
    calls = [
        _response(200, {"id": "upload:abc"}),   # start upload session
        _response(200, {"h": "4::handle"}),      # upload bytes
        _response(200, {"id": "999", "status": "PENDING", "category": "MARKETING"}),
    ]
    with mock.patch("apps.campaigns.meta.requests.post", side_effect=calls) as post:
        response = staff_client.post(
            f"{BASE}/templates/",
            {"name": "offer_winter", "body": "أهلاً {{1}}، خصم الشتا وصل.", "footer": "ابعت «إلغاء» لو مش عاوز رسايل", "image": _png()},
            format="multipart",
        )
    assert response.status_code == 201, response.content
    template = WhatsAppTemplate.objects.get(name="offer_winter")
    assert template.status == TemplateStatus.PENDING and template.header_format == "IMAGE" and template.body_variables == 1
    sent = post.call_args_list[2].kwargs["json"]
    assert sent["category"] == "MARKETING"
    assert sent["components"][0] == {"type": "HEADER", "format": "IMAGE", "example": {"header_handle": ["4::handle"]}}
    assert sent["components"][1]["example"] == {"body_text": [["أحمد"]]}
    assert "test-token" not in str(response.content)


def test_template_name_must_be_meta_style(staff_client, meta_on):
    response = staff_client.post(f"{BASE}/templates/", {"name": "عرض الشتا", "body": "x"}, format="multipart")
    assert response.status_code == 400


def test_template_needs_meta_connected(staff_client):
    response = staff_client.post(f"{BASE}/templates/", {"name": "offer", "body": "x"}, format="multipart")
    assert response.status_code == 400 and "مش متوصّل" in response.json()["message"]


def test_sync_templates(staff_client, meta_on, approved):
    WhatsAppTemplate.objects.create(name="gone_one", language="ar", status=TemplateStatus.APPROVED)
    page = {"data": [{
        "id": "1", "name": "offer_winter", "language": "ar", "status": "APPROVED", "category": "MARKETING",
        "components": [{"type": "HEADER", "format": "IMAGE"}, {"type": "BODY", "text": "أهلاً {{1}} {{2}} {{3}}"}],
    }], "paging": {}}
    with mock.patch("apps.campaigns.meta.requests.get", return_value=_response(200, page)):
        response = staff_client.post(f"{BASE}/templates/sync/")
    assert response.status_code == 200 and response.json()["data"]["synced"] == 1
    approved.refresh_from_db()
    assert approved.body_variables == 3
    assert WhatsAppTemplate.objects.get(name="gone_one").status == TemplateStatus.DISABLED


# ---------------------------------------------------------------- campaigns
def _campaign(staff_client, template, params, audience="opted_in", image=True):
    data = {"title": "عرض الشتا", "template": template.id, "body_params": '["{name}", "20%"]' if params is None else params, "audience": audience}
    if image:
        data["image"] = _png()
    response = staff_client.post(f"{BASE}/campaigns/", data, format="multipart")
    assert response.status_code == 201, response.content
    return Campaign.objects.get(pk=response.json()["data"]["id"])


def test_campaign_sends_only_to_people_who_agreed(staff_client, meta_on, approved):
    _contact("+201001111111", opted_in=True, name="منى أحمد")
    _contact("+201002222222", opted_in=True, name="")
    _contact("+201003333333", opted_in=False, name="كريم")
    _contact("+201004444444", opted_in=True, name="سعيد", opted_out=True)
    campaign = _campaign(staff_client, approved, None)
    assert "أهلاً أحمد" in staff_client.get(f"{BASE}/campaigns/{campaign.id}/").json()["data"]["preview"]

    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(json)
        return _response(200, {"messages": [{"id": f"wamid.{len(sent)}"}]})

    with mock.patch("apps.campaigns.tasks.send_campaign_task.delay") as delay:
        with mock.patch("apps.campaigns.services.transaction.on_commit", side_effect=lambda fn: fn()):
            response = staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/")
    assert response.status_code == 200, response.content
    delay.assert_called_once_with(campaign.id)
    with mock.patch("apps.campaigns.meta.requests.post", side_effect=fake_post), mock.patch("apps.campaigns.tasks.time.sleep"):
        send_campaign_task(campaign.id)

    assert sorted(p["to"] for p in sent) == ["201001111111", "201002222222"]
    first = next(p for p in sent if p["to"] == "201001111111")["template"]
    assert first["name"] == "offer_winter" and first["language"] == {"code": "ar"}
    header, body = first["components"]
    assert header["parameters"][0]["image"]["link"].startswith("https://www.alref.net/media/campaigns/")
    assert [p["text"] for p in body["parameters"]] == ["منى", "20%"]
    nameless = next(p for p in sent if p["to"] == "201002222222")["template"]["components"][1]
    assert nameless["parameters"][0]["text"] == "حضرتك"
    campaign.refresh_from_db()
    assert campaign.status == CampaignStatus.DONE
    assert set(campaign.recipients.values_list("status", flat=True)) == {"sent"}
    # once sent it cannot be sent, edited or deleted again
    assert staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/").status_code == 400
    assert staff_client.patch(f"{BASE}/campaigns/{campaign.id}/", {"title": "x"}, format="json").status_code == 400
    assert staff_client.delete(f"{BASE}/campaigns/{campaign.id}/").status_code == 400


def test_all_numbers_audience_still_skips_opt_outs(staff_client, meta_on, approved):
    _contact("+201001111111", opted_in=True)
    _contact("+201003333333", opted_in=False)
    _contact("+201004444444", opted_out=True)
    campaign = _campaign(staff_client, approved, None, audience="all")
    with mock.patch("apps.campaigns.tasks.send_campaign_task.delay"):
        with mock.patch("apps.campaigns.services.transaction.on_commit", side_effect=lambda fn: fn()):
            staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/")
    assert sorted(CampaignRecipient.objects.values_list("phone", flat=True)) == ["+201001111111", "+201003333333"]


def test_failures_are_recorded_and_the_campaign_closes(staff_client, meta_on, approved):
    _contact("+201001111111", opted_in=True, name="منى")
    _contact("+201002222222", opted_in=True, name="هالة")
    campaign = _campaign(staff_client, approved, None)
    with mock.patch("apps.campaigns.tasks.send_campaign_task.delay"):
        with mock.patch("apps.campaigns.services.transaction.on_commit", side_effect=lambda fn: fn()):
            staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/")
    def answer(url, json=None, headers=None, timeout=None):
        if json["to"] == "201001111111":
            return _response(400, {"error": {"code": 131026, "message": "Message undeliverable"}})
        return _response(200, {"messages": [{"id": "wamid.ok"}]})

    with mock.patch("apps.campaigns.meta.requests.post", side_effect=answer), mock.patch("apps.campaigns.tasks.time.sleep"):
        send_campaign_task(campaign.id)
    statuses = dict(CampaignRecipient.objects.values_list("phone", "status"))
    assert statuses == {"+201001111111": "failed", "+201002222222": "sent"}
    assert "131026" in CampaignRecipient.objects.get(phone="+201001111111").error
    campaign.refresh_from_db()
    assert campaign.status == CampaignStatus.DONE


def test_cannot_send_without_meta_or_with_a_bad_setup(staff_client, settings, approved):
    _contact("+201001111111", opted_in=True)
    campaign = _campaign(staff_client, approved, None)
    assert staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/").status_code == 400  # not connected
    settings.WHATSAPP_ACCESS_TOKEN, settings.WHATSAPP_PHONE_NUMBER_ID, settings.WHATSAPP_BUSINESS_ACCOUNT_ID = "t", "1", "2"
    no_picture = _campaign(staff_client, approved, None, image=False)
    assert "صورة" in staff_client.post(f"{BASE}/campaigns/{no_picture.id}/send/").json()["message"]
    wrong_count = _campaign(staff_client, approved, '["{name}"]')
    assert "2" in staff_client.post(f"{BASE}/campaigns/{wrong_count.id}/send/").json()["message"]
    approved.status = TemplateStatus.PENDING
    approved.save()
    assert staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/").status_code == 400
    assert not CampaignRecipient.objects.exists()


def test_cancel_stops_what_is_left(staff_client, meta_on, approved):
    _contact("+201001111111", opted_in=True)
    campaign = _campaign(staff_client, approved, None)
    with mock.patch("apps.campaigns.tasks.send_campaign_task.delay"):
        with mock.patch("apps.campaigns.services.transaction.on_commit", side_effect=lambda fn: fn()):
            staff_client.post(f"{BASE}/campaigns/{campaign.id}/send/")
    assert staff_client.post(f"{BASE}/campaigns/{campaign.id}/cancel/").status_code == 200
    with mock.patch("apps.campaigns.meta.requests.post") as post:
        send_campaign_task(campaign.id)
    post.assert_not_called()
    assert CampaignRecipient.objects.get().status == "skipped"


def test_build_message_without_picture_or_params():
    payload = meta.build_message(to="+201001111111", template_name="hello", language="ar", body=[])
    assert payload["to"] == "201001111111" and "components" not in payload["template"]
