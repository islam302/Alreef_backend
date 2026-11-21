"""
Reading a cart never writes. A guest with no cookie used to get a new session
row and a new cart on every GET /cart/, so a plain request loop could fill
both tables (bug-hunter report). A cart — and the guest's session — is now
created only when the first item goes in.
"""

import pytest
from django.conf import settings

from apps.carts.models import Cart

pytestmark = pytest.mark.django_db

CART = "/api/v1/cart/"


def _no_session_cookie(response):
    """Sessions live in the cache, not a table: proof none was opened is that
    the response hands out no session cookie."""
    return settings.SESSION_COOKIE_NAME not in response.cookies


def _fresh_client():
    from rest_framework.test import APIClient

    return APIClient()


def test_get_without_cookie_creates_nothing():
    for _ in range(5):
        response = _fresh_client().get(CART)
        assert response.status_code == 200
        assert _no_session_cookie(response)
        data = response.json()["data"]
        assert data["id"] is None
        assert data["items"] == [] and data["item_count"] == 0 and data["subtotal"] == "0"
    assert Cart.objects.count() == 0


def test_clear_and_coupon_removal_without_a_cart_create_nothing():
    client = _fresh_client()
    for response in (client.delete(CART), client.delete(f"{CART}coupon/")):
        assert response.status_code == 200
        assert _no_session_cookie(response)
    assert Cart.objects.count() == 0


def test_coupon_on_no_cart_is_refused_without_creating_one():
    response = _fresh_client().post(f"{CART}coupon/", {"code": "ANY10"}, format="json")
    assert response.status_code >= 400
    assert response.json()["errors"] or response.json()["success"] is False
    assert Cart.objects.count() == 0


def test_changing_an_item_with_no_cart_is_not_found():
    client = _fresh_client()
    assert client.patch(f"{CART}items/1/", {"quantity": 2}, format="json").status_code == 404
    assert client.delete(f"{CART}items/1/").status_code == 404
    assert Cart.objects.count() == 0


def test_checkout_summary_without_a_cart_creates_nothing():
    _fresh_client().post("/api/v1/checkout/summary/", {"governorate": 1}, format="json")
    assert Cart.objects.count() == 0


def test_first_item_creates_the_cart_and_later_reads_return_it(product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    client = _fresh_client()
    added = client.post(f"{CART}items/", {"variant_id": variant.id, "quantity": 1}, format="json")
    assert added.status_code == 200, added.content
    cart_id = added.json()["data"]["id"]
    assert cart_id
    for _ in range(3):
        again = client.get(CART).json()["data"]
        assert again["id"] == cart_id and again["item_count"] == 1
    assert Cart.objects.count() == 1


def test_signed_in_read_without_a_cart_creates_nothing(authenticated_client):
    data = authenticated_client.get(CART).json()["data"]
    assert data["id"] is None
    assert Cart.objects.count() == 0


def test_adding_a_size_that_does_not_exist_leaves_nothing_behind():
    response = _fresh_client().post(f"{CART}items/", {"variant_id": 999999999, "quantity": 1}, format="json")
    assert response.status_code == 404
    assert _no_session_cookie(response)
    assert Cart.objects.count() == 0


def test_viewing_a_product_without_a_cookie_writes_nothing(product_with_variant_and_stock):
    from apps.catalog.models import RecentlyViewed

    product = product_with_variant_and_stock["product"]
    for _ in range(3):
        response = _fresh_client().get(f"/api/v1/products/{product.slug}/")
        assert response.status_code == 200
        assert _no_session_cookie(response)
    assert RecentlyViewed.objects.count() == 0
