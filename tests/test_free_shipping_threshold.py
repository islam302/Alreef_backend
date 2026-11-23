"""
"Free delivery over N EGP": the storefront advertises it from the site bundle
and draws an "X EGP away" bar from the checkout summary. Both must say exactly
what the shipping service will charge, or the bar promises something the order
then does not honour.
"""
from decimal import Decimal

import pytest
from djmoney.money import Money
from rest_framework.test import APIClient

from apps.coupons.models import Coupon, CouponDiscountType
from apps.payments.config import cod_limits
from apps.shipping.models import Governorate, RateCalculationType, ShippingMethod, ShippingRate, ShippingZone

pytestmark = pytest.mark.django_db

SITE_URL = "/api/v1/content/site/"
SUMMARY_URL = "/api/v1/checkout/summary/"
CART_ITEMS_URL = "/api/v1/cart/items/"


def _site_threshold():
    response = APIClient().get(SITE_URL)
    assert response.status_code == 200, response.content
    return response.json()["data"]["settings"]["free_shipping_threshold"]


def _set_threshold(rate, amount):
    rate.free_shipping_threshold = None if amount is None else Money(Decimal(amount), "EGP")
    rate.save()


@pytest.fixture
def two_zones(shipping_setup):
    """Cairo (from shipping_setup) plus a second zone, each with its own rate."""
    giza = Governorate.objects.create(code="giza", name_en="Giza", name_ar="الجيزة", is_active=True)
    zone = ShippingZone.objects.create(name="Giza", is_active=True)
    zone.governorates.add(giza)
    rate = ShippingRate.objects.create(
        zone=zone, method=shipping_setup["method"], calculation_type=RateCalculationType.FLAT,
        base_price=Decimal("50.00"), is_active=True,
    )
    _set_threshold(shipping_setup["rate"], "1000")
    _set_threshold(rate, "1000")
    return {"cairo": shipping_setup["rate"], "giza": rate, "giza_zone": zone, "giza_gov": giza}


# ---------------------------------------------------------------------------
# Site bundle: settings.free_shipping_threshold
# ---------------------------------------------------------------------------


def test_uniform_threshold_is_advertised(two_zones):
    assert _site_threshold() == "1000.00"


def test_mixed_thresholds_advertise_nothing(two_zones):
    _set_threshold(two_zones["giza"], "1500")
    assert _site_threshold() is None


def test_one_rate_without_a_threshold_advertises_nothing(two_zones):
    _set_threshold(two_zones["giza"], None)
    assert _site_threshold() is None


def test_a_zero_threshold_is_no_threshold(two_zones):
    # The shipping service ignores a 0 threshold, so it must not be advertised.
    _set_threshold(two_zones["cairo"], "0")
    _set_threshold(two_zones["giza"], "0")
    assert _site_threshold() is None


def test_no_rates_advertise_nothing(db):
    assert _site_threshold() is None


@pytest.mark.parametrize("switch_off", ["rate", "zone", "method", "governorate"])
def test_rates_customers_cannot_pick_are_ignored(two_zones, switch_off):
    _set_threshold(two_zones["giza"], None)
    assert _site_threshold() is None

    target = {
        "rate": two_zones["giza"],
        "zone": two_zones["giza_zone"],
        "method": None,
        "governorate": two_zones["giza_gov"],
    }[switch_off]
    if switch_off == "method":
        # A method of its own, so switching it off leaves Cairo's rate alone.
        method = ShippingMethod.objects.create(name="Express", method_type="express", is_active=True, sort_order=2)
        two_zones["giza"].method = method
        two_zones["giza"].save()
        target = method
    target.is_active = False
    target.save()

    assert _site_threshold() == "1000.00"


def test_a_zone_with_no_governorate_is_ignored(two_zones):
    _set_threshold(two_zones["giza"], None)
    two_zones["giza_zone"].governorates.clear()
    assert _site_threshold() == "1000.00"


def test_a_free_type_rate_does_not_break_the_promise(two_zones):
    # Always free, so "free over 1000" is true there too.
    two_zones["giza"].calculation_type = RateCalculationType.FREE
    two_zones["giza"].free_shipping_threshold = None
    two_zones["giza"].save()
    assert _site_threshold() == "1000.00"


def test_the_bundle_follows_a_rate_change_immediately(two_zones):
    # The bundle is not cached server-side; a change shows on the next read.
    assert _site_threshold() == "1000.00"
    _set_threshold(two_zones["cairo"], "2500")
    _set_threshold(two_zones["giza"], "2500")
    assert _site_threshold() == "2500.00"
    two_zones["giza"].delete()
    _set_threshold(two_zones["cairo"], "800")
    assert _site_threshold() == "800.00"


