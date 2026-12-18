"""«عرفتنا منين؟», the first visit's channel, and the order-sources report."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from apps.orders import attribution
from apps.orders.models import Order, OrderStatus

pytestmark = pytest.mark.django_db

CHECKOUT_URL = "/api/v1/checkout/"
REPORT_URL = "/api/v1/admin-api/reports/order-sources/"
ORDERS_URL = "/api/v1/admin-api/orders/"


def _place(client, product, address, shipping_setup, extra=None):
    client.post("/api/v1/cart/items/", {"variant_id": product["variant"].id, "quantity": 1}, format="json")
    payload = {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"}
    payload.update(extra or {})
    response = client.post(CHECKOUT_URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


def _rows(response):
    data = response.json()["data"]
    return data.get("results", data) if isinstance(data, dict) else data


# --------------------------------------------------------------------------
# «عرفتنا منين؟»
# --------------------------------------------------------------------------
def test_heard_from_is_saved(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    order = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup, {"heard_from": "chatgpt"},
    )
    assert order.heard_from == "chatgpt"


@pytest.mark.parametrize("answer", ["myspace", "", None, 42, {"x": 1}, ["chatgpt"], "x" * 500])
def test_an_unknown_heard_from_never_blocks_the_order(
    answer, authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    order = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup, {"heard_from": answer},
    )
    assert order.heard_from == ""


def test_heard_from_absent_is_blank(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    order = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    assert order.heard_from == "" and order.first_source == "" and order.source == ""


# --------------------------------------------------------------------------
# First visit
# --------------------------------------------------------------------------
def test_first_touch_is_saved_and_classified(
    authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    order = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup,
        {"attribution": {
            "utm_source": "instagram", "landing": "/products/honey",
            "first": {"referrer": "chatgpt.com", "landing": "/", "email": "a@b.c", "gclid": "no"},
        }},
    )
    assert order.source == "instagram"
    assert order.first_source == "ai"
    assert order.source_detail == {
        "utm_source": "instagram", "landing": "/products/honey",
        "first": {"referrer": "chatgpt.com", "landing": "/", "channel": "ai"},
    }


def test_first_touch_falls_back_to_the_last(
    authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    order = _place(
        authenticated_client, product_with_variant_and_stock, address, shipping_setup,
        {"attribution": {"gclid": True, "first": "not a dict"}},
    )
    assert order.source == "google_ads" and order.first_source == "google_ads"
    assert "first" not in order.source_detail


def test_clean_ignores_the_nested_first_key():
    assert attribution.clean({"referrer": "bing.com", "first": {"referrer": "chatgpt.com"}}) == {"referrer": "bing.com"}


# --------------------------------------------------------------------------
# Admin list
# --------------------------------------------------------------------------
def _order(number, *, status=OrderStatus.CONFIRMED, total="100.00", source="", first_source="", heard_from="",
           at=None):
    order = Order.objects.create(
        order_number=number, status=status,
        customer_name="Test", customer_email="t@example.com", customer_phone="+201001234567",
        shipping_address_snapshot={}, shipping_method_name="Standard", payment_method="cod",
        subtotal=Decimal(total), grand_total=Decimal(total),
        source=source, first_source=first_source, heard_from=heard_from,
    )
    if at is not None:
        Order.objects.filter(pk=order.pk).update(created_at=at)
    return order


def test_staff_see_and_filter_by_heard_from(staff_client):
    _order("ORD-HF-1", heard_from="chatgpt", source="direct", first_source="ai")
    _order("ORD-HF-2", heard_from="friend")
    _order("ORD-HF-3")

    rows = _rows(staff_client.get(ORDERS_URL, {"heard_from": "chatgpt"}))
    assert [r["order_number"] for r in rows] == ["ORD-HF-1"]
    assert rows[0]["heard_from"] == "chatgpt" and rows[0]["first_source"] == "ai"

    rows = _rows(staff_client.get(ORDERS_URL, {"heard_from": "friend,unknown"}))
    assert sorted(r["order_number"] for r in rows) == ["ORD-HF-2", "ORD-HF-3"]

    detail = staff_client.get(f"{ORDERS_URL}ORD-HF-1/").json()["data"]
    assert detail["heard_from"] == "chatgpt" and detail["first_source"] == "ai"


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def _at(day, hour=12):
    return dt.datetime(2026, 12, day, hour, tzinfo=dt.timezone.utc)


def test_report_numbers(staff_client):
    # The three AI buckets, each counted once.
    _order("R-1", total="100.00", source="ai", first_source="ai", heard_from="chatgpt", at=_at(2))
    _order("R-2", total="200.00", source="instagram", first_source="ai", heard_from="chatgpt", at=_at(3))
    _order("R-3", total="50.50", source="direct", first_source="direct", heard_from="other_ai", at=_at(4))
    # Not AI.
    _order("R-4", total="10.00", source="facebook", first_source="facebook", heard_from="facebook", at=_at(5))
    _order("R-5", total="20.00", at=_at(6))
    # 23:30 UTC on 30 Nov is 01:30 on 1 Dec in Cairo: it is a December order.
    _order("R-6", total="1.00", source="direct", first_source="direct", at=dt.datetime(2026, 11, 30, 23, 30, tzinfo=dt.timezone.utc))
    # Excluded: cancelled, returned, outside the range.
    _order("R-7", total="999.00", source="ai", status=OrderStatus.CANCELLED, at=_at(7))
    _order("R-8", total="999.00", source="ai", status=OrderStatus.RETURNED, at=_at(7))
    _order("R-9", total="999.00", source="ai", at=dt.datetime(2026, 11, 15, 12, tzinfo=dt.timezone.utc))

    response = staff_client.get(REPORT_URL, {"date_from": "2026-12-01", "date_to": "2026-12-31"})
    assert response.status_code == 200
    data = response.json()["data"]

    assert data["date_from"] == "2026-12-01" and data["date_to"] == "2026-12-31"
    assert data["total"] == {"orders": 6, "revenue": "381.50"}
    assert data["ai"] == {
        "link": {"orders": 1, "revenue": "100.00"},
        "first_visit": {"orders": 1, "revenue": "200.00"},
        "name_search": {"orders": 1, "revenue": "50.50"},
        "total": {"orders": 3, "revenue": "350.50"},
    }

    by_source = {r["key"]: r for r in data["by_source"]}
    assert by_source["direct"] == {"key": "direct", "label": "مباشر", "orders": 2, "revenue": "51.50"}
    assert by_source[""]["label"] == "مش معروف" and by_source[""]["orders"] == 1
    assert data["by_source"][0]["key"] == "direct"  # most orders first
    assert [r["orders"] for r in data["by_source"]] == sorted((r["orders"] for r in data["by_source"]), reverse=True)

    by_first = {r["key"]: r for r in data["by_first_source"]}
    assert by_first["ai"]["orders"] == 2 and by_first["ai"]["revenue"] == "300.00"

    by_heard = {r["key"]: r for r in data["by_heard_from"]}
    assert by_heard["chatgpt"] == {"key": "chatgpt", "label": "شات جي بي تي", "orders": 2, "revenue": "300.00"}
    assert by_heard[""] == {"key": "", "label": "ما جاوبش", "orders": 2, "revenue": "21.00"}

    assert data["months"] == [{"month": "2026-12", "orders": 6, "revenue": "381.50", "ai_orders": 3}]


def test_report_months_cover_the_range(staff_client):
    _order("M-1", total="5.00", source="ai", at=dt.datetime(2026, 10, 20, 12, tzinfo=dt.timezone.utc))
    data = staff_client.get(REPORT_URL, {"date_from": "2026-10-15", "date_to": "2026-12-05"}).json()["data"]
    assert [m["month"] for m in data["months"]] == ["2026-10", "2026-11", "2026-12"]
    assert data["months"][0] == {"month": "2026-10", "orders": 1, "revenue": "5.00", "ai_orders": 1}
    assert data["months"][1] == {"month": "2026-11", "orders": 0, "revenue": "0.00", "ai_orders": 0}


def test_report_defaults_to_this_month(staff_client):
    from django.utils import timezone

    today = timezone.localdate()
    data = staff_client.get(REPORT_URL).json()["data"]
    assert data["date_from"] == today.replace(day=1).isoformat() and data["date_to"] == today.isoformat()
    assert data["total"] == {"orders": 0, "revenue": "0.00"}
    assert data["by_source"] == [] and data["ai"]["total"] == {"orders": 0, "revenue": "0.00"}


@pytest.mark.parametrize("params", [
    {"date_from": "2026-13-45"},
    {"date_to": "yesterday"},
    {"date_from": "2026-12-10", "date_to": "2026-12-01"},
    {"date_from": "2020-01-01", "date_to": "2026-12-01"},
])
def test_report_rejects_bad_dates(staff_client, params):
    assert staff_client.get(REPORT_URL, params).status_code == 400


def test_report_is_staff_only(api_client, authenticated_client):
    assert api_client.get(REPORT_URL).status_code in (401, 403)
    assert authenticated_client.get(REPORT_URL).status_code == 403
