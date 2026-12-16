"""A size switched off in the dashboard is not offered on the product page."""

import pytest

from apps.catalog.models import ProductVariant

pytestmark = pytest.mark.django_db


def test_inactive_size_is_not_listed(api_client, product_with_variant_and_stock):
    product = product_with_variant_and_stock["product"]
    ProductVariant.objects.create(product=product, sku="OFF-250", name_suffix="ربع كيلو", price="90", is_active=False)

    data = api_client.get(f"/api/v1/products/{product.slug}/").json()["data"]

    skus = [v["sku"] for v in data["variants"]]
    assert "OFF-250" not in skus
    assert product_with_variant_and_stock["variant"].sku in skus
