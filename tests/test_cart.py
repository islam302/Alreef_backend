import datetime

import pytest
from django.utils import timezone

from apps.coupons.models import Coupon, CouponDiscountType
from apps.core.error_codes import ErrorCodes

pytestmark = pytest.mark.django_db

CART_URL = "/api/v1/cart/"
CART_ITEMS_URL = "/api/v1/cart/items/"
CART_MERGE_URL = "/api/v1/cart/merge/"
CART_COUPON_URL = "/api/v1/cart/coupon/"


def _item_url(item_id):
    return f"/api/v1/cart/items/{item_id}/"


def test_add_item_to_cart_guest(api_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]

    response = api_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 2}, format="json")

    assert response.status_code == 200
    body = response.json()
    assert len(body["data"]["items"]) == 1
    assert body["data"]["items"][0]["quantity"] == 2
    assert body["data"]["item_count"] == 2

    # Guest session persists across requests on the same client.
    detail = api_client.get(CART_URL)
    assert detail.json()["data"]["items"][0]["quantity"] == 2


def test_cart_item_carries_the_arabic_product_name(api_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]

    response = api_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")

    item = response.json()["data"]["items"][0]
    assert item["product_name_ar"] == "عسل السدر"
    # The existing field is unchanged for anything that already reads it.
    assert item["product_name"] == "Sidr Honey"


def test_add_item_to_cart_authenticated(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]

    response = authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["quantity"] == 1


def test_update_item_quantity(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    add_response = authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")
    item_id = add_response.json()["data"]["items"][0]["id"]

    response = authenticated_client.patch(_item_url(item_id), {"quantity": 5}, format="json")

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["quantity"] == 5


def test_remove_item_from_cart(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    add_response = authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")
    item_id = add_response.json()["data"]["items"][0]["id"]

    response = authenticated_client.delete(_item_url(item_id))

    assert response.status_code == 200
    assert response.json()["data"]["items"] == []


def test_cart_merge_sums_quantities_for_same_variant(api_client, user, product_with_variant_and_stock):
    """One browser: shop as a guest, sign in, keep the basket.

    The merge is driven by a single client throughout, because that is the
    real flow and because it is now also the rule — a guest cart can only be
    claimed from the session that built it (see
    tests/test_security_authz.py::test_cart_merge_will_not_claim_a_guest_cart_from_another_session).
    """
    from rest_framework_simplejwt.tokens import RefreshToken

    variant = product_with_variant_and_stock["variant"]

    guest_response = api_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 3}, format="json")
    guest_cart_id = guest_response.json()["data"]["id"]

    # The customer already had two of the same jar waiting in their account.
    from apps.carts.models import Cart, CartStatus
    from apps.carts.services import add_item

    user_cart, _ = Cart.objects.get_or_create(user=user, status=CartStatus.OPEN)
    add_item(user_cart, variant_id=variant.id, quantity=2)

    # Same client, so the same session cookie — now carrying the token.
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    merge_response = api_client.post(CART_MERGE_URL, {"guest_cart_id": guest_cart_id}, format="json")

    assert merge_response.status_code == 200
    items = merge_response.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["quantity"] == 5


def test_apply_valid_coupon(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")
    Coupon.objects.create(
        code="SAVE10", discount_type=CouponDiscountType.PERCENTAGE, percentage_value=10, is_active=True,
    )

    response = authenticated_client.post(CART_COUPON_URL, {"code": "SAVE10"}, format="json")

    assert response.status_code == 200
    assert response.json()["data"]["coupon_code"] == "SAVE10"


def test_apply_invalid_coupon(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")

    response = authenticated_client.post(CART_COUPON_URL, {"code": "DOES-NOT-EXIST"}, format="json")

    assert response.status_code == 400
    assert response.json()["errors"]["code"] == ErrorCodes.INVALID_COUPON


def test_apply_expired_coupon(authenticated_client, product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    authenticated_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json")
    Coupon.objects.create(
        code="EXPIRED10", discount_type=CouponDiscountType.PERCENTAGE, percentage_value=10, is_active=True,
        expiration_date=timezone.now() - datetime.timedelta(days=1),
    )

    response = authenticated_client.post(CART_COUPON_URL, {"code": "EXPIRED10"}, format="json")

    assert response.status_code == 400
    assert response.json()["errors"]["code"] == ErrorCodes.COUPON_EXPIRED


def test_cart_lines_come_back_in_the_order_they_were_added(api_client, product_with_variant_and_stock):
    """
    A line the shopper just changed must stay where it was on screen.

    Postgres returns rows in storage order unless asked otherwise, and an UPDATE
    moves a row, so the API must sort by when the line was added. Simulated here
    by making storage order and creation order disagree.
    """
    from datetime import timedelta
    from decimal import Decimal

    from django.utils import timezone

    from apps.carts.models import CartItem
    from apps.catalog.models import ProductVariant
    from apps.inventory.services import get_or_create_item

    first = product_with_variant_and_stock["variant"]
    second = ProductVariant.objects.create(
        product=first.product, sku="HONEY-SIDR-001-1KG", name_suffix="1kg", price=Decimal("450.00"), is_active=True,
    )
    get_or_create_item(second)
    api_client.post("/api/v1/cart/items/", {"variant_id": second.id, "quantity": 1}, format="json")
    api_client.post("/api/v1/cart/items/", {"variant_id": first.id, "quantity": 1}, format="json")
    # Make "added" order first-then-second while storage order is not: the
    # UPDATE itself moves `first`'s row to the end of the table, which is the
    # very effect being guarded against.
    CartItem.objects.filter(variant=first).update(created_at=timezone.now() - timedelta(minutes=1))

    items = api_client.get("/api/v1/cart/").json()["data"]["items"]
    assert [i["variant"]["id"] for i in items] == [first.id, second.id]

    api_client.patch(f"/api/v1/cart/items/{items[0]['id']}/", {"quantity": 2}, format="json")
    items = api_client.get("/api/v1/cart/").json()["data"]["items"]
    assert [i["variant"]["id"] for i in items] == [first.id, second.id]


def test_cart_shows_todays_price_after_a_price_change(api_client, product_with_variant_and_stock):
    """The cart's subtotal is what checkout will charge, so "free delivery" in
    the cart can't be taken back at checkout after a price moved."""
    from decimal import Decimal

    from djmoney.money import Money

    variant = product_with_variant_and_stock["variant"]
    api_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 2}, format="json")

    variant.price = Money(Decimal("123.45"), "EGP")
    variant.save()

    data = api_client.get(CART_URL).json()["data"]
    assert data["items"][0]["unit_price_snapshot"] == "123.45"
    assert data["subtotal"] == "246.90"


def test_cart_keeps_a_withdrawn_line_for_checkout_to_report(api_client, product_with_variant_and_stock):
    from decimal import Decimal

    from djmoney.money import Money

    variant = product_with_variant_and_stock["variant"]
    added = api_client.post(CART_ITEMS_URL, {"variant_id": variant.id, "quantity": 1}, format="json").json()["data"]
    before = added["items"][0]["unit_price_snapshot"]

    variant.price = Money(Decimal("1.00"), "EGP")
    variant.is_active = False
    variant.save()

    data = api_client.get(CART_URL).json()["data"]
    assert data["items"][0]["unit_price_snapshot"] == before
