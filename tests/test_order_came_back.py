"""«الطلب رجع»: the courier brought an undelivered parcel back."""

import uuid

import pytest

from apps.coupons.models import Coupon, CouponDiscountType, CouponUsage
from apps.orders.models import Order, OrderStatus
from apps.orders.services import transition_status
from apps.payments.models import Payment, PaymentStatus

pytestmark = pytest.mark.django_db


def _url(order):
    return f"/api/v1/admin-api/orders/{order.order_number}/came-back/"


@pytest.fixture
def place(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    def _place(*, coupon_code="", ship=True, quantity=2):
        variant = product_with_variant_and_stock["variant"]
        authenticated_client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": quantity}, format="json")
        response = authenticated_client.post(
            "/api/v1/checkout/",
            {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id,
             "payment_method": "cod", "coupon_code": coupon_code},
            format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        assert response.status_code == 201, response.content
        order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])
        if ship:
            for status in (OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.SHIPPED):
                order = transition_status(order, status)
        return order

    return _place


def test_came_back_closes_order_and_restocks(staff_client, place, product_with_variant_and_stock):
    batch = product_with_variant_and_stock["batch"]
    order = place(quantity=2)
    batch.refresh_from_db()
    assert batch.quantity == 8

    response = staff_client.post(_url(order), {"note": "العميل رفض الاستلام"}, format="json")

    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.status == OrderStatus.RETURNED
    batch.refresh_from_db()
    assert batch.quantity == 10
    cod = order.payments.get(provider="cod")
    assert cod.status == PaymentStatus.CANCELLED
    notes = list(order.status_history.values_list("note", flat=True))
    assert any("العميل رفض الاستلام" in n for n in notes)


def test_came_back_from_out_for_delivery(staff_client, place):
    order = transition_status(place(), OrderStatus.OUT_FOR_DELIVERY)
    assert staff_client.post(_url(order), {}, format="json").status_code == 200
    order.refresh_from_db()
    assert order.status == OrderStatus.RETURNED


def test_came_back_refused_before_shipping(staff_client, place):
    order = place(ship=False)
    response = staff_client.post(_url(order), {}, format="json")
    assert response.status_code == 409
    order.refresh_from_db()
    assert order.status == OrderStatus.CONFIRMED


def test_came_back_cannot_run_twice(staff_client, place, product_with_variant_and_stock):
    order = place(quantity=2)
    assert staff_client.post(_url(order), {}, format="json").status_code == 200
    assert staff_client.post(_url(order), {}, format="json").status_code == 409
    batch = product_with_variant_and_stock["batch"]
    batch.refresh_from_db()
    assert batch.quantity == 10


def test_came_back_gives_the_coupon_use_back(staff_client, place):
    Coupon.objects.create(code="TEN", discount_type=CouponDiscountType.PERCENTAGE, percentage_value=10, is_active=True)
    order = place(coupon_code="TEN")
    assert CouponUsage.objects.filter(order=order).exists()
    staff_client.post(_url(order), {}, format="json")
    assert not CouponUsage.objects.filter(order=order).exists()


def test_came_back_keeps_deposit_and_flags_other_paid_money(staff_client, place):
    order = place()
    deposit = Payment.objects.create(
        order=order, provider="vodafone_cash", method="mobile_wallet", amount=order.grand_total, status=PaymentStatus.CAPTURED, metadata={"role": "deposit"},
    )
    paid = Payment.objects.create(
        order=order, provider="instapay", method="instapay", amount=order.grand_total, status=PaymentStatus.CAPTURED, metadata={},
    )
    staff_client.post(_url(order), {}, format="json")
    deposit.refresh_from_db()
    paid.refresh_from_db()
    assert not deposit.metadata.get("needs_refund")
    assert paid.metadata.get("needs_refund") is True


def test_came_back_counts_shipping_as_a_loss(staff_client, place):
    from apps.accounting.services import order_figures

    order = place()
    staff_client.post(_url(order), {}, format="json")
    order.refresh_from_db()
    figures = order_figures(order)
    assert figures["courier_cash"] == 0
    assert figures["courier_net"] < 0


def test_came_back_is_staff_only(authenticated_client, api_client, place):
    order = place()
    assert api_client.post(_url(order), {}, format="json").status_code == 401
    assert authenticated_client.post(_url(order), {}, format="json").status_code == 403
