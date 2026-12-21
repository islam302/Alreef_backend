"""
Two owner-approved discounts:

- «التاني بخصم 15%»: two jars of the same product AND size, the second 15%
  off (a per-variant buy 1 get 1 at 15%). Never combined with a coupon — a
  WELCOME or reorder code replaces it. The free-shipping promotion still
  applies next to it.
- The reorder code RE-<NAME>-<3 digits>: 90 off an order of 500+, one use,
  14 days, made by staff from the dashboard.
"""
import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone
from djmoney.money import Money

from apps.carts.models import Cart, CartItem
from apps.catalog.models import Product, ProductStatus, ProductType, ProductVariant
from apps.checkout.services import calculate_totals
from apps.coupons.models import Coupon
from apps.coupons.reorder import create_reorder_coupon, latin_first_name
from apps.promotions.models import Promotion, PromotionType
from apps.promotions.services import FREE_SHIPPING_KEY, compute_promotions_for_items

pytestmark = pytest.mark.django_db

EGP = "EGP"
REORDER_URL = "/api/v1/admin-api/coupons/reorder/"


def _product(category, slug, kilo, half):
    product = Product.objects.create(
        name_en=slug, name_ar=slug, slug=slug, sku=slug.upper(), category=category,
        product_type=ProductType.VARIABLE, status=ProductStatus.ACTIVE, published=True, price=Decimal(half),
    )
    one_kg = ProductVariant.objects.create(
        product=product, sku=f"{slug.upper()}-1000G", name_suffix="1 كيلو", price=Decimal(kilo), is_active=True,
    )
    half_kg = ProductVariant.objects.create(
        product=product, sku=f"{slug.upper()}-500G", name_suffix="نص كيلو", price=Decimal(half), is_active=True,
        is_default=True,
    )
    return product, one_kg, half_kg


@pytest.fixture
def jars(category):
    wax, wax_kg, wax_half = _product(category, "shma-asl-tbyay", "405.00", "215.00")
    makhtoum, makhtoum_kg, _ = _product(category, "palestinian-makhtoum", "705.00", "375.00")
    clover, clover_kg, _ = _product(category, "asl-nwara-albrsym", "285.00", "155.00")
    promotion = Promotion.objects.create(
        key="second-jar-15", name="التاني بخصم 15%", promotion_type=PromotionType.BUY_X_GET_Y,
        buy_quantity=1, get_quantity=1, get_discount_percent=Decimal("15"), per_variant=True,
        combinable_with_coupons=False, stackable=True, is_active=True,
    )
    promotion.products.add(wax, makhtoum, clover)
    return {
        "promotion": promotion, "wax": wax, "wax_kg": wax_kg, "wax_half": wax_half,
        "makhtoum_kg": makhtoum_kg, "clover_kg": clover_kg,
    }


def _cart(*lines, user=None):
    cart = Cart.objects.create(currency=EGP, user=user)
    for variant, quantity in lines:
        CartItem.objects.create(
            cart=cart, variant=variant, quantity=quantity, unit_price_snapshot=variant.price,
        )
    return cart


def _discount(cart, coupon_code=""):
    items = list(cart.items.select_related("variant__product"))
    total, applied, _ = compute_promotions_for_items(items, EGP, coupon_code=coupon_code)
    return total.amount, applied


# --------------------------------------------------------------------------
# «التاني بخصم 15%»
# --------------------------------------------------------------------------


def test_two_wax_1kg_second_is_15_percent_off(jars):
    total, applied = _discount(_cart((jars["wax_kg"], 2)))
    assert total == Decimal("60.75")  # 15% of 405
    assert [a["promotion"].key for a in applied] == ["second-jar-15"]


def test_two_makhtoum_1kg_takes_15_percent_of_one_unit(jars):
    total, _ = _discount(_cart((jars["makhtoum_kg"], 2)))
    assert total == Decimal("105.75")  # 15% of 705


def test_wax_1kg_plus_wax_half_kg_is_not_a_pair(jars):
    total, applied = _discount(_cart((jars["wax_kg"], 1), (jars["wax_half"], 1)))
    assert total == 0 and applied == []


