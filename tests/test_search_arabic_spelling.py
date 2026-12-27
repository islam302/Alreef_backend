"""
The shop's search forgives normal Arabic spelling: «اسود» finds «أسود», «ملكي»
finds «الملكي», in the search window (/search/) and on the shop page
(/products/?search=).
"""
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.analytics.models import AnalyticsEvent, AnalyticsEventType
from apps.catalog.models import Product, ProductStatus, ProductType
from apps.categories.models import Category

pytestmark = pytest.mark.django_db

WINDOW, SHOP = ("/api/v1/search/", "q"), ("/api/v1/products/", "search")
both = pytest.mark.parametrize("place", [WINDOW, SHOP], ids=["window", "shop"])

# slug: (name_en, name_ar, short_description, description, category), worded like the live shop.
SHELF = {
    "black": ("عسل أسود", "عسل أسود", "من قصب السكر، مع الطحينة.", "العسل الأسود البلدي.", "honey"),
    "black-seed": ("Black Seed Honey", "عسل حبة البركة", "طعمه قوي بمرارة خفيفة.", "عسل نحل غامق.", "flower"),
    "clover": ("عسل نوارة البرسيم", "عسل نوارة البرسيم", "من زهر البرسيم.", "عسل نحل فاتح.", "flower"),
    "citrus": ("عسل الموالح", "عسل الموالح", "من زهر البرتقال واليوسفي.", "عسل نحل خفيف.", "flower"),
    "sidr": ("Egyptian Sidr Honey", "عسل سدر مصري", "من زهر شجر النبق.", "عسل نحل تقيل.", "sidr"),
    "royal": ("العسل الملكي للرجال", "العسل الملكي للرجال", "أساسها نوارة البرسيم.", "خلطة عسل.", "mixtures"),
    "makhtoum": ("Palestinian Makhtoum", "المختوم الفلسطيني", "خلطة تمر وزيت زيتون.", "في برطمان ١ كيلو.", "mixtures"),
    "groom": ("عرض العريس", "عرض العريس", "كيلو عسل ملكي وسدر، وهدية حبوب لقاح.", "عرض لفترة محدودة.", "offers"),
    "ashwagandha": ("أشواجندا", "أشواجندا", "بودرة في برطمان 30 جم.", "بتتقلب في اللبن.", "natural"),
}
CATEGORIES = {
    "honey": ("Honey", "عسل"), "flower": ("Flower Honey", "عسل الزهور"), "sidr": ("Sidr Honey", "عسل السدر"),
    "mixtures": ("Honey Mixtures", "خلطات العسل"), "offers": ("Offers", "العروض"),
    "natural": ("Natural Products", "منتجات طبيعية"),
}


@pytest.fixture(autouse=True)
def shelf(db, brand):
    categories = {
        slug: Category.objects.create(name_en=en, name_ar=ar, slug=slug, is_active=True)
        for slug, (en, ar) in CATEGORIES.items()
    }
    return {
        slug: Product.objects.create(
            slug=slug, name_en=en, name_ar=ar, short_description=short, description=text, category=categories[category],
            brand=brand, product_type=ProductType.SIMPLE, status=ProductStatus.ACTIVE, published=True,
            price=Decimal("300.00"),
        )
        for slug, (en, ar, short, text, category) in SHELF.items()
    }


def _find(client, place, words, **params):
    url, param = place
    response = client.get(url, {param: words, **params})
    assert response.status_code == 200, response.content
    return [p["slug"] for p in response.json()["data"]["results"]]


@both
@pytest.mark.parametrize("words, expected", [
    # Found nothing before.
    ("اسود", {"black"}),
    ("الاسود", {"black"}),
    ("البركه", {"black-seed"}),
    ("الملكى", {"royal", "groom"}),
    ("هديه", {"groom"}),
    ("مختوم", {"makhtoum"}),
    ("ملكي", {"royal", "groom"}),
    # Words the shop spells the same way.
    ("أسود", {"black"}),
    ("برسيم", {"clover", "royal"}),
    ("موالح", {"citrus"}),
    ("حبة البركة", {"black-seed"}),
    ("المختوم الفلسطيني", {"makhtoum"}),
    ("سدر", {"sidr", "groom"}),
    # Marks, tatweel and digits carry no spelling.
    ("بَرسيـم", {"clover", "royal"}),
    ("٣٠ جم", {"ashwagandha"}),
    ("1 كيلو المختوم", {"makhtoum"}),
    # Every word, in any order, wherever it is written.
    ("العسل الاسود", {"black"}),
    ("البركه حبه", {"black-seed"}),
    ("عسل موالح", {"citrus"}),
    ("العروض ملكى", {"groom"}),
    ("سدر برسيم", set()),
    # Nonsense, and nothing but marks.
    ("قطقوطة", set()),
    ("zzzz", set()),
    ("عسل قطقوطة", set()),
    ("ـــ", set()),
])
def test_what_each_spelling_finds(api_client, place, words, expected):
    assert set(_find(api_client, place, words)) == expected


