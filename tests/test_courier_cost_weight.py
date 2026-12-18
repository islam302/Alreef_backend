"""The courier's cost per order grows with the parcel's weight past the free kg."""

import uuid
from decimal import Decimal

import pytest

from apps.accounting.models import AccountingSettings, courier_cost_for_weight
from apps.orders.models import Order

SETTINGS = "/api/v1/admin-api/accounting/settings/"


@pytest.mark.parametrize(
    ("weight", "expected"),
    [
        (None, "85.00"),
        ("0", "85.00"),
        ("0.8", "85.00"),
        ("1.0", "85.00"),
        ("1.001", "90.00"),
        ("1.2", "90.00"),
        ("2.0", "90.00"),
        ("2.5", "95.00"),
        ("3.0", "95.00"),
        ("10", "130.00"),
    ],
)
def test_every_started_kg_past_the_free_one_costs_extra(weight, expected):
    cost = courier_cost_for_weight(weight, base=Decimal("85.00"), free_kg=Decimal("1.000"), extra_per_kg=Decimal("5.00"))
    assert cost == Decimal(expected)


def test_no_extra_charge_when_the_extra_rate_is_zero():
    assert courier_cost_for_weight("7.5", base=Decimal("85"), free_kg=Decimal("1"), extra_per_kg=Decimal("0")) == Decimal("85")


def test_free_weight_is_configurable():
    assert courier_cost_for_weight("2.5", base=Decimal("85"), free_kg=Decimal("2"), extra_per_kg=Decimal("10")) == Decimal("95.00")
    assert courier_cost_for_weight("2.5", base=Decimal("85"), free_kg=Decimal("0"), extra_per_kg=Decimal("5")) == Decimal("100.00")


@pytest.mark.django_db
def test_settings_defaults_and_method():
    settings = AccountingSettings.load()
    assert settings.weight_free_kg == Decimal("1.000")
    assert settings.weight_extra_kg_cost == Decimal("5.00")
    assert settings.courier_cost_for_weight(Decimal("2.5")) == Decimal("95.00")


@pytest.mark.django_db
def test_settings_api_exposes_and_updates_the_weight_fields(staff_client):
    data = staff_client.get(SETTINGS).json()["data"]
    assert data["weight_free_kg"] == "1.000"
    assert data["weight_extra_kg_cost"] == "5.00"

    response = staff_client.patch(SETTINGS, {"weight_free_kg": "2", "weight_extra_kg_cost": "7.5"}, format="json")
    assert response.status_code == 200, response.content
    settings = AccountingSettings.load()
    assert settings.weight_free_kg == Decimal("2.000")
    assert settings.weight_extra_kg_cost == Decimal("7.50")

    assert staff_client.patch(SETTINGS, {"weight_free_kg": "-1"}, format="json").status_code == 400
    assert staff_client.patch(SETTINGS, {"weight_extra_kg_cost": "-1"}, format="json").status_code == 400


@pytest.mark.django_db
def test_settings_api_is_staff_only(authenticated_client):
    assert authenticated_client.patch(SETTINGS, {"weight_extra_kg_cost": "0"}, format="json").status_code in (401, 403)


def _place(client, variant, address, shipping_setup, quantity):
    client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": quantity}, format="json")
    response = client.post(
        "/api/v1/checkout/",
        {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


@pytest.mark.django_db
@pytest.mark.parametrize(("grams", "quantity", "expected"), [(400, 2, "85.00"), (600, 2, "90.00"), (500, 5, "95.00")])
def test_checkout_snapshots_the_weight_based_courier_cost(
    authenticated_client, product_with_variant_and_stock, address, shipping_setup, grams, quantity, expected,
):
    variant = product_with_variant_and_stock["variant"]
    variant.weight_grams = grams
    variant.save()
    order = _place(authenticated_client, variant, address, shipping_setup, quantity)
    assert order.shipping_cost == Decimal(expected)


@pytest.mark.django_db
def test_checkout_falls_back_to_the_products_weight(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    product = product_with_variant_and_stock["product"]
    variant = product_with_variant_and_stock["variant"]
    variant.weight_grams = None
    variant.save()
    product.weight_grams = 1200
    product.save()
    order = _place(authenticated_client, variant, address, shipping_setup, 1)
    assert order.shipping_cost == Decimal("90.00")
