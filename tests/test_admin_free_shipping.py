"""
Free shipping from the dashboard's offers screen: staff switch it on for
products one by one and/or for everything on sale, and the checkout and the
storefront's promotions list follow.

What is protected:

1. Only staff reach the switches.
2. Turning the last product off never leaves an empty scope — which reads as
   "the whole store" — shipping every order free.
3. The checkout charges no delivery exactly when the cart holds a covered product.
"""
from decimal import Decimal

import pytest

from apps.audit.models import AuditLog
from apps.catalog.models import Product
from apps.categories.models import Category
from apps.promotions.models import Promotion, PromotionType
from apps.promotions.services import FREE_SHIPPING_KEY, compute_promotions_for_items

pytestmark = pytest.mark.django_db

URL = "/api/v1/admin-api/free-shipping/"


class _Item:
    def __init__(self, product, quantity=1):
        self.variant = type("V", (), {"product": product})()
        self.quantity = quantity
        self.unit_price_snapshot = product.price
        self.line_total = product.price * quantity


def _ships_free(product) -> bool:
    return compute_promotions_for_items([_Item(product)])[2]


@pytest.fixture
def jar(product_with_variant_and_stock):
    return product_with_variant_and_stock["product"]


@pytest.fixture
def other(category):
    return Product.objects.create(name_en="O", name_ar="O", slug="other", category=category, price=Decimal("100.00"))


def test_customers_and_anonymous_callers_are_refused(api_client, authenticated_client, jar):
    assert api_client.get(URL).status_code in (401, 403)
    assert authenticated_client.patch(URL, {"products_on": [jar.pk]}, format="json").status_code == 403
    assert not Promotion.objects.exists()


def test_nothing_ships_free_until_staff_say_so(staff_client, jar):
    body = staff_client.get(URL).json()["data"]
    assert body == {"all_offers": False, "product_ids": []}
    assert not _ships_free(jar)


def test_one_product_ships_free_and_only_that_one(staff_client, jar, other):
    response = staff_client.patch(URL, {"products_on": [jar.pk]}, format="json")

    assert response.status_code == 200, response.content
    assert response.json()["data"] == {"all_offers": False, "product_ids": [jar.pk]}
    assert _ships_free(jar)
    assert not _ships_free(other)
    assert AuditLog.objects.filter(model_name="Promotion").exists()

    listed = [p for p in staff_client.get("/api/v1/promotions/").json()["data"] if p["promotion_type"] == "free_shipping"]
    assert [p["scope"]["product_ids"] for p in listed] == [[jar.pk]]


def test_turning_the_last_product_off_ships_nothing_free(staff_client, jar, other):
    staff_client.patch(URL, {"products_on": [jar.pk]}, format="json")
    response = staff_client.patch(URL, {"products_off": [jar.pk]}, format="json")

    assert response.json()["data"] == {"all_offers": False, "product_ids": []}
    promotion = Promotion.objects.get(key=FREE_SHIPPING_KEY)
    assert promotion.is_active is False
    assert not _ships_free(jar)
    assert not _ships_free(other)


def test_a_deleted_last_product_never_frees_the_whole_store(staff_client, jar, other):
    staff_client.patch(URL, {"products_on": [jar.pk]}, format="json")
    Promotion.objects.get(key=FREE_SHIPPING_KEY).products.clear()  # as a hard delete would

    assert not _ships_free(other)
    listed = staff_client.get("/api/v1/promotions/").json()["data"]
    assert all(p["promotion_type"] != "free_shipping" for p in listed)


def test_all_offers_covers_whatever_is_on_sale(staff_client, jar, other):
    response = staff_client.patch(URL, {"all_offers": True}, format="json")
    assert response.json()["data"]["all_offers"] is True
    assert not _ships_free(other)

    other.compare_at_price = Decimal("150.00")
    other.save()
    assert _ships_free(other)
    # A scope marker only: never shown as a storefront shelf.
    assert Category.objects.get(slug="offers").is_active is False

    staff_client.patch(URL, {"all_offers": False}, format="json")
    assert not _ships_free(other)


def test_the_hand_made_offers_promotion_is_adopted_not_duplicated(staff_client, jar, brand):
    legacy = Promotion.objects.create(name="شحن مجاني على العروض", promotion_type=PromotionType.FREE_SHIPPING)
    legacy.brands.add(brand)

    staff_client.patch(URL, {"products_on": [jar.pk]}, format="json")

    assert Promotion.objects.filter(promotion_type=PromotionType.FREE_SHIPPING).count() == 1
    legacy.refresh_from_db()
    assert legacy.key == FREE_SHIPPING_KEY
    # Nothing the screen cannot show keeps shipping free.
    assert not legacy.brands.exists()


def test_an_empty_or_contradictory_change_is_refused(staff_client, jar):
    assert staff_client.patch(URL, {}, format="json").status_code == 400
    both = staff_client.patch(URL, {"products_on": [jar.pk], "products_off": [jar.pk]}, format="json")
    assert both.status_code == 400
    assert staff_client.patch(URL, {"products_on": [999999]}, format="json").status_code == 400
    assert not Promotion.objects.exists()
