"""Titles in the Google product feed (apps.catalog.feed_titles): no database needed."""
from types import SimpleNamespace

import pytest

from apps.catalog.feed_titles import MAX_TITLE, item_title


def _product(name, **extra):
    fields = dict(name_ar=name, description="", seo_title="", food_metadata={}, honey_metadata={})
    fields.update(extra)
    return SimpleNamespace(**fields)


def _title(product, grams=None, suffix="", honey=True):
    variant = SimpleNamespace(weight_grams=grams, name_suffix=suffix)
    return item_title(product, variant, brand="الريف", honey=honey)


def test_a_honey_says_its_kind_size_purity_flower_and_brand():
    product = _product(
        "عسل الموالح",
        food_metadata={"ingredients": "عسل نحل طبيعي 100%"},
        honey_metadata={"floral_source": "زهر الموالح (البرتقال واليوسفي)"},
    )
    tail = " - عسل نحل طبيعي 100% من زهر الموالح (البرتقال واليوسفي) - الريف"
    assert _title(product, 1000) == "عسل الموالح 1 كيلو" + tail
    assert _title(product, 500) == "عسل الموالح نص كيلو (500 جم)" + tail


def test_missing_fields_only_make_the_title_shorter():
    assert _title(_product("عسل حبة البركة"), 1000) == "عسل حبة البركة 1 كيلو - عسل نحل - الريف"
    assert _title(_product("زيت زيتون"), honey=False) == "زيت زيتون - الريف"
    empty = _product("شمع عسل", description=None, seo_title=None, food_metadata=None, honey_metadata=None)
    assert _title(empty, 250) == "شمع عسل 250 جم - الريف"


def test_purity_is_never_claimed_when_the_product_does_not_state_it():
    assert "طبيعي" not in _title(_product("عسل حبة البركة"), 1000)


@pytest.mark.parametrize(
    "name, ingredients, grams, suffix, expected",
    [
        ("عسل أسود", "عسل أسود طبيعي 100% من قصب السكر", 1000, "", "عسل أسود طبيعي 100% من قصب السكر 1 كيلو - الريف"),
        ("حبوب لقاح", "حبوب لقاح النحل", 30, "30 جم", "حبوب لقاح النحل 30 جم - الريف"),
        ("زيت زيتون سيناوي بكر ممتاز", "زيت زيتون بكر ممتاز", None, "500 مل", "زيت زيتون سيناوي بكر ممتاز 500 مل - الريف"),
    ],
)
def test_products_that_are_not_bee_honey(name, ingredients, grams, suffix, expected):
    assert _title(_product(name, food_metadata={"ingredients": ingredients}), grams, suffix, honey=False) == expected


def test_a_mix_lists_its_ingredients_and_drops_whole_ones_when_too_long():
    product = _product("خلطة", food_metadata={"ingredients": "تمر، زيت زيتون، مكسرات (لوز، كاجو)، سمسم"})
    assert _title(product, 1000) == "خلطة 1 كيلو - تمر، زيت زيتون، مكسرات، سمسم - الريف"

    long = _product("خلطة", food_metadata={"ingredients": "، ".join(["مكوّن طويل جدًا"] * 20)})
    title = _title(long, 1000)
    assert len(title) <= MAX_TITLE
    assert title.endswith("مكوّن طويل جدًا - الريف")


def test_offer_and_delivery_words_stay_out():
    product = _product("عرض كيلو المختوم الفلسطيني شامل الشحن", food_metadata={"ingredients": "تمر، عسل نحل"})
    assert _title(product, 1000) == "المختوم الفلسطيني 1 كيلو - تمر، عسل نحل - الريف"


def test_a_bundle_is_named_by_what_is_in_it():
    three = "العرض فيه:\n- نص كيلو عسل نوارة البرسيم\n- نص كيلو عسل الموالح\n\nسعرهم لوحدهم 345 ج.م"
    text = "عسل نوارة البرسيم + عسل الموالح، نص كيلو من كل نوع"
    # An offer line or the shop's own name says nothing about the product.
    assert _title(_product("جرّب الريف", description=three), 1500) == f"{text} - الريف"
    assert _title(_product("عرض طلبة هندسة", description=three), 1500) == f"{text} - الريف"
    assert _title(_product("صندوق الهدايا", description=three), 1500) == f"{text} - صندوق الهدايا - الريف"

    mixed = "العرض فيه:\n- عسل سدر (400 جم): طعم غني\n- هدية: حبوب لقاح (10 جم)\n"
    assert _title(_product("عرض العريس", description=mixed)) == "عسل سدر (400 جم) + حبوب لقاح (10 جم) - الريف"


def test_a_size_sold_as_a_range_is_not_given_one_weight():
    title = _title(_product("برواز شمع عسل كامل"), 2500, "برواز كامل (من 2.5 لـ 3 كيلو)")
    assert title == "برواز شمع عسل كامل من 2.5 لـ 3 كيلو - الريف"


def test_the_other_common_name_comes_from_the_search_title():
    assert _title(_product("شمع عسل طبيعي", seo_title="سعر شمع العسل (شهد العسل) نص كيلو"), 1000) == (
        "شمع عسل طبيعي (شهد العسل) 1 كيلو - الريف"
    )
    # Not when the name already says it, and never an offer or a number.
    assert "(" not in _title(_product("عسل الطاقة بالمكسرات", seo_title="سعر عسل (عسل الطاقة)"), 1000)
    assert "(" not in _title(_product("شمع", seo_title="شمع (شحن مجاني)"), 1000)
    assert "(" not in _title(_product("شمع", seo_title="شمع (749 ج)"), 1000)
