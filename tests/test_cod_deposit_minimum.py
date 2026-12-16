"""
The COD deposit only from 500 EGP of products, and the WhatsApp confirmation
a COD order needs before it ships.
"""
from decimal import Decimal

import pytest

from apps.orders.models import OrderStatus
from apps.orders.services import transition_status
from tests.conftest import INSTAPAY_TEST_CONFIG, payment_providers_with
from tests.test_cod_deposit import WALLET, _cod_order
from tests.test_guest_checkout import _guest_with_cart

pytestmark = pytest.mark.django_db

API = "/api/v1"


@pytest.fixture
def minimum_500(settings):
    cod = {**settings.PAYMENT_PROVIDERS["COD"], "DEPOSIT_AMOUNT": "100.00", "DEPOSIT_MIN_ORDER_AMOUNT": "500.00"}
    settings.PAYMENT_PROVIDERS = payment_providers_with(COD=cod, VODAFONE_CASH=WALLET, INSTAPAY=INSTAPAY_TEST_CONFIG)
    return settings


def _summary(client, governorate, shipping_setup):
    return client.post(
        f"{API}/checkout/summary/",
        {"governorate": governorate.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"},
        format="json",
    ).json()["data"]


def test_methods_announce_the_minimum(api_client, minimum_500):
    cod = next(m for m in api_client.get(f"{API}/payments/methods/").json()["data"] if m["code"] == "cod")
    assert cod["deposit_amount"] == "100.00"
    assert cod["deposit_min_order"] == "500.00"


def test_under_500_pays_everything_at_the_door(minimum_500, product_with_variant_and_stock, governorate, shipping_setup):
    # One jar at 250: under the minimum, even with shipping on top.
    client = _guest_with_cart(product_with_variant_and_stock["variant"])
    totals = _summary(client, governorate, shipping_setup)
    assert totals["deposit_amount"] is None and totals["due_on_delivery"] is None

    order, _data, _ = _cod_order(product_with_variant_and_stock, governorate, shipping_setup)
    assert order.status == OrderStatus.CONFIRMED
    assert list(order.payments.values_list("provider", flat=True)) == ["cod"]


def test_500_and_up_asks_for_the_deposit(minimum_500, product_with_variant_and_stock, governorate, shipping_setup):
    client = _guest_with_cart(product_with_variant_and_stock["variant"], quantity=2)  # 2 × 250 = 500
    totals = _summary(client, governorate, shipping_setup)
    assert totals["deposit_amount"] == "100.00"
    assert Decimal(totals["due_on_delivery"]) == Decimal(totals["grand_total"]) - 100


# --- WhatsApp confirmation before shipping ---------------------------------

def _packed_cod(product_with_variant_and_stock, governorate, shipping_setup):
    order, _data, _ = _cod_order(product_with_variant_and_stock, governorate, shipping_setup)
    for status in (OrderStatus.PROCESSING, OrderStatus.PACKED):
        order = transition_status(order, status)
    return order


def _ship(staff_client, order):
    return staff_client.post(f"{API}/admin-api/orders/{order.order_number}/status/", {"status": "shipped"}, format="json")


def _confirm(staff_client, order, confirmed=True):
    return staff_client.post(
        f"{API}/admin-api/orders/{order.order_number}/whatsapp-confirmed/", {"confirmed": confirmed}, format="json",
    )


def test_cod_order_does_not_ship_unconfirmed(staff_client, product_with_variant_and_stock, governorate, shipping_setup):
    order = _packed_cod(product_with_variant_and_stock, governorate, shipping_setup)
    response = _ship(staff_client, order)
    assert response.status_code == 409
    assert response.json()["errors"]["code"] == "ORDER_NOT_CONFIRMED_BY_CUSTOMER"
    order.refresh_from_db()
    assert order.status == OrderStatus.PACKED


def test_confirmed_cod_order_ships(staff_client, product_with_variant_and_stock, governorate, shipping_setup):
    order = _packed_cod(product_with_variant_and_stock, governorate, shipping_setup)
    response = _confirm(staff_client, order)
    assert response.status_code == 200 and response.json()["data"]["whatsapp_confirmed_at"]
    assert _ship(staff_client, order).status_code == 200
    order.refresh_from_db()
    assert order.status == OrderStatus.SHIPPED


def test_confirmation_can_be_undone(staff_client, product_with_variant_and_stock, governorate, shipping_setup):
    order = _packed_cod(product_with_variant_and_stock, governorate, shipping_setup)
    _confirm(staff_client, order)
    assert _confirm(staff_client, order, confirmed=False).json()["data"]["whatsapp_confirmed_at"] is None
    assert _ship(staff_client, order).status_code == 409


def test_confirm_needs_a_boolean(staff_client, product_with_variant_and_stock, governorate, shipping_setup):
    order = _packed_cod(product_with_variant_and_stock, governorate, shipping_setup)
    assert _confirm(staff_client, order, confirmed="yes").status_code == 400


def test_confirm_is_staff_only(api_client, authenticated_client, product_with_variant_and_stock, governorate, shipping_setup):
    order = _packed_cod(product_with_variant_and_stock, governorate, shipping_setup)
    assert _confirm(api_client, order).status_code == 401
    assert _confirm(authenticated_client, order).status_code == 403