@both
def test_the_products_named_so_come_first(api_client, place, shelf):
    # The offer only mentions them; being newest and featured does not lift it over the name.
    Product.objects.filter(pk=shelf["groom"].pk).update(featured=True)
    for words, first in [("ملكي", "royal"), ("سدر", "sidr"), ("برسيم", "clover")]:
        assert _find(api_client, place, words)[0] == first


def test_the_shop_page_default_sort_keeps_names_first_and_a_price_sort_is_a_price_sort(api_client, shelf):
    Product.objects.filter(pk=shelf["groom"].pk).update(featured=True, price=Decimal("100.00"))
    # The storefront always sends its default sort, -units_sold.
    assert _find(api_client, SHOP, "ملكي", ordering="-units_sold") == ["royal", "groom"]
    assert _find(api_client, SHOP, "ملكي", ordering="recommended") == ["royal", "groom"]
    assert _find(api_client, SHOP, "ملكي", ordering="price") == ["groom", "royal"]
    assert _find(api_client, WINDOW, "ملكي", ordering="price") == ["groom", "royal"]


def test_what_matched_before_still_matches(api_client, shelf):
    black = shelf["black"]
    for place in (WINDOW, SHOP):
        assert _find(api_client, place, black.sku) == ["black"]
        assert _find(api_client, place, black.barcode) == ["black"]
        assert "sidr" in _find(api_client, place, "sidr")
    # The window reads English word forms and the brand; the shop page reads parts of a word.
    assert "sidr" in _find(api_client, WINDOW, "honeys")
    assert len(_find(api_client, WINDOW, black.brand.name)) == len(SHELF)
    assert _find(api_client, SHOP, "akhtou") == ["makhtoum"]
    assert _find(api_client, SHOP, '"حبة البركة"') == ["black-seed"]
    assert _find(api_client, SHOP, "%") == []


@both
def test_filters_and_paging_still_apply(api_client, place, shelf):
    assert _find(api_client, place, "ملكى", category="offers") == ["groom"]
    Product.objects.filter(pk=shelf["royal"].pk).update(published=False)
    assert _find(api_client, place, "ملكى") == ["groom"]
    pages = [_find(api_client, place, "عسل", page_size=3, page=n) for n in (1, 2)]
    assert [len(p) for p in pages] == [3, 3] and not set(pages[0]) & set(pages[1])


def test_a_blank_shop_search_is_the_whole_shelf(api_client):
    assert len(_find(api_client, SHOP, " ")) == len(SHELF)


def test_searching_costs_no_query_per_product(api_client):
    def queries(**params):
        with CaptureQueriesContext(connection) as captured:
            assert api_client.get(SHOP[0], params).json()["data"]["count"] == len(SHELF)
        return len(captured)

    queries()  # warm whatever the first request caches
    # Everything matches: the same page as no search at all, plus the one event.
    assert queries(search="ا") == queries() + 1


@both
def test_each_search_records_only_whether_it_found_nothing(api_client, place):
    _find(api_client, place, "اسود")
    _find(api_client, place, "قطقوطة")
    _find(api_client, place, "عسل", page_size=3, page=2)  # turning the page is not a new search
    api_client.get("/api/v1/products/")
    events = AnalyticsEvent.objects.order_by("pk")
    assert [e.metadata for e in events] == [{"found_nothing": False}, {"found_nothing": True}]
    assert {(e.event_type, e.session_key, e.user_id) for e in events} == {(AnalyticsEventType.SEARCH, "", None)}


@both
def test_a_recording_failure_never_breaks_the_search(api_client, place, monkeypatch):
    def broken(**kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr("apps.analytics.tasks.record_event_task.delay", broken)
    assert _find(api_client, place, "اسود") == ["black"]
