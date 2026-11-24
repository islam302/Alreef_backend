"""
Deleting orders from the dashboard.

Orders are the financial record, so only a cancelled order that never moved
money or goods can go: anything else is refused with a reason and left
untouched. Every deletion leaves an audit entry with what was removed.

Requires Postgres at localhost:5433 (see docker-compose.yml).
"""
from decimal import Decimal

import pytest
from djmoney.money import Money

from apps.audit.models import AuditAction, AuditLog
from apps.orders.models import Order, OrderStatus
from apps.payments.models import Payment, PaymentStatus

pytestmark = pytest.mark.django_db

URL = "/api/v1/admin-api/orders/delete/"


def _order(number, status=OrderStatus.CANCELLED):
    return Order.objects.create(
        order_number=number, status=status,
        customer_name="Test", customer_email="t@example.com", customer_phone="+201001234567",
        shipping_address_snapshot={}, shipping_method_name="Standard", payment_method="cod",
        subtotal=Decimal("100.00"), grand_total=Decimal("130.00"),
    )


def _payment(order, status):
    return Payment.objects.create(
        order=order, provider="manual", method="cod", amount=Money("130.00", "EGP"), status=status,
    )


def test_deletes_a_cancelled_unpaid_order_and_audits_it(staff_client):
    order = _order("ORD-DEL-1")
    _payment(order, PaymentStatus.CANCELLED)

    response = staff_client.post(URL, {"order_numbers": ["ORD-DEL-1"]}, format="json")

    assert response.status_code == 200
    assert response.json()["data"] == {"deleted": ["ORD-DEL-1"], "refused": []}
    assert not Order.objects.filter(order_number="ORD-DEL-1").exists()
    assert not Payment.objects.filter(order_id=order.pk).exists()
    log = AuditLog.objects.get(action=AuditAction.DELETE, model_name="Order")
    assert log.changes["order_number"] == "ORD-DEL-1"
    assert log.changes["grand_total"] == "130.00"


@pytest.mark.parametrize("status", [OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.DELIVERED])
def test_refuses_an_order_that_is_not_cancelled(staff_client, status):
    _order("ORD-DEL-2", status=status)

    data = staff_client.post(URL, {"order_numbers": ["ORD-DEL-2"]}, format="json").json()["data"]

    assert data["deleted"] == []
    assert data["refused"][0]["order_number"] == "ORD-DEL-2"
    assert Order.objects.filter(order_number="ORD-DEL-2").exists()


@pytest.mark.parametrize("status", [PaymentStatus.CAPTURED, PaymentStatus.AUTHORIZED, PaymentStatus.REFUNDED])
def test_refuses_a_cancelled_order_that_moved_money(staff_client, status):
    order = _order("ORD-DEL-3")
    _payment(order, status)

    data = staff_client.post(URL, {"order_numbers": ["ORD-DEL-3"]}, format="json").json()["data"]

    assert data["deleted"] == []
    assert Order.objects.filter(order_number="ORD-DEL-3").exists()


def test_mixed_batch_deletes_only_what_is_allowed(staff_client):
    _order("ORD-DEL-A")
    _order("ORD-DEL-B", status=OrderStatus.SHIPPED)

    data = staff_client.post(
        URL, {"order_numbers": ["ORD-DEL-A", "ORD-DEL-B", "ORD-NOPE"]}, format="json"
    ).json()["data"]

    assert data["deleted"] == ["ORD-DEL-A"]
    assert {r["order_number"] for r in data["refused"]} == {"ORD-DEL-B", "ORD-NOPE"}


@pytest.mark.parametrize("body", [{}, {"order_numbers": []}, {"order_numbers": "ORD-1"}, {"order_numbers": [1]}])
def test_rejects_a_malformed_request(staff_client, body):
    assert staff_client.post(URL, body, format="json").status_code == 400


def test_customers_and_anonymous_cannot_delete(api_client, authenticated_client):
    _order("ORD-DEL-4")

    assert api_client.post(URL, {"order_numbers": ["ORD-DEL-4"]}, format="json").status_code in (401, 403)
    assert authenticated_client.post(URL, {"order_numbers": ["ORD-DEL-4"]}, format="json").status_code == 403
    assert Order.objects.filter(order_number="ORD-DEL-4").exists()


def test_order_detail_says_why_it_cannot_be_deleted(staff_client):
    _order("ORD-DEL-5", status=OrderStatus.CONFIRMED)
    _order("ORD-DEL-6")

    blocked = staff_client.get("/api/v1/admin-api/orders/ORD-DEL-5/").json()["data"]["delete_blocker"]
    free = staff_client.get("/api/v1/admin-api/orders/ORD-DEL-6/").json()["data"]["delete_blocker"]

    assert blocked
    assert free == ""
