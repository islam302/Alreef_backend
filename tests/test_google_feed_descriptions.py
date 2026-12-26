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


def test_warnings_stay_and_empty_text_is_fine():
    text = "لو عندك حساسية سمسم، اسألنا على واتساب قبل ما تطلب.\nالعسل مش مناسب للأطفال أقل من سنة."
    assert _about_the_product(text) == text
    assert _about_the_product("") == ""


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