def test_wax_plus_clover_is_not_a_pair(jars):
    total, applied = _discount(_cart((jars["wax_kg"], 1), (jars["clover_kg"], 1)))
    assert total == 0 and applied == []


def test_three_of_the_same_discount_one(jars):
    total, _ = _discount(_cart((jars["wax_kg"], 3)))
    assert total == Decimal("60.75")


def test_four_of_the_same_discount_two(jars):
    total, _ = _discount(_cart((jars["wax_kg"], 4)))
    assert total == Decimal("121.50")


def test_each_size_pairs_on_its_own(jars):
    # 2 × 1 kg and 2 × ½ kg: one pair each, each at its own price.
    total, _ = _discount(_cart((jars["wax_kg"], 2), (jars["wax_half"], 2)))
    assert total == Decimal("60.75") + Decimal("32.25")


def test_pooled_mode_is_unchanged_when_per_variant_is_off(jars):
    jars["promotion"].per_variant = False
    jars["promotion"].save()
    total, _ = _discount(_cart((jars["wax_kg"], 1), (jars["clover_kg"], 1)))
    assert total == Decimal("42.75")  # the old behaviour: 15% of the cheaper unit, 285


def test_any_coupon_code_switches_it_off(jars):
    cart = _cart((jars["wax_kg"], 2))
    for code in ("WELCOME-ABCD2345", "WELCOME10", "RE-AHMED-482"):
        total, applied = _discount(cart, coupon_code=code)
        assert total == 0 and applied == [], code


def test_a_combinable_promotion_still_applies_with_a_coupon(jars):
    jars["promotion"].combinable_with_coupons = True
    jars["promotion"].save()
    total, _ = _discount(_cart((jars["wax_kg"], 2)), coupon_code="WELCOME10")
    assert total == Decimal("60.75")


def _free_shipping_for(product):
    promotion = Promotion.objects.create(
        key=FREE_SHIPPING_KEY, name="شحن مجاني", promotion_type=PromotionType.FREE_SHIPPING,
        stackable=True, is_active=True,
    )
    promotion.products.add(product)
    return promotion


def _totals(cart, user, address, shipping_setup, coupon_code=""):
    return calculate_totals(
        cart=cart, address=address, shipping_method_id=shipping_setup["method"].id,
        payment_method="cod", coupon_code=coupon_code, user=user,
    )


def test_checkout_gives_second_jar_and_free_shipping_together(jars, user, address, shipping_setup):
    _free_shipping_for(jars["wax"])
    totals = _totals(_cart((jars["wax_kg"], 2), user=user), user, address, shipping_setup)

    assert totals.promotion_discount.amount == Decimal("60.75")
    assert totals.free_shipping is True
    assert totals.shipping_total.amount == 0
    assert {a["promotion"].key for a in totals.applied_promotions} == {"second-jar-15", FREE_SHIPPING_KEY}


def test_checkout_with_welcome_gets_the_10_percent_not_the_second_jar(jars, user, address, shipping_setup):
    _free_shipping_for(jars["wax"])
    Coupon.objects.create(
        code="WELCOME-ABCD2345", discount_type="percentage", percentage_value=Decimal("10"),
        owner=user, usage_limit=1, per_user_limit=1, welcome_nonce="abc123",
    )
    totals = _totals(_cart((jars["wax_kg"], 2), user=user), user, address, shipping_setup, "WELCOME-ABCD2345")

    assert totals.coupon_discount.amount == Decimal("81.00")  # 10% of 810
    assert totals.promotion_discount.amount == 0
    assert [a["promotion"].key for a in totals.applied_promotions] == [FREE_SHIPPING_KEY]
    assert totals.free_shipping is True  # free shipping keeps working


def test_checkout_with_a_reorder_code_gets_the_90_not_the_second_jar(jars, user, address, shipping_setup):
    coupon = create_reorder_coupon(name="أحمد سامي", order_number="ELR-1")
    totals = _totals(_cart((jars["wax_kg"], 2), user=user), user, address, shipping_setup, coupon.code)

    assert totals.coupon_discount.amount == Decimal("90.00")
    assert totals.promotion_discount.amount == 0
    assert totals.applied_promotions == []


