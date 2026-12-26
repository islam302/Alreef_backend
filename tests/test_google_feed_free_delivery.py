"""«Free delivery» in the Google product feed: only where checkout gives it."""
import datetime
import xml.etree.ElementTree as ET
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.catalog.models import Product, ProductImage, ProductStatus, ProductVariant
from apps.promotions.models import Promotion, PromotionType
from apps.shipping.models import ShippingMethod, ShippingRate, ShippingZone

pytestmark = pytest.mark.django_db
G = "{http://base.google.com/ns/1.0}"


@pytest.fixture
def product(category):
    product = Product.objects.create(
        name_en="royal", name_ar="العسل الملكي", slug="royal", category=category,
        status=ProductStatus.ACTIVE, published=True, price=Decimal("1200"),
    )
    ProductVariant.objects.create(product=product, sku="ROY-1KG", weight_grams=1000, price=Decimal("1200"))
    ProductVariant.objects.create(product=product, sku="ROY-500G", weight_grams=500, price=Decimal("630"))
    ProductImage.objects.create(product=product, image="products/1/a.jpg", is_primary=True)
    return product


def _rate(governorate, name, price, threshold):
    zone = ShippingZone.objects.create(name=name, is_active=True)
    zone.governorates.add(governorate)
    method, _ = ShippingMethod.objects.get_or_create(name="Standard", defaults={"is_active": True})
    return ShippingRate.objects.create(
        zone=zone, method=method, base_price=Decimal(price),
        free_shipping_threshold=Decimal(threshold) if threshold else None,
    )


def _delivery(client):
    cache.clear()
    root = ET.fromstring(client.get("/api/v1/feeds/google-merchant.xml").content)
    return {
        item.findtext(f"{G}id"): item.findtext(f"{G}shipping/{G}price") for item in root.iter("item")
    }


def test_a_size_at_the_threshold_is_free_and_a_cheaper_one_says_nothing(api_client, product, governorate):
    from apps.shipping.models import Governorate

    far, _ = Governorate.objects.get_or_create(code="aswan", defaults={"name_en": "Aswan", "name_ar": "أسوان"})
    _rate(governorate, "Near", "85", "1000")
    _rate(far, "Far", "120", "1000")
    assert _delivery(api_client) == {"ROY-1KG": "0.00 EGP", "ROY-500G": None}


def test_no_promise_when_one_place_has_no_threshold(api_client, product, governorate):
    from apps.shipping.models import Governorate

    far, _ = Governorate.objects.get_or_create(code="aswan", defaults={"name_en": "Aswan", "name_ar": "أسوان"})
    _rate(governorate, "Near", "85", "1000")
    _rate(far, "Far", "120", None)
    assert _delivery(api_client) == {"ROY-1KG": None, "ROY-500G": None}


def test_a_free_delivery_promotion_counts_while_it_runs(api_client, product):
    promotion = Promotion.objects.create(name="شحن مجاني", promotion_type=PromotionType.FREE_SHIPPING)
    promotion.products.add(product)
    assert _delivery(api_client) == {"ROY-1KG": "0.00 EGP", "ROY-500G": "0.00 EGP"}

    promotion.end_date = timezone.now() - datetime.timedelta(minutes=1)
    promotion.save()
    assert _delivery(api_client) == {"ROY-1KG": None, "ROY-500G": None}


def test_another_kind_of_promotion_is_not_free_delivery(api_client, product):
    promotion = Promotion.objects.create(
        name="التاني بخصم", promotion_type=PromotionType.BUY_X_GET_Y, buy_quantity=1, get_quantity=1,
        get_discount_percent=Decimal("15"), per_variant=True,
    )
    promotion.products.add(product)
    assert _delivery(api_client) == {"ROY-1KG": None, "ROY-500G": None}