def test_the_bundle_follows_the_admin_set_rate_action(two_zones, staff_client):
    response = staff_client.post(
        f"/api/v1/admin-api/shipping/governorates/{two_zones['giza_gov'].id}/rate/",
        {"method": two_zones["giza"].method_id, "base_price": "50", "free_shipping_threshold": "1500"},
        format="json",
    )
    assert response.status_code == 200, response.content
    assert _site_threshold() is None


def test_the_bundle_threshold_is_one_query(two_zones, django_assert_max_num_queries):
    from apps.shipping.services import uniform_free_shipping_threshold

    with django_assert_max_num_queries(1):
        assert uniform_free_shipping_threshold() == Money(Decimal("1000.00"), "EGP")


# ---------------------------------------------------------------------------
# Checkout summary: free_shipping_threshold / free_shipping_remaining
# ---------------------------------------------------------------------------


def _summary(variant, governorate, method, *, quantity, payment="cod", coupon_code=""):
    client = APIClient()
    added = client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": quantity}, format="json")
    assert added.status_code == 200, added.content
    body = {"governorate": governorate.id, "shipping_method_id": method.id, "payment_method": payment}
    if coupon_code:
        body["coupon_code"] = coupon_code
    response = client.post(SUMMARY_URL, body, format="json")
    assert response.status_code == 200, response.content
    return response.json()["data"]


@pytest.fixture
def honey(product_with_variant_and_stock):
    return product_with_variant_and_stock["variant"]  # 250.00 EGP


def test_an_order_exactly_at_the_threshold_ships_free(honey, governorate, shipping_setup):
    _set_threshold(shipping_setup["rate"], "1000")
    data = _summary(honey, governorate, shipping_setup["method"], quantity=4, payment="cod")  # 1000.00

    assert data["shipping_total"] == "0.00"
    assert data["free_shipping_threshold"] == "1000.00"
    assert data["free_shipping_remaining"] == "0.00"
    # The COD fee is still charged on a free-delivery order.
    fee = Decimal(cod_limits()[0]).quantize(Decimal("0.01"))
    assert Decimal(data["cod_fee"]) == fee
    assert Decimal(data["grand_total"]) == Decimal("1000.00") + Decimal(data["tax_total"]) + fee


def test_one_piastre_below_the_threshold_pays_for_delivery(honey, governorate, shipping_setup):
    _set_threshold(shipping_setup["rate"], "1000.01")
    data = _summary(honey, governorate, shipping_setup["method"], quantity=4)  # 1000.00

    assert data["shipping_total"] == "30.00"
    assert data["free_shipping_threshold"] == "1000.01"
    assert data["free_shipping_remaining"] == "0.01"


def test_remaining_is_measured_on_the_subtotal_before_discounts(honey, governorate, shipping_setup):
    # A coupon takes the payable amount under the threshold; delivery stays
    # free because the threshold is compared to the gross cart subtotal.
    _set_threshold(shipping_setup["rate"], "1000")
    Coupon.objects.create(
        code="HUNDREDOFF", discount_type=CouponDiscountType.FIXED_AMOUNT, fixed_amount_value=Decimal("100.00"),
        is_active=True,
    )
    data = _summary(honey, governorate, shipping_setup["method"], quantity=4, coupon_code="HUNDREDOFF")

    assert data["subtotal"] == "1000.00"
    assert data["coupon_discount"] == "100.00"
    assert data["shipping_total"] == "0.00"
    assert data["free_shipping_remaining"] == "0.00"


def test_remaining_below_the_threshold(honey, governorate, shipping_setup):
    _set_threshold(shipping_setup["rate"], "1000")
    data = _summary(honey, governorate, shipping_setup["method"], quantity=1)  # 250.00

    assert data["shipping_total"] == "30.00"
    assert data["free_shipping_remaining"] == "750.00"


def test_no_threshold_on_the_chosen_rate_gives_nulls(honey, governorate, shipping_setup):
    data = _summary(honey, governorate, shipping_setup["method"], quantity=1)

    assert data["free_shipping_threshold"] is None
    assert data["free_shipping_remaining"] is None


def test_a_free_shipping_coupon_reports_nothing_left(honey, governorate, shipping_setup):
    _set_threshold(shipping_setup["rate"], "1000")
    Coupon.objects.create(code="SHIPFREE", discount_type=CouponDiscountType.FREE_SHIPPING, is_active=True)
    data = _summary(honey, governorate, shipping_setup["method"], quantity=1, coupon_code="SHIPFREE")

    assert data["shipping_total"] == "0.00"
    assert data["free_shipping"] is True
    assert data["free_shipping_remaining"] == "0.00"
