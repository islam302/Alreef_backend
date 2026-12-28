"""Staff editing an order before it ships: lines, stock, totals, payment, customer and address."""

import datetime
import uuid
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.catalog.models import ProductVariant
from apps.inventory.models import Batch
from apps.inventory.services import get_or_create_item
from apps.orders.models import Order, OrderStatus, OrderStatusHistory
from apps.orders.services import cancel_order, transition_status
from apps.payments.models import Payment
from apps.shipping.models import Governorate, RateCalculationType, ShippingRate, ShippingZone

pytestmark = pytest.mark.django_db


def _place(client, variant, address, shipping_setup, quantity=1):
    client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": quantity}, format="json")
    response = client.post(
        "/api/v1/checkout/",
        {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


def _edit(staff_client, order, body):
    return staff_client.post(f"/api/v1/admin-api/orders/{order.order_number}/edit/", body, format="json")


def _shelf(variant) -> int:
    return sum(Batch.objects.filter(item__variant=variant).values_list("quantity", flat=True))


@pytest.fixture
def second_variant(product_with_variant_and_stock):
    """A second size of the same product, 20 units, priced 400."""
    product = product_with_variant_and_stock["product"]
    variant = ProductVariant.objects.create(
        product=product, sku="HONEY-SIDR-001-1KG", name_suffix="1kg", price=Decimal("400.00"),
        is_active=True, cost_price=Decimal("150.00"),
    )
    item = get_or_create_item(variant)
    Batch.objects.create(
        item=item, batch_number="BATCH-1KG", quantity=20, initial_quantity=20,
        expiration_date=timezone.localdate() + datetime.timedelta(days=365), is_active=True,
    )
    return variant


@pytest.fixture
def order(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    """A confirmed COD order: 2 × the 250 jar, 30 delivery."""
    return _place(authenticated_client, product_with_variant_and_stock["variant"], address, shipping_setup, quantity=2)


def test_change_quantity_moves_stock_total_and_courier_amount(staff_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    assert order.status == OrderStatus.CONFIRMED
    assert _shelf(variant) == 8  # confirmed: taken off the shelf

    response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 3}]})
    assert response.status_code == 200, response.content
    body = response.json()["data"]
    assert body["before"]["subtotal"] == "500.00" and body["after"]["subtotal"] == "750.00"

    order.refresh_from_db()
    assert order.items.get().quantity == 3
    assert order.subtotal.amount == Decimal("750.00")
    assert order.grand_total.amount == Decimal("750.00") + order.shipping_total.amount + order.cod_fee.amount + order.tax_total.amount
    assert _shelf(variant) == 7
    cod = Payment.objects.get(order=order, provider="cod")
    assert cod.amount == order.grand_total
    assert OrderStatusHistory.objects.filter(order=order, note__startswith="اتعدّل الطلب").exists()


def test_lowering_then_cancelling_never_restocks_twice(staff_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 1}]})
    assert _shelf(variant) == 9
    order.refresh_from_db()
    cancel_order(order, reason="test")
    assert _shelf(variant) == 10  # back to where it started, not 11


def test_swap_a_size_keeps_old_prices_and_prices_new_lines_today(
    staff_client, order, product_with_variant_and_stock, second_variant,
):
    small = product_with_variant_and_stock["variant"]
    small.price = Decimal("999.00")  # a price change after the order was placed
    small.save()

    response = _edit(staff_client, order, {"items": [
        {"variant_id": small.id, "quantity": 1}, {"variant_id": second_variant.id, "quantity": 1},
    ]})
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    lines = {i.variant_id: i for i in order.items.all()}
    assert lines[small.id].unit_price.amount == Decimal("250.00")
    assert lines[second_variant.id].unit_price.amount == Decimal("400.00")
    assert lines[second_variant.id].unit_cost == Decimal("150.00")
    assert order.subtotal.amount == Decimal("650.00")
    assert _shelf(small) == 9 and _shelf(second_variant) == 19

    # Remove the small jar entirely.
    _edit(staff_client, order, {"items": [{"variant_id": second_variant.id, "quantity": 2}]})
    order.refresh_from_db()
    assert list(order.items.values_list("variant_id", flat=True)) == [second_variant.id]
    assert _shelf(small) == 10 and _shelf(second_variant) == 18


