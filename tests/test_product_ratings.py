"""
A product's star rating in the catalogue API: `rating_count` and
`rating_average` on the list and the detail.

They feed the Product's AggregateRating in the storefront's structured data,
so they must be exactly what a shopper can read under the product: approved
reviews only. A review waiting for moderation, or one moderation turned down,
never moves the stars; with no approved review there is no rating at all
(count 0, average null), never a made-up one.
"""

import pytest

from apps.reviews.models import Review
from apps.users.models import User

pytestmark = pytest.mark.django_db

LIST_URL = "/api/v1/products/"


def _detail_url(product):
    return f"/api/v1/products/{product.slug}/"


def _review(product, n, rating, approved=True):
    user = User.objects.create_user(email=f"r{n}@example.com", password="Secret12345!", first_name=f"عميل{n}")
    return Review.objects.create(
        product=product, user=user, rating=rating, comment="", approved=approved, verified_purchase=True,
    )


def _listed(api_client, product):
    results = api_client.get(LIST_URL).json()["data"]["results"]
    return next(p for p in results if p["id"] == product.id)


def _detail(api_client, product):
    return api_client.get(_detail_url(product)).json()["data"]


def test_a_product_with_no_reviews_has_no_rating(api_client, product_with_variant_and_stock):
    product = product_with_variant_and_stock["product"]

    for data in (_listed(api_client, product), _detail(api_client, product)):
        assert data["rating_count"] == 0
        assert data["rating_average"] is None


def test_unapproved_reviews_are_not_counted(api_client, product_with_variant_and_stock):
    product = product_with_variant_and_stock["product"]
    _review(product, 1, 1, approved=False)
    _review(product, 2, 2, approved=False)

    for data in (_listed(api_client, product), _detail(api_client, product)):
        assert data["rating_count"] == 0
        assert data["rating_average"] is None


def test_approved_reviews_give_the_count_and_average_rounded_to_one_place(api_client, product_with_variant_and_stock):
    product = product_with_variant_and_stock["product"]
    _review(product, 1, 5)
    _review(product, 2, 4)
    _review(product, 3, 4)
    _review(product, 4, 1, approved=False)  # pending: must not drag the average down

    for data in (_listed(api_client, product), _detail(api_client, product)):
        assert data["rating_count"] == 3
        assert data["rating_average"] == 4.3  # 13 / 3 = 4.333…


def test_the_rating_matches_the_public_reviews_endpoint(api_client, product_with_variant_and_stock):
    product = product_with_variant_and_stock["product"]
    _review(product, 1, 5)
    _review(product, 2, 3)
    _review(product, 3, 2, approved=False)

    public = api_client.get(f"/api/v1/products/{product.id}/reviews/").json()["data"]
    detail = _detail(api_client, product)

    assert detail["rating_count"] == public["count"] == 2
    assert detail["rating_average"] == 4.0
