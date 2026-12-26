"""Facts and highlights in the Google product feed (apps.catalog.feed_details)."""
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from apps.catalog.feed_details import MAX_CHARS, product_details, product_highlights

CITRUS = """عسل الموالح بيجمعه النحل من زهر البرتقال واليوسفي. زهره بيفتّح قبل موسم البرسيم.

طعمه ولونه:

طعمه غالبًا خفيف وحلاوته هادية. ولونه غالبًا فاتح ودهبي.

بيتاكل مع إيه:

على الزبادي والشوفان، ومع الجبنة على الفطار. التفاصيل في https://www.alref.net/guide/x

الأحجام:

نص كيلو وكيلو، وسعر الـ100 جم لكل حجم في الجدول تحت.

العسل مش مناسب للأطفال أقل من سنة."""


def _product(name="عسل الموالح", **extra):
    fields = dict(name_ar=name, description="", food_metadata={}, honey_metadata={}, packaging_type="")
    fields.update(extra)
    return SimpleNamespace(**fields)


def test_details_are_only_what_the_product_states():
    product = _product(
        food_metadata={"ingredients": "عسل نحل طبيعي 100%", "allergens": ["مكسرات", "سمسم"]},
        honey_metadata={"floral_source": "زهر الموالح", "origin": "مصر"},
        packaging_type="jar",
    )
    assert product_details(product, honey=True) == [
        ("المكونات", "عسل نحل طبيعي 100%"),
        ("مصدر الرحيق", "زهر الموالح"),
        ("المنشأ", "مصر"),
        ("مسببات الحساسية", "مكسرات، سمسم"),
        ("العبوة", "برطمان"),
        ("الأطفال أقل من سنة", "العسل مش مناسب ليهم"),
    ]


@pytest.mark.parametrize("empty", [{}, None])
def test_a_product_without_facts_gives_no_rows(empty):
    product = _product(food_metadata=empty, honey_metadata=empty, packaging_type=None, description=None)
    assert product_details(product, honey=False) == []
    assert product_highlights(product) == []


def test_a_long_ingredient_list_loses_nothing():
    names = [f"مكوّن رقم {n}" for n in range(1, 31)]
    rows = product_details(_product(food_metadata={"ingredients": "، ".join(names)}), honey=False)
    assert [name for name, _ in rows][:2] == ["المكونات", "باقي المكونات"]
    assert all(len(value) <= MAX_CHARS for _, value in rows)
    assert "، ".join(value for _, value in rows) == "، ".join(names)


def test_highlights_are_whole_lines_about_taste_and_use():
    assert product_highlights(_product(description=CITRUS)) == [
        "عسل الموالح بيجمعه النحل من زهر البرتقال واليوسفي",
        "طعمه غالبًا خفيف وحلاوته هادية",
        "لونه غالبًا فاتح ودهبي",
        "بيتاكل على الزبادي والشوفان، ومع الجبنة على الفطار",
    ]


def test_a_list_reads_as_one_line():
    description = "زيت زيتون بكر من أول عصرة.\n\nبيتاكل إزاي:\n- على السلطة\n- مع الفول\n\nوبنوصّل لكل محافظات مصر."
    assert product_highlights(_product("زيت زيتون", description=description)) == [
        "زيت زيتون بكر من أول عصرة", "بيتاكل على السلطة، مع الفول",
    ]


@pytest.mark.parametrize(
    "line",
    ["طعمه حلو وسعره 340 ج.م بس", "طعمه يستاهل، والشحن مجاني", "طعمه أخف من عسل البرسيم بكتير", "طعمه حلو، ولو عندك حساسية ابعد"],
)
def test_price_delivery_other_honeys_and_warnings_are_never_highlights(line):
    description = f"طعمه غالبًا خفيف وهادي.\n\nلونه غالبًا فاتح ودهبي.\n\n{line}."
    assert product_highlights(_product(description=description)) == ["طعمه غالبًا خفيف وهادي", "لونه غالبًا فاتح ودهبي"]


def test_one_good_line_is_not_enough():
    assert product_highlights(_product(description="طعمه غالبًا خفيف وهادي.")) == []


@pytest.mark.django_db
def test_the_feed_carries_them(api_client, category):
    from apps.catalog.models import Product, ProductImage, ProductStatus, ProductVariant

    product = Product.objects.create(
        name_en="citrus", name_ar="عسل الموالح", slug="citrus", category=category, description=CITRUS,
        status=ProductStatus.ACTIVE, published=True, price=340, food_metadata={"ingredients": "عسل نحل طبيعي 100%"},
    )
    ProductVariant.objects.create(product=product, sku="CIT-1KG", weight_grams=1000, price=340)
    ProductImage.objects.create(product=product, image="products/1/a.jpg", is_primary=True)

    item = ET.fromstring(api_client.get("/api/v1/feeds/google-merchant.xml").content).find(".//item")
    g = "{http://base.google.com/ns/1.0}"
    first = item.find(f"{g}product_detail")
    assert first.findtext(f"{g}attribute_name") == "المكونات"
    assert first.findtext(f"{g}attribute_value") == "عسل نحل طبيعي 100%"
    assert len(item.findall(f"{g}product_highlight")) == 4