def test_setup_command_creates_and_updates_one_promotion(category):
    from apps.categories.models import Category

    _product(category, "asl-nwara-albrsym", "285.00", "155.00")
    _product(category, "royal-honey", "900.00", "625.00")
    offers = Category.objects.create(name_en="Offers", name_ar="العروض", slug="offers", is_active=False)
    _, _, _ = _product(offers, "try-alreef-offer", "510.00", "399.00")

    call_command("setup_second_jar_promotion", slugs="asl-nwara-albrsym,royal-honey,try-alreef-offer,missing")
    call_command("setup_second_jar_promotion", slugs="asl-nwara-albrsym")

    promotion = Promotion.objects.get(key="second-jar-15")
    assert Promotion.objects.filter(key="second-jar-15").count() == 1
    assert sorted(promotion.products.values_list("slug", flat=True)) == ["asl-nwara-albrsym"]
    assert promotion.per_variant and promotion.stackable and promotion.is_active
    assert promotion.combinable_with_coupons is False
    assert (promotion.buy_quantity, promotion.get_quantity, promotion.get_discount_percent) == (1, 1, Decimal("15"))


def test_promotions_api_exposes_the_new_flags(api_client, jars):
    row = next(p for p in api_client.get("/api/v1/promotions/").json()["data"] if p["name"] == "التاني بخصم 15%")
    assert row["per_variant"] is True and row["combinable_with_coupons"] is False


# --------------------------------------------------------------------------
# Reorder code
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name, expected", [
    ("أحمد سامي", "AHMED"), ("محمد", "MOHAMED"), ("Sara Ali", "SARA"), ("عبد الله", "ABDALLAH"),
    ("", "ALREEF"), ("01001234567", "ALREEF"), ("Christopher", "CHRISTOP"),
])
def test_first_name_is_latin_uppercase_max_8(name, expected):
    assert latin_first_name(name) == expected


def test_staff_creates_a_reorder_code_with_the_rules(staff_client):
    before = timezone.now()
    response = staff_client.post(REORDER_URL, {"name": "أحمد سامي"}, format="json")

    assert response.status_code == 201, response.content
    data = response.json()["data"]
    assert re.fullmatch(r"RE-AHMED-\d{3}", data["code"])
    coupon = Coupon.objects.get(code=data["code"])
    assert coupon.discount_type == "fixed_amount"
    assert coupon.fixed_amount_value.amount == Decimal("90.00")
    assert coupon.minimum_order_amount.amount == Decimal("500.00")
    assert coupon.usage_limit == 1 and coupon.per_user_limit == 1
    assert coupon.owner_id is None and coupon.is_active
    assert coupon.description.startswith("Reorder perk for أحمد سامي")
    expiry = coupon.expiration_date - before
    assert timedelta(days=14) - timedelta(minutes=1) < expiry <= timedelta(days=14, minutes=1)


def test_reorder_code_from_an_order_takes_its_name_and_product(staff_client, delivered_order):
    order = delivered_order
    response = staff_client.post(REORDER_URL, {"order_number": order.order_number}, format="json")

    assert response.status_code == 201, response.content
    data = response.json()["data"]
    assert data["order_number"] == order.order_number
    assert data["product_slug"] == "sidr-honey"
    assert order.order_number in Coupon.objects.get(code=data["code"]).description


def test_reorder_code_never_carries_the_phone(staff_client):
    data = staff_client.post(REORDER_URL, {"name": "+201001234567"}, format="json").json()["data"]
    assert re.fullmatch(r"RE-ALREEF-\d{3}", data["code"])


def test_reorder_codes_are_unique(staff_client):
    codes = {staff_client.post(REORDER_URL, {"name": "Omar"}, format="json").json()["data"]["code"] for _ in range(15)}
    assert len(codes) == 15


def test_non_staff_cannot_create_a_reorder_code(authenticated_client, api_client):
    assert authenticated_client.post(REORDER_URL, {"name": "Omar"}, format="json").status_code == 403
    assert api_client.post(REORDER_URL, {"name": "Omar"}, format="json").status_code in (401, 403)
    assert not Coupon.objects.filter(code__startswith="RE-").exists()


def test_unknown_order_is_404(staff_client):
    assert staff_client.post(REORDER_URL, {"order_number": "NOPE-1"}, format="json").status_code == 404
