"""Heavy orders: the base fee covers the first 2 kg, every further 2 kg (or part of it) adds 10."""

import uuid
from decimal import Decimal

import pytest
from djmoney.money import Money

from apps.orders.models import Order
from apps.shipping.services import order_weight_kg, weight_surcharge

pytestmark = pytest.mark.django_db

QUOTES_URL = "/api/v1/shipping/quotes/"


@pytest.fixture
def stepped(shipping_setup):
    rate = shipping_setup["rate"]
    rate.weight_step_kg = Decimal("2")
    rate.weight_step_price = Money("10.00", "EGP")
    rate.save()
    return shipping_setup


@pytest.fixture
def half_kilo(product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    variant.weight_grams = 500
    variant.save(update_fields=["weight_grams"])
    return variant


@pytest.mark.parametrize(
    "weight, extra",
    [
        (None, "0"), ("", "0"), ("abc", "0"), ("-3", "0"), ("NaN", "0"),
        ("0.5", "0"), ("2", "0"), ("2.001", "10"), ("3", "10"), ("4", "10"),
        ("4.5", "20"), ("6", "20"), ("6.5", "30"), ("10", "40"),
    ],
)
def test_surcharge_per_started_step(stepped, weight, extra):
    assert weight_surcharge(stepped["rate"], weight).amount == Decimal(extra)


def test_no_step_set_means_no_surcharge(shipping_setup):
    assert weight_surcharge(shipping_setup["rate"], "9").amount == 0


def test_quote_endpoint_adds_the_steps(api_client, stepped, governorate):
    response = api_client.get(QUOTES_URL, {"governorate": governorate.code, "subtotal": "100", "weight_kg": "5"})
    assert response.status_code == 200
    assert response.json()["data"][0]["price"] == "50.00"  # 30 + 2 steps
    plain = api_client.get(QUOTES_URL, {"governorate": governorate.code, "subtotal": "100"})
    assert plain.json()["data"][0]["price"] == "30.00"


def test_free_delivery_still_wins_over_weight(api_client, stepped, governorate):
    rate = stepped["rate"]
    rate.free_shipping_threshold = Money("1000.00", "EGP")
    rate.save()
    response = api_client.get(QUOTES_URL, {"governorate": governorate.code, "subtotal": "1500", "weight_kg": "9"})
    assert Decimal(response.json()["data"][0]["price"]) == 0


def test_order_weight_falls_back_to_the_product(half_kilo, product_with_variant_and_stock):
    assert order_weight_kg([(half_kilo, 5)]) == Decimal("2.5")
    half_kilo.weight_grams = None
    product = product_with_variant_and_stock["product"]
    product.weight_grams = 1000
    product.save(update_fields=["weight_grams"])
    assert order_weight_kg([(half_kilo, 3)]) == Decimal("3")
    product.weight_grams = None
    assert order_weight_kg([(half_kilo, 3)]) == Decimal("0")


def _place(client, variant, address, setup, quantity):
    client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": quantity}, format="json")
    response = client.post(
        "/api/v1/checkout/",
        {"address_id": address.id, "shipping_method_id": setup["method"].id, "payment_method": "cod"},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


def test_checkout_charges_by_cart_weight(authenticated_client, stepped, half_kilo, address):
    order = _place(authenticated_client, half_kilo, address, stepped, quantity=5)  # 2.5 kg
    assert order.shipping_total.amount == Decimal("40.00")


def test_checkout_light_cart_pays_the_base_fee(authenticated_client, stepped, half_kilo, address):
    order = _place(authenticated_client, half_kilo, address, stepped, quantity=4)  # exactly 2 kg
    assert order.shipping_total.amount == Decimal("30.00")


def test_editing_an_order_reprices_by_weight(authenticated_client, staff_client, stepped, half_kilo, address):
    order = _place(authenticated_client, half_kilo, address, stepped, quantity=2)
    assert order.shipping_total.amount == Decimal("30.00")
    response = staff_client.post(
        f"/api/v1/admin-api/orders/{order.order_number}/edit/",
        {"items": [{"variant_id": half_kilo.id, "quantity": 9}]}, format="json",
    )  # 4.5 kg
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.shipping_total.amount == Decimal("50.00")
