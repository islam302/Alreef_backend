import datetime
from decimal import Decimal

import pytest
from django.utils import timezone
from djmoney.money import Money

from apps.carts.models import Cart, CartItem
from apps.catalog.models import Product, ProductStatus, ProductType, ProductVariant
from apps.promotions.models import Promotion, PromotionType
from apps.promotions.services import compute_promotions_for_items

pytestmark = pytest.mark.django_db

PROMOTIONS_URL = "/api/v1/promotions/"


def test_list_active_promotions_excludes_future_and_expired(api_client):
    now = timezone.now()
    active = Promotion.objects.create(
        name="Always On", promotion_type=PromotionType.PERCENTAGE, percentage_value=5, is_active=True,
    )
    Promotion.objects.create(
        name="Future Flash Sale", promotion_type=PromotionType.PERCENTAGE, percentage_value=15, is_active=True,
        start_date=now + datetime.timedelta(days=5),
    )
    Promotion.objects.create(
        name="Expired Sale", promotion_type=PromotionType.PERCENTAGE, percentage_value=15, is_active=True,
        end_date=now - datetime.timedelta(days=1),
    )
    Promotion.objects.create(
        name="Disabled", promotion_type=PromotionType.PERCENTAGE, percentage_value=15, is_active=False,
    )

    response = api_client.get(PROMOTIONS_URL)

    assert response.status_code == 200
    names = {p["name"] for p in response.json()["data"]}
    assert names == {"Always On"}


def test_list_active_promotions_includes_currently_running_window(api_client):
    now = timezone.now()
    Promotion.objects.create(
        name="Ramadan Sale", promotion_type=PromotionType.PERCENTAGE, percentage_value=15, is_active=True,
        start_date=now - datetime.timedelta(days=1), end_date=now + datetime.timedelta(days=5),
    )

    response = api_client.get(PROMOTIONS_URL)

    names = {p["name"] for p in response.json()["data"]}
    assert "Ramadan Sale" in names


def _cart_item(cart, variant, quantity, unit_price):
    return CartItem.objects.create(cart=cart, variant=variant, quantity=quantity, unit_price_snapshot=unit_price)


def test_compute_promotions_percentage_scoped_to_category(product_with_variant_and_stock, category):
    variant = product_with_variant_and_stock["variant"]
    cart = Cart.objects.create(currency="EGP")
    item = _cart_item(cart, variant, quantity=2, unit_price=Money("250.00", "EGP"))  # line_total = 500.00

    promotion = Promotion.objects.create(
        name="10% off Honey", promotion_type=PromotionType.PERCENTAGE, percentage_value=10, is_active=True,
    )
    promotion.categories.add(category)

    total_discount, applied, free_shipping = compute_promotions_for_items([item], "EGP")

    assert total_discount == Money("50.00", "EGP")
    assert len(applied) == 1
    assert applied[0]["promotion"] == promotion
    assert free_shipping is False


def test_compute_promotions_percentage_scoped_category_does_not_match_other_category(product_with_variant_and_stock):
    from apps.categories.models import Category

    variant = product_with_variant_and_stock["variant"]  # category = Honey
    cart = Cart.objects.create(currency="EGP")
    item = _cart_item(cart, variant, quantity=1, unit_price=Money("250.00", "EGP"))

    other_category = Category.objects.create(name_en="Spices", name_ar="بهارات", slug="spices-promo", is_active=True)
    promotion = Promotion.objects.create(
        name="Spices only", promotion_type=PromotionType.PERCENTAGE, percentage_value=50, is_active=True,
    )
    promotion.categories.add(other_category)

    total_discount, applied, _ = compute_promotions_for_items([item], "EGP")

    assert total_discount == Money("0", "EGP")
    assert applied == []