def test_crossing_the_free_delivery_threshold(staff_client, order, product_with_variant_and_stock, shipping_setup):
    rate = shipping_setup["rate"]
    rate.free_shipping_threshold = Decimal("1000.00")
    rate.save()
    variant = product_with_variant_and_stock["variant"]
    _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 4}]})
    order.refresh_from_db()
    assert order.subtotal.amount == Decimal("1000.00")
    assert order.shipping_total.amount == Decimal("0.00")


def test_not_enough_stock_changes_nothing(staff_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 50}]})
    assert response.status_code == 409
    # Staff see which item and how many are left, in Arabic.
    message = response.json()["message"]
    assert "المخزون مش مكفّي" in message and "المطلوب 50" in message
    order.refresh_from_db()
    assert order.items.get().quantity == 2 and _shelf(variant) == 8


def test_preview_saves_nothing(staff_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 5}], "preview": True})
    assert response.status_code == 200
    assert response.json()["data"]["after"]["subtotal"] == "1250.00"
    assert "order" not in response.json()["data"]
    order.refresh_from_db()
    assert order.items.get().quantity == 2 and order.subtotal.amount == Decimal("500.00") and _shelf(variant) == 8
    assert not OrderStatusHistory.objects.filter(order=order, note__startswith="اتعدّل").exists()


def test_shipped_orders_cannot_be_edited(staff_client, order, product_with_variant_and_stock):
    for status in (OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.SHIPPED):
        order = transition_status(order, status)
    variant = product_with_variant_and_stock["variant"]
    response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 1}]})
    assert response.status_code == 409


def test_packed_orders_can_still_be_edited(staff_client, order, product_with_variant_and_stock):
    for status in (OrderStatus.PROCESSING, OrderStatus.PACKED):
        order = transition_status(order, status)
    variant = product_with_variant_and_stock["variant"]
    assert _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 1}]}).status_code == 200


def test_prepaid_orders_keep_their_lines_but_can_fix_the_address(staff_client, order, product_with_variant_and_stock):
    Order.objects.filter(pk=order.pk).update(payment_method="card")
    variant = product_with_variant_and_stock["variant"]
    assert _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 1}]}).status_code == 409
    response = _edit(staff_client, order, {"address": {"street": "شارع الجيش", "building": "12"}})
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.shipping_address_snapshot["street"] == "شارع الجيش"
    assert order.shipping_address_snapshot["building"] == "12"


def test_customer_name_and_phone(staff_client, order):
    response = _edit(staff_client, order, {"customer": {"name": "منى أحمد", "phone": "01011112222"}})
    assert response.status_code == 200
    order.refresh_from_db()
    assert order.customer_name == "منى أحمد" and order.customer_phone == "01011112222"
    assert order.shipping_address_snapshot["full_name"] == "منى أحمد"
    assert order.shipping_address_snapshot["phone"] == "01011112222"


def test_moving_governorate_reprices_delivery(staff_client, order, shipping_setup):
    giza = Governorate.objects.create(code="giza", name_en="Giza", name_ar="الجيزة", is_active=True)
    zone = ShippingZone.objects.create(name="Giza", is_active=True)
    zone.governorates.add(giza)
    ShippingRate.objects.create(
        zone=zone, method=shipping_setup["method"], calculation_type=RateCalculationType.FLAT,
        base_price=Decimal("60.00"), is_active=True,
    )
    response = _edit(staff_client, order, {"address": {"governorate_id": giza.id}})
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.shipping_address_snapshot["governorate"] == "الجيزة"
    assert order.shipping_total.amount == Decimal("60.00")
    assert Payment.objects.get(order=order, provider="cod").amount == order.grand_total


def test_nothing_changed_and_bad_input(staff_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    unchanged = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 2}]})
    assert unchanged.status_code == 400 and unchanged.json()["message"] == "مفيش حاجة اتغيّرت."
    assert _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": 0}]}).status_code == 400
    assert _edit(staff_client, order, {"items": [{"variant_id": 999999, "quantity": 1}]}).status_code == 404
    assert _edit(staff_client, order, {"address": {"governorate_id": 999999}}).status_code == 400


def test_a_withdrawn_size_cannot_be_added(staff_client, order, second_variant):
    second_variant.is_active = False
    second_variant.save()
    response = _edit(staff_client, order, {"items": [{"variant_id": second_variant.id, "quantity": 1}]})
    assert response.status_code == 404


