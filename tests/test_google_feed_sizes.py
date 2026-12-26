"""Sizes of one product are tied together in the Google product feed."""
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from apps.catalog.feeds import _size_options


def _variants(*sizes):
    return [SimpleNamespace(pk=n, name_suffix=suffix, weight_grams=grams) for n, (suffix, grams) in enumerate(sizes)]


def test_sizes_use_the_words_of_the_product_page():
    assert _size_options(_variants(("1 كيلو", 1000), ("نص كيلو", 500))) == {0: "1 كيلو", 1: "نص كيلو"}
    assert _size_options(_variants(("", 1000), (None, 500))) == {0: "1 كجم", 1: "500 جم"}


@pytest.mark.parametrize(
    "sizes",
    [
        [("1 كيلو", 1000)],  # one size is not a choice
        [("", None), ("نص كيلو", 500)],  # one has no name
        [("كيلو", 1000), ("كيلو", 1000)],  # cannot be told apart
        [],
    ],
)
def test_no_options_when_the_sizes_cannot_be_told_apart(sizes):
    assert _size_options(_variants(*sizes)) == {}


@pytest.mark.django_db
def test_the_feed_groups_the_sizes(api_client, category):
    from apps.catalog.models import Product, ProductImage, ProductStatus, ProductVariant

    product = Product.objects.create(
        name_en="citrus", name_ar="عسل الموالح", slug="citrus", sku="P-CIT", category=category,
        status=ProductStatus.ACTIVE, published=True, price=340,
    )
    ProductVariant.objects.create(product=product, sku="CIT-1KG", weight_grams=1000, name_suffix="1 كيلو", price=340)
    ProductVariant.objects.create(product=product, sku="CIT-500G", weight_grams=500, name_suffix="نص كيلو", price=185)
    ProductImage.objects.create(product=product, image="products/1/a.jpg", is_primary=True)

    g = "{http://base.google.com/ns/1.0}"
    root = ET.fromstring(api_client.get("/api/v1/feeds/google-merchant.xml").content)
    items = {item.findtext(f"{g}id"): item for item in root.iter("item")}
    assert {i.findtext(f"{g}item_group_title") for i in items.values()} == {"عسل الموالح"}
    assert {i.findtext(f"{g}item_group_id") for i in items.values()} == {"P-CIT"}
    sizes = {sku: (i.findtext(f"{g}variant_option/{g}name"), i.findtext(f"{g}variant_option/{g}value")) for sku, i in items.items()}
    assert sizes == {"CIT-1KG": ("size", "1 كيلو"), "CIT-500G": ("size", "نص كيلو")}
