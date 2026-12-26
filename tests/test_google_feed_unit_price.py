"""Price per kilo or litre in the Google product feed."""
from types import SimpleNamespace

import pytest

from apps.catalog.feeds import _unit_pricing


@pytest.mark.parametrize(
    "grams, suffix, expected",
    [
        (1000, "1 كيلو", ("1000 g", "1 kg")),
        (500, "نص كيلو", ("500 g", "1 kg")),
        (1500, "العرض كامل (3 × نص كيلو)", ("1500 g", "1 kg")),
        (None, "500 مل", ("500 ml", "1 l")),
        (30, "30 جم", None),  # a small jar
        (2500, "برواز كامل (من 2.5 لـ 3 كيلو)", None),  # no exact weight
        (None, "العرض كامل", None),
        (None, "", None),
        (1000, None, ("1000 g", "1 kg")),
    ],
)
def test_unit_pricing(grams, suffix, expected):
    assert _unit_pricing(SimpleNamespace(weight_grams=grams, name_suffix=suffix)) == expected


@pytest.mark.django_db
def test_the_feed_carries_it(api_client, category):
    import xml.etree.ElementTree as ET

    from apps.catalog.models import Product, ProductImage, ProductStatus, ProductVariant

    product = Product.objects.create(
        name_en="citrus", name_ar="عسل الموالح", slug="citrus", category=category,
        status=ProductStatus.ACTIVE, published=True, price=340,
    )
    ProductVariant.objects.create(product=product, sku="CIT-1KG", weight_grams=1000, price=340)
    ProductImage.objects.create(product=product, image="products/1/a.jpg", is_primary=True)

    item = ET.fromstring(api_client.get("/api/v1/feeds/google-merchant.xml").content).find(".//item")
    g = "{http://base.google.com/ns/1.0}"
    assert item.findtext(f"{g}unit_pricing_measure") == "1000 g"
    assert item.findtext(f"{g}unit_pricing_base_measure") == "1 kg"
