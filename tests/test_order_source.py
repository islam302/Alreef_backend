"""Order source: the storefront's hint is cleaned, the channel decided server-side, shown to staff."""

import uuid

import pytest

from apps.orders import attribution
from apps.orders.models import Order

pytestmark = pytest.mark.django_db

CHECKOUT_URL = "/api/v1/checkout/"


@pytest.mark.parametrize(
    "hint, channel, paid",
    [
        ({"gclid": True, "referrer": "google.com"}, "google_ads", True),
        ({"utm_source": "google", "utm_medium": "cpc"}, "google_ads", True),
        ({"referrer": "google.com.eg"}, "google", False),
        ({"referrer": "l.instagram.com"}, "instagram", False),
        ({"utm_source": "ig", "utm_medium": "bio"}, "instagram", False),
        ({"utm_source": "facebook", "utm_medium": "paid_social"}, "facebook", True),
        ({"fbclid": True, "referrer": "lm.facebook.com"}, "facebook", False),
        ({"fbclid": True}, "facebook", False),
        ({"ttclid": True}, "tiktok", True),
        ({"referrer": "tiktok.com"}, "tiktok", False),
        ({"utm_source": "whatsapp"}, "whatsapp", False),
        ({"referrer": "chatgpt.com"}, "ai", False),
        ({"referrer": "bing.com"}, "other_search", False),
        ({"utm_medium": "email", "utm_source": "newsletter"}, "email", False),
        ({"referrer": "honeyblog.example"}, "referral", False),
        ({"landing": "/"}, "direct", False),
        ({}, "direct", False),
    ],
)
def test_classify(hint, channel, paid):
    assert attribution.classify(attribution.clean(hint)) == (channel, paid)


def test_clean_keeps_only_the_allowlist_and_caps_it():
    cleaned = attribution.clean({
        "utm_source": "x" * 500, "gclid": "abc123", "fbclid": True, "email": "a@b.c",
        "referrer": "<script>evil.com", "utm_campaign": 42,
    })
    assert set(cleaned) == {"utm_source", "fbclid", "referrer"}
    assert len(cleaned["utm_source"]) == 100
    assert "<" not in cleaned["referrer"]
    assert attribution.clean("not a dict") is None


def _place(client, product, address, shipping_setup, extra=None):
    client.post("/api/v1/cart/items/", {"variant_id": product["variant"].id, "quantity": 1}, format="json")
    payload = {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"}
    payload.update(extra or {})
    return client.post(CHECKOUT_URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))


def test_checkout_records_the_source(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    response = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup,
        {"attribution": {"utm_source": "instagram", "utm_medium": "paid", "utm_campaign": "ramadan", "landing": "/quiz"}},
    )
    assert response.status_code == 201
    order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])
    assert order.source == "instagram"
    assert order.source_detail == {
        "utm_source": "instagram", "utm_medium": "paid", "utm_campaign": "ramadan", "landing": "/quiz", "paid": True,
    }


def test_checkout_without_attribution_leaves_it_unknown(
    authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    response = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    assert response.status_code == 201
    order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])
    assert order.source == "" and order.source_detail == {}


def test_a_bad_attribution_never_blocks_the_order(
    authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    response = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup,
        {"attribution": {"utm_source": {"nested": "x"}, "gclid": "not-bool"}},
    )
    assert response.status_code == 201
    order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])
    assert order.source == "direct"


def test_staff_see_and_filter_by_source(
    authenticated_client, staff_client, product_with_variant_and_stock, address, shipping_setup,
):
    placed = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup,
        {"attribution": {"gclid": True, "landing": "/products/honey"}},
    )
    number = placed.json()["data"]["order"]["order_number"]

    rows = staff_client.get("/api/v1/admin-api/orders/", {"source": "google_ads"}).json()["data"]
    rows = rows.get("results", rows) if isinstance(rows, dict) else rows
    assert [r["order_number"] for r in rows] == [number]
    assert rows[0]["source"] == "google_ads" and rows[0]["source_paid"] is True

    other = staff_client.get("/api/v1/admin-api/orders/", {"source": "facebook,unknown"}).json()["data"]
    other = other.get("results", other) if isinstance(other, dict) else other
    assert number not in [r["order_number"] for r in other]

    detail = staff_client.get(f"/api/v1/admin-api/orders/{number}/").json()["data"]
    assert detail["source_detail"] == {"gclid": True, "landing": "/products/honey", "paid": True}