def test_edit_options_list_sizes_on_sale(staff_client, product_with_variant_and_stock, second_variant):
    data = staff_client.get("/api/v1/admin-api/orders/edit-options/").json()["data"]["variants"]
    ids = {row["variant_id"]: row for row in data}
    assert ids[second_variant.id]["price"] == "400.00" and ids[second_variant.id]["available"] == 20


def test_customers_cannot_edit_orders(authenticated_client, order, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    response = authenticated_client.post(
        f"/api/v1/admin-api/orders/{order.order_number}/edit/",
        {"items": [{"variant_id": variant.id, "quantity": 9}]}, format="json",
    )
    assert response.status_code in (401, 403)
    assert authenticated_client.get("/api/v1/admin-api/orders/edit-options/").status_code in (401, 403)


def test_coupon_is_recomputed(authenticated_client, staff_client, product_with_variant_and_stock, address, shipping_setup):
    from apps.coupons.models import Coupon, CouponUsage

    Coupon.objects.create(
        code="TEN", discount_type="percentage", percentage_value=Decimal("10"), is_active=True,
        start_date=timezone.now() - datetime.timedelta(days=1),
    )
    variant = product_with_variant_and_stock["variant"]
    authenticated_client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": 2}, format="json")
    response = authenticated_client.post(
        "/api/v1/checkout/",
        {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod", "coupon_code": "TEN"},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert response.status_code == 201, response.content
    placed = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])
    assert placed.coupon_discount.amount == Decimal("50.00")

    _edit(staff_client, placed, {"items": [{"variant_id": variant.id, "quantity": 4}]})
    placed.refresh_from_db()
    assert placed.coupon_discount.amount == Decimal("100.00")
    assert CouponUsage.objects.get(order=placed).discount_amount.amount == Decimal("100.00")


def test_cod_with_a_deposit(staff_client, product_with_variant_and_stock, governorate, shipping_setup, settings):
    """A pending COD order waiting for its 100 deposit: the courier's share follows the new total."""
    from tests.test_cod_deposit import _cod_order, deposit_on  # noqa: F401
    from tests.test_cod_deposit import _providers, WALLET
    from tests.conftest import INSTAPAY_TEST_CONFIG

    settings.PAYMENT_PROVIDERS = _providers(VODAFONE_CASH=WALLET, INSTAPAY=INSTAPAY_TEST_CONFIG)
    settings.FRONTEND_URL = "https://shop.example.test"
    order, _data, _client = _cod_order(product_with_variant_and_stock, governorate, shipping_setup)
    assert order.status == OrderStatus.PENDING
    variant = product_with_variant_and_stock["variant"]
    quantity = order.items.get().quantity

    response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": quantity + 1}]})
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    deposit = Payment.objects.get(order=order, metadata__role="deposit")
    cod = Payment.objects.get(order=order, provider="cod")
    assert deposit.amount.amount == Decimal("100.00")
    assert cod.amount == order.grand_total - deposit.amount
    assert deposit.metadata["due_on_delivery"] == str(cod.amount.amount)
    # Pending: the extra jar is held, not yet taken off the shelf.
    assert _shelf(variant) == 10


def test_cash_fee_follows_the_new_total(staff_client, order, product_with_variant_and_stock, settings):
    """
    ORD-20261227-00035: two jars became one, and the buyer still owed the fee of
    two. The fee is 2% of what the courier collects, never under 5.
    """
    settings.PAYMENT_PROVIDERS = {
        **settings.PAYMENT_PROVIDERS,
        "COD": {**settings.PAYMENT_PROVIDERS.get("COD", {}), "FEE_AMOUNT": "5", "FEE_PERCENT": "2"},
    }
    variant = product_with_variant_and_stock["variant"]
    for quantity in (3, 1):
        response = _edit(staff_client, order, {"items": [{"variant_id": variant.id, "quantity": quantity}]})
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        payable = order.subtotal.amount + order.shipping_total.amount + order.tax_total.amount
        fee = max(Decimal("5"), (payable * 2 / 100).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
        assert order.cod_fee.amount == fee
        assert order.grand_total.amount == payable + fee
        assert response.json()["data"]["after"]["cod_fee"] == f"{fee:.2f}"
        assert Payment.objects.get(order=order, provider="cod").amount == order.grand_total