def test_compute_promotions_buy_x_get_y_discounts_cheapest_units_first(product_with_variant_and_stock, brand, category):
    """Buy 2 get 1 free, unscoped. Cart has 2 units @ 100 and 1 unit @ 300
    (total qty 3 -> exactly one cycle -> 1 free unit). The discount must be
    taken from the cheapest unit (100), not the 300 one."""
    cheap_product = Product.objects.create(
        name_en="Cheap Honey", name_ar="عسل رخيص", slug="cheap-honey", sku="HONEY-CHEAP-001",
        category=category, brand=brand, product_type=ProductType.SIMPLE,
        status=ProductStatus.ACTIVE, published=True, price=Decimal("100.00"),
    )
    cheap_variant = ProductVariant.objects.create(
        product=cheap_product, sku="HONEY-CHEAP-001-V", name_suffix="250g", price=Decimal("100.00"), is_active=True, is_default=True,
    )
    expensive_variant = product_with_variant_and_stock["variant"]  # price 250, but we snapshot 300 below

    cart = Cart.objects.create(currency="EGP")
    cheap_item = _cart_item(cart, cheap_variant, quantity=2, unit_price=Money("100.00", "EGP"))
    expensive_item = _cart_item(cart, expensive_variant, quantity=1, unit_price=Money("300.00", "EGP"))

    promotion = Promotion.objects.create(
        name="Buy 2 Get 1 Free", promotion_type=PromotionType.BUY_X_GET_Y, buy_quantity=2, get_quantity=1,
        get_discount_percent=Decimal("100"), is_active=True,
    )

    total_discount, applied, _ = compute_promotions_for_items([cheap_item, expensive_item], "EGP")

    assert total_discount == Money("100.00", "EGP")  # the cheapest unit (100), not the 300 one
    assert len(applied) == 1
    assert applied[0]["promotion"] == promotion


def test_compute_promotions_buy_x_get_y_no_free_unit_below_cycle(product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    cart = Cart.objects.create(currency="EGP")
    item = _cart_item(cart, variant, quantity=2, unit_price=Money("250.00", "EGP"))  # only 2 units, cycle needs 3

    Promotion.objects.create(
        name="Buy 2 Get 1 Free", promotion_type=PromotionType.BUY_X_GET_Y, buy_quantity=2, get_quantity=1,
        get_discount_percent=Decimal("100"), is_active=True,
    )

    total_discount, applied, _ = compute_promotions_for_items([item], "EGP")

    assert total_discount == Money("0", "EGP")
    assert applied == []


def _offers_free_shipping():
    from apps.categories.models import Category

    offers = Category.objects.create(name_en="Offers", name_ar="العروض", slug="offers", is_active=True)
    promotion = Promotion.objects.create(
        name="شحن مجاني على العروض", promotion_type=PromotionType.FREE_SHIPPING, is_active=True, stackable=True,
    )
    promotion.categories.add(offers)
    return promotion


def test_offers_scope_covers_any_product_on_sale(product_with_variant_and_stock):
    """«شحن مجاني على العروض» reaches every offer, including one added later."""
    _offers_free_shipping()
    product, variant = product_with_variant_and_stock["product"], product_with_variant_and_stock["variant"]
    product.compare_at_price = Decimal("300.00")
    product.save()

    cart = Cart.objects.create()
    _, applied, free_shipping = compute_promotions_for_items(
        [_cart_item(cart, variant, 1, Money("250.00", "EGP"))]
    )

    assert free_shipping is True
    assert [a["promotion"].name for a in applied] == ["شحن مجاني على العروض"]


def test_offers_scope_skips_full_price_products(product_with_variant_and_stock):
    _offers_free_shipping()
    variant = product_with_variant_and_stock["variant"]  # no compare-at price: not an offer

    cart = Cart.objects.create()
    _, applied, free_shipping = compute_promotions_for_items(
        [_cart_item(cart, variant, 1, Money("250.00", "EGP"))]
    )

    assert free_shipping is False
    assert applied == []


def test_promotion_list_says_what_it_covers(api_client):
    _offers_free_shipping()

    row = api_client.get(PROMOTIONS_URL).json()["data"][0]

    assert row["scope"] == {"product_ids": [], "category_slugs": ["offers"], "brand_slugs": [], "offers": True}


@pytest.mark.parametrize("kind", ["percentage", "fixed_amount"])
def test_offers_scope_does_not_widen_discount_promotions(product_with_variant_and_stock, kind):
    """Only free shipping reads `offers` as "anything on sale"; a discount scoped
    to the offers category must not stack onto every sale item store-wide."""
    from apps.categories.models import Category

    offers = Category.objects.get_or_create(slug="offers", defaults={"name_en": "Offers", "name_ar": "العروض", "is_active": True})[0]
    promotion = Promotion.objects.create(
        name="خصم على العروض", promotion_type=kind, is_active=True, stackable=True,
        percentage_value=Decimal("10") if kind == "percentage" else None,
        fixed_amount_value=Money("20.00", "EGP") if kind == "fixed_amount" else None,
    )
    promotion.categories.add(offers)
    product, variant = product_with_variant_and_stock["product"], product_with_variant_and_stock["variant"]
    product.compare_at_price = Decimal("300.00")  # on sale, but filed in another category
    product.save()

    cart = Cart.objects.create()
    discount, applied, _ = compute_promotions_for_items([_cart_item(cart, variant, 1, Money("250.00", "EGP"))])

    assert discount == Money("0", "EGP")
    assert applied == []
