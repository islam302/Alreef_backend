"""Descriptions in the Google product feed talk about the product only."""
from apps.catalog.feeds import _about_the_product


def test_links_prices_delivery_and_payment_go_by_the_sentence():
    text = (
        "عسل الموالح من زهر البرتقال. سعر الكيلو 340 ج.م بس.\n\n"
        "طعمه ولونه:\n\nطعمه خفيف. ومحتار بينه وبين البرسيم؟ المقارنة في https://www.alref.net/guide/x\n\n"
        "الشحن بيتحسب حسب المحافظة، والدفع عند الاستلام متاح.\n\n"
        "العسل مش مناسب للأطفال أقل من سنة."
    )
    assert _about_the_product(text) == (
        "عسل الموالح من زهر البرتقال.\nطعمه ولونه:\nطعمه خفيف.\nالعسل مش مناسب للأطفال أقل من سنة."
    )


def test_a_heading_with_nothing_left_under_it_goes_too():
    text = "شمع عسل.\n\nالأحجام:\n\nنص كيلو وكيلو، وسعر كل حجم في الجدول تحت.\n\nخلي بالك:\n\nفيه منتجات نحل."
    assert _about_the_product(text) == "شمع عسل.\nخلي بالك:\nفيه منتجات نحل."


def test_a_bundle_keeps_its_list():
    text = "العرض فيه:\n- نص كيلو عسل الموالح\n- نص كيلو عسل نوارة البرسيم\n\nالعرض لفترة محدودة."
    assert _about_the_product(text) == "العرض فيه:\n- نص كيلو عسل الموالح\n- نص كيلو عسل نوارة البرسيم"


def test_shop_talk_and_comparisons_go_too():
    text = (
        "عسل حبة البركة لونه غامق. وفي الحلويات طعمه بيغطي، فالبرسيم أنسب لها.\n"
        "من الزهر ولا مضاف له الحبة:\nالاسم بيتقال في السوق على الاتنين. لو الفرق يهمك، كلّمنا قبل الطلب.\n"
        "تقطع منه على قدك. أول مرة؟ الخطوات في الأسئلة الشائعة على الصفحة."
    )
    assert _about_the_product(text) == "عسل حبة البركة لونه غامق.\nتقطع منه على قدك."


def test_warnings_stay_and_empty_text_is_fine():
    text = "لو عندك حساسية سمسم، اسألنا على واتساب قبل ما تطلب.\nالعسل مش مناسب للأطفال أقل من سنة."
    assert _about_the_product(text) == text
    assert _about_the_product("") == ""


def test_each_size_says_its_own_weight_and_facts():
    from types import SimpleNamespace as NS

    from apps.catalog.feeds import _with_facts

    product = NS(name_ar="عسل الموالح", packaging_type="jar", honey_metadata={"floral_source": "زهر الموالح"},
                 food_metadata={"ingredients": "عسل نحل طبيعي 100%"})
    small = NS(weight_grams=450, name_suffix="450 جم")
    assert _with_facts(product, small, "عسل الموالح من البرتقال.\nطعمه خفيف.") == (
        "عسل الموالح من البرتقال.\n"
        "الوزن الصافي: 450 جم. المكونات: عسل نحل طبيعي 100%. مصدر الرحيق: زهر الموالح. العبوة: برطمان.\n"
        "طعمه خفيف."
    )


def test_ingredients_are_not_said_twice_and_the_name_comes_first():
    from types import SimpleNamespace as NS

    from apps.catalog.feeds import _with_facts

    product = NS(name_ar="عرض المختوم شامل الشحن", packaging_type="", honey_metadata={},
                 food_metadata={"ingredients": "تمر، مكسرات (لوز، كاجو)"})
    jar = NS(weight_grams=950, name_suffix="950 جم")
    assert _with_facts(product, jar, "مكوّناته: تمر، مكسرات (لوز، كاجو).") == (
        "المختوم. مكوّناته: تمر، مكسرات (لوز، كاجو).\nالوزن الصافي: 950 جم."
    )


def test_honey_always_carries_the_under_one_year_note():
    from types import SimpleNamespace

    from apps.catalog.feeds import INFANT_NOTE, _description

    honey = SimpleNamespace(name_ar="عرض العريس", slug="groom-offer", category=None)
    oil = SimpleNamespace(name_ar="زيت زيتون", slug="oil", category=None)
    long = "هدية فيها عسل سدر وشمع عسل. " * 6
    assert _description(honey, long, "").endswith(INFANT_NOTE)
    noted = long + "العسل مش مناسب للأطفال أقل من سنة."
    assert _description(honey, noted, "") == noted
    assert INFANT_NOTE not in _description(oil, long, "")
