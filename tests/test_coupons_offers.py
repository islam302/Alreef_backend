"""A coupon does not stack on an offer: offers already carry their own discount."""

import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.utils import timezone
from djmoney.money import Money

from apps.catalog.models import Product, ProductStatus, ProductType, ProductVariant
from apps.categories.models import Category
from apps.core.error_codes import ErrorCodes
from apps.coupons.models import Coupon, CouponDiscountType
from apps.coupons.services import compute_discount, is_offer
from apps.inventory.models import Batch
from apps.inventory.services import get_or_create_item

pytestmark = pytest.mark.django_db

CART_ITEMS_URL = "/api/v1/cart/items/"
CART_COUPON_URL = "/api/v1/cart/coupon/"


def _product(category, brand, slug, price, was=None, variant_was=None):
    product = Product.objects.create(
        name_en=slug, name_ar=slug, slug=slug, sku=slug.upper(), category=category, brand=brand,
        product_type=ProductType.SIMPLE, status=ProductStatus.ACTIVE, published=True,
        price=Decimal(price), compare_at_price=Decimal(was) if was else None,
    )
    variant = ProductVariant.objects.create(
        product=product, sku=f"{slug.upper()}-1", price=Decimal(price),
        compare_at_price=Decimal(variant_was) if variant_was else None, is_active=True, is_default=True,
    )
    Batch.objects.create(
        item=get_or_create_item(variant), batch_number=f"B-{slug}", quantity=10, initial_quantity=10,
        expiration_date=timezone.localdate() + datetime.timedelta(days=365), is_active=True,
    )
    return variant


def _line(variant, qty=1):
    return SimpleNamespace(variant=variant, line_total=Money(variant.price.amount * qty, "EGP"))


def _percent(value=20):
    return Coupon.objects.create(code=f"P{value}", discount_type=CouponDiscountType.PERCENTAGE, percentage_value=value, is_active=True)


def test_regular_product_is_not_an_offer(category, brand):
    assert not is_offer(_line(_product(category, brand, "plain", "250")))


def test_discounted_product_is_an_offer(category, brand):
    assert is_offer(_line(_product(category, brand, "sale", "1000", was="1485")))


def test_discounted_size_is_an_offer(category, brand):
    assert is_offer(_line(_product(category, brand, "size-sale", "500", variant_was="600")))


def test_offers_category_is_an_offer(brand):
    offers = Category.objects.create(slug="offers", name_en="Offers", name_ar="العروض")
    child = Category.objects.create(slug="bundles", name_en="Bundles", name_ar="باقات", parent=offers)
    assert is_offer(_line(_product(child, brand, "bundle", "499")))


def test_compare_price_not_above_price_is_not_an_offer(category, brand):
    assert not is_offer(_line(_product(category, brand, "same", "250", was="250")))


def test_coupon_skips_offer_lines(category, brand):
    plain = _line(_product(category, brand, "plain", "250"))
    offer = _line(_product(category, brand, "sale", "1000", was="1485"))
    discount = compute_discount(coupon=_percent(20), items=[plain, offer], subtotal=Money(1250, "EGP"))
    assert discount == Money(Decimal("50.00"), "EGP")


def test_fixed_coupon_capped_at_non_offer_lines(category, brand):
    plain = _line(_product(category, brand, "plain", "250"))
    offer = _line(_product(category, brand, "sale", "1000", was="1485"))
    coupon = Coupon.objects.create(code="F400", discount_type=CouponDiscountType.FIXED_AMOUNT, fixed_amount_value=Decimal("400"), is_active=True)
    assert compute_discount(coupon=coupon, items=[plain, offer], subtotal=Money(1250, "EGP")) == Money(250, "EGP")


def test_cart_with_only_offers_refuses_coupon(authenticated_client, category, brand):
    offer = _product(category, brand, "sale", "1000", was="1485")
    authenticated_client.post(CART_ITEMS_URL, {"variant_id": offer.id, "quantity": 1}, format="json")
    _percent(20)

    response = authenticated_client.post(CART_COUPON_URL, {"code": "P20"}, format="json")

    assert response.status_code == 400
    assert response.json()["errors"]["code"] == ErrorCodes.COUPON_NOT_APPLICABLE


def test_free_shipping_coupon_still_works_on_offers(authenticated_client, category, brand):
    offer = _product(category, brand, "sale", "1000", was="1485")
    authenticated_client.post(CART_ITEMS_URL, {"variant_id": offer.id, "quantity": 1}, format="json")
    Coupon.objects.create(code="SHIP", discount_type=CouponDiscountType.FREE_SHIPPING, is_active=True)

    response = authenticated_client.post(CART_COUPON_URL, {"code": "SHIP"}, format="json")

    assert response.status_code == 200


def test_mixed_cart_accepts_coupon(authenticated_client, category, brand):
    plain = _product(category, brand, "plain", "250")
    offer = _product(category, brand, "sale", "1000", was="1485")
    for v in (plain, offer):
        authenticated_client.post(CART_ITEMS_URL, {"variant_id": v.id, "quantity": 1}, format="json")
    _percent(20)

    response = authenticated_client.post(CART_COUPON_URL, {"code": "P20"}, format="json")

    assert response.status_code == 200
