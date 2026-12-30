"""
Google Merchant Center product feed.

    GET /api/v1/feeds/google-merchant.xml

RSS 2.0 with the `g:` namespace, one <item> per purchasable size (an active
variant of an active, published product). Merchant Center fetches it on a
schedule, so the body is cached for a while per host; prices and stock in the
feed may therefore trail the shop by up to FEED_CACHE_SECONDS.

Links point at the storefront's canonical host (CANONICAL_STOREFRONT_URL, else
FRONTEND_URL, through apps.core.frontend_links, never the request host), so
Merchant Center does not meet a redirect. Image links are built the way the product API builds
them (absolute URLs from the request), because the media files are served by
the API side and the storage backend may already hand out absolute URLs.
"""
import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from types import SimpleNamespace

from django.core.cache import cache
from django.http import HttpResponse
from django.utils.html import strip_tags
from django.views.decorators.http import require_GET

from apps.catalog.feed_titles import _clean_name, _words, item_title, weight_range
from apps.catalog.models import VideoProvider
from apps.catalog.views import _published_products
from apps.core.frontend_links import canonical_storefront_url
from apps.inventory.services import get_or_create_item
from apps.shipping.services import uniform_free_shipping_threshold

G_NS = "http://base.google.com/ns/1.0"
ET.register_namespace("g", G_NS)

FEED_CACHE_SECONDS = 30 * 60
FEED_CACHE_KEY = "feeds:google-merchant:v4:{host}"

BRAND = "الريف"
SHOP_DESCRIPTION = "عسل نحل طبيعي ومنتجات النحل من الريف"
# Google's taxonomy path for honey. Given as text: Merchant Center accepts the
# full path as well as the numeric id, and the text cannot point at the wrong
# node.
GOOGLE_PRODUCT_CATEGORY = "Food, Beverages & Tobacco > Food Items > Condiments & Sauces > Honey"
OIL_PRODUCT_CATEGORY = "Food, Beverages & Tobacco > Food Items > Cooking & Baking Ingredients > Cooking Oils"
# A description shorter than this is padded with the facts the product page
# states anyway (size, the under-one-year honey note), because Merchant Center
# flags thin descriptions as missing details and shows the item less.
THIN_DESCRIPTION = 120
# What Google does not want in a description: links, prices, delivery, payment
# and dates (support.google.com/merchants/answer/6324468).
_NOT_THE_PRODUCT = re.compile(
    r"https?://|ج\.م|شحن|توصيل|بنوصّل|الدفع|لفترة محدودة|العرض لحد|في الجدول"
    # Orders, prices without a number, other products and other pages of the site.
    r"|كلّمنا قبل الطلب|بيتقال في السوق|في سعره|بتقارن السعر|قارن سعر|أنسب لها|المتاح في الريف|الأسئلة الشائعة"
)
INFANT_NOTE = "العسل مش مناسب للأطفال أقل من سنة."
SHIPPING_COUNTRY = "EG"

MAX_DESCRIPTION = 5000
MAX_ADDITIONAL_IMAGES = 10
# Google reads at most ten videos of 6 to 240 seconds for one product.
MAX_VIDEOS = 10
MIN_VIDEO_SECONDS, MAX_VIDEO_SECONDS = 6, 240

# Characters XML 1.0 cannot carry at all (escaping does not help with these).
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _clean(text) -> str:
    return _XML_ILLEGAL.sub("", str(text or "")).strip()


def _g(parent, tag, text):
    el = ET.SubElement(parent, f"{{{G_NS}}}{tag}")
    el.text = _clean(text)
    return el


def _money(money) -> str:
    amount = Decimal(money.amount).quantize(Decimal("0.01"))
    return f"{amount} {money.currency}"


def _size_label(variant) -> str:
    between = weight_range(variant)
    if between:
        return "من {} لـ {} كجم".format(*between)
    grams = variant.weight_grams
    if grams:
        if grams >= 1000 and grams % 1000 == 0:
            return f"{grams // 1000} كجم"
        return f"{grams} جم"
    return variant.name_suffix or ""


# «من 2.5 لـ 3 كيلو»: sold by the piece, so there is no exact weight to price by.
_WEIGHT_RANGE = re.compile(r"\d\s*(?:لـ|إلى|الى|-|–)\s*\d")
_VOLUME = re.compile(r"(\d+)\s*مل")
# A 30 g jar priced per kilo helps nobody, so small jars give no unit price.
MIN_UNIT_PRICE_GRAMS = 100


def _unit_pricing(variant):
    """
    (measure, base) for Google's price per kilo or litre, or None.
    Google does the sum itself, from the price actually charged
    (support.google.com/merchants/answer/6324455 and /6324490).
    """
    suffix = variant.name_suffix or ""
    if variant.weight_grams:
        if variant.weight_grams < MIN_UNIT_PRICE_GRAMS or _WEIGHT_RANGE.search(suffix):
            return None
        return f"{variant.weight_grams} g", "1 kg"
    volume = _VOLUME.search(suffix)
    return (f"{int(volume.group(1))} ml", "1 l") if volume else None


def _flat_shipping_price():
    """
    The one delivery fee the shop charges everywhere, or None.

    Shipping is priced per zone and method (apps.shipping). Merchant Center
    gets a country-wide price only when every active, non-pickup rate is the
    same flat (or free) amount; anything else would advertise a fee some
    shoppers do not pay, so the attribute is left out and Merchant Center
    falls back to the account-level shipping settings.
    """
    from apps.shipping.models import RateCalculationType, ShippingMethodType, ShippingRate

    rates = ShippingRate.objects.filter(
        is_active=True, zone__is_active=True, method__is_active=True,
    ).exclude(method__method_type=ShippingMethodType.PICKUP)
    prices = set()
    for rate in rates:
        if rate.calculation_type == RateCalculationType.FREE:
            prices.add(("0.00", str(rate.base_price.currency)))
        elif rate.calculation_type == RateCalculationType.FLAT:
            prices.add((str(Decimal(rate.base_price.amount).quantize(Decimal("0.01"))), str(rate.base_price.currency)))
        else:
            return None
    if len(prices) != 1:
        return None
    amount, currency = prices.pop()
    return f"{amount} {currency}"


def _is_offer_design(image) -> bool:
    """The shop's offer designs carry a price and «شحن مجاني»; their files are
    all named `offer-…`."""
    return image.image.name.rsplit("/", 1)[-1].startswith("offer-")


def _is_text_card(image) -> bool:
    """The jar beside a panel of text («المكونات والمميزات…»), told by its alt text."""
    return "مكونات" in (image.alt_text or "")


def _clean_photos(images):
    """
    Google wants a photo of the product alone: no price, delivery offer or
    added text, on the main image or the extra ones
    (support.google.com/merchants/answer/6324350 and /6324370). Offer designs
    and text cards are left out here, and stay on the site. A product with no
    clean photo keeps what it has, because an item without an image is dropped.
    """
    return [i for i in images if not _is_offer_design(i) and not _is_text_card(i)] or images


def _images_for(product, variant):
    """
    The size's own photos first, then the product's shared ones.

    A size with neither (its product's photos were all attached to another
    size) falls back to the product's other photos, as the product page does
    when that size is picked: the same honey in its other jar is a truer
    picture than no item at all, and Merchant Center drops an item without an
    image.
    """
    images = list(product.images.all())
    key = lambda i: (not i.is_primary, i.sort_order, i.pk)  # noqa: E731
    own = [i for i in images if i.variant_id == variant.id]
    shared = [i for i in images if i.variant_id is None]
    if own or shared:
        return _clean_photos(sorted(own, key=key) + sorted(shared, key=key))
    return _clean_photos(sorted(images, key=key))


def _video_links(product) -> list[str]:
    """
    The product's videos (Django admin: product > videos) as Merchant Center takes
    them: a public YouTube link or the video file itself. A Vimeo link is a page
    with a player, which Google refuses, and a length known to be outside its
    limits would only add a warning, so both are left out.
    """
    links = []
    for video in sorted(product.videos.all(), key=lambda v: (v.sort_order, v.pk)):
        seconds = video.duration_seconds
        if video.provider == VideoProvider.VIMEO:
            continue
        if seconds is not None and not MIN_VIDEO_SECONDS <= seconds <= MAX_VIDEO_SECONDS:
            continue
        links.append(video.video_url)
    return links[:MAX_VIDEOS]


# Names with «عسل» that are not bee honey: «عسل أسود» is sugar-cane molasses.
# Oil and ashwagandha sit in the «honey» category but are not honey either.
NOT_HONEY_WORDS = ("زيت", "عسل أسود", "عسل اسود", "أشواج", "اشواج")
# Words that make a bundle a honey bundle when its name has no «عسل»
# («٢ كيلو برسيم»).
HONEY_WORDS = ("عسل", "شمع", "برسيم", "موالح", "سدر")
# Categories that hold honey mixes and honey bundles («المختوم الفلسطيني»).
HONEY_MIX_CATEGORIES = {"offers", "mixtures"}


def _ships_free(variant, threshold) -> bool:
    """
    True when one unit of this size, ordered alone, is delivered free to every
    governorate: its price reaches the shop-wide free-delivery threshold, or a
    free-delivery promotion covers it right now. The promotion is asked the way
    checkout asks it, so the feed never promises what the cart would not give.
    """
    if threshold is not None and variant.price.currency == threshold.currency and variant.price >= threshold:
        return True
    from apps.promotions.services import compute_promotions_for_items

    line = SimpleNamespace(
        variant=variant, quantity=1, unit_price_snapshot=variant.price, line_total=variant.price,
    )
    return compute_promotions_for_items([line], str(variant.price.currency))[2]


def _is_bundle(product) -> bool:
    """An offer sold as one product. Some sit under «honey» rather than
    «offers» («عرض العريس», «عرض العيلة»), so the name and slug count too."""
    name = (product.name_ar or "").strip()
    return name.startswith("عرض") or (product.slug or "").endswith("-offer")


def _is_honey(product) -> bool:
    name = product.name_ar or ""
    if any(word in name for word in NOT_HONEY_WORDS):
        return False
    if any(word in name for word in HONEY_WORDS):
        return True
    category = getattr(product, "category", None)
    return getattr(category, "slug", "") in HONEY_MIX_CATEGORIES or _is_bundle(product)


def _size_options(variants) -> dict:
    """
    {variant pk: size} in the words of the product page's size buttons, when a
    product has several sizes that can all be told apart; else {}
    (support.google.com/merchants/answer/17085214).
    """
    options = {v.pk: _clean(v.name_suffix) or _size_label(v) for v in variants}
    if len(options) < 2 or not all(options.values()) or len(set(options.values())) != len(options):
        return {}
    return options


def _google_category(product) -> str:
    """Honey's node for honey, comb, honey mixes and honey bundles, cooking
    oils for oil, else none («عسل أسود» included): a wrong node hurts more
    than a missing one (Google infers it)."""
    if _is_honey(product):
        return GOOGLE_PRODUCT_CATEGORY
    if "زيت" in (product.name_ar or ""):
        return OIL_PRODUCT_CATEGORY
    return ""


def _about_the_product(text: str) -> str:
    """
    The description without the sentences that are about the shop: whole
    sentences go, never part of one, together with a question or heading left
    without its answer. Allergy and under-one-year notes stay.
    """
    kept = []
    for line in filter(None, map(str.strip, text.splitlines())):
        good = []
        for sentence in re.split(r"(?<=[.؟!])\s+", line):
            if not _NOT_THE_PRODUCT.search(sentence):
                good.append(sentence)
            elif good and good[-1].endswith("؟"):
                good.pop()
        if good:
            kept.append(" ".join(good))
        elif kept and kept[-1].endswith(":") and not line.startswith("-"):
            kept.pop()  # a heading with nothing left under it
    return "\n".join(kept)


def _spec_line(product, variant, own: str) -> str:
    """
    Net weight, ingredients, nectar, packaging and origin of this size, from the
    product record. Google wants the details that define the product, and a
    description of its own for each size (support.google.com/merchants/answer/6324468).
    Ingredients the text already names are not said twice.
    """
    from apps.catalog.feed_details import PACKAGING, _text

    food, about = product.food_metadata or {}, product.honey_metadata or {}
    between, label = weight_range(variant), _size_label(variant)
    facts = []
    if between:
        facts.append(("الوزن", label))
    elif variant.weight_grams:
        facts.append(("الوزن الصافي", label))
    elif _VOLUME.search(label):
        facts.append(("الحجم", label))
    ingredients = _text(food.get("ingredients")).rstrip(".")
    if ingredients and not all(p.strip() in own for p in re.split(r"[،؛]", re.sub(r"[()]", "،", ingredients))):
        facts.append(("المكونات", ingredients))
    nectar = _text(about.get("floral_source"))
    if nectar.startswith("زهر"):
        facts.append(("مصدر الرحيق", nectar))
    facts.append(("العبوة", PACKAGING.get(product.packaging_type or "", "")))
    facts.append(("المنشأ", _text(about.get("origin"))))
    return " ".join(f"{name}: {value}." for name, value in facts if value)


def _with_facts(product, variant, own: str) -> str:
    """The product's name if the opening line lacks it, the opening line, the facts, the rest."""
    first, _, rest = own.partition("\n")
    name = _clean_name(product)
    if not all(word in first for word in _words(name)):
        first = f"{name}. {first}".strip()
    return "\n".join(part for part in (first, _spec_line(product, variant, own), rest) if part)


def _description(product, own: str, label: str) -> str:
    """The shop's own text, padded with page facts only when it is thin."""
    if len(own) >= THIN_DESCRIPTION:
        return f"{own}\n{INFANT_NOTE}" if _is_honey(product) and "أقل من سنة" not in own else own
    lead = (own or product.name_ar or "").strip()
    if lead and lead[-1] not in ".!؟?":
        lead += "."
    parts = [lead]
    if label:
        parts.append(f"العبوة: {label}.")
    if _is_honey(product):
        parts.append(INFANT_NOTE)
    return " ".join(p.strip() for p in parts if p and p.strip())


def _add_facts(item, product):
    """The product's own facts as Google's detail table and highlight lines."""
    from apps.catalog.feed_details import product_details, product_highlights

    for name, value in product_details(product, honey=_is_honey(product)):
        detail = _g(item, "product_detail", "")
        _g(detail, "section_name", "عن المنتج")
        _g(detail, "attribute_name", name)
        _g(detail, "attribute_value", value)
    for line in product_highlights(product):
        _g(item, "product_highlight", line)


def _category_path(category) -> str:
    if category is None:
        return ""
    return " > ".join(c.name_ar or c.name_en for c in category.get_ancestors(include_self=True))


def build_feed(request) -> bytes:
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = BRAND
    ET.SubElement(channel, "link").text = canonical_storefront_url("/")
    ET.SubElement(channel, "description").text = SHOP_DESCRIPTION

    shipping_price = _flat_shipping_price()
    free_from = uniform_free_shipping_threshold()
    category_paths = {}

    for product in _published_products().prefetch_related("videos").order_by("pk"):
        variants = sorted(
            (v for v in product.variants.all() if v.is_active),
            key=lambda v: (v.sort_order, v.pk),
        )
        many_sizes = len(variants) > 1
        own = _clean(strip_tags(product.description or product.seo_description or product.short_description or ""))
        own = _about_the_product(own)
        google_category = _google_category(product)
        videos = _video_links(product)
        if product.category_id not in category_paths:
            category_paths[product.category_id] = _category_path(product.category)
        size_options = _size_options(variants)

        for variant in variants:
            images = _images_for(product, variant)
            if not images:
                # Merchant Center rejects an item without an image.
                continue

            title = item_title(product, variant, brand=BRAND, honey=_is_honey(product))
            query = {"size": variant.weight_grams} if many_sizes and variant.weight_grams else {}

            item = ET.SubElement(channel, "item")
            _g(item, "id", variant.sku)
            _g(item, "item_group_id", product.sku or product.pk)
            ET.SubElement(item, "title").text = _clean(title)
            ET.SubElement(item, "description").text = _clean(_description(
                product, _with_facts(product, variant, own) if len(own) >= THIN_DESCRIPTION else own, _size_label(variant),
            ))[:MAX_DESCRIPTION]
            ET.SubElement(item, "link").text = canonical_storefront_url(f"/product/{product.slug}", **query)
            _g(item, "image_link", request.build_absolute_uri(images[0].image.url))
            for extra in images[1 : 1 + MAX_ADDITIONAL_IMAGES]:
                _g(item, "additional_image_link", request.build_absolute_uri(extra.image.url))
            for video_url in videos:
                _g(item, "video_link", video_url)

            in_stock = not get_or_create_item(variant).is_out_of_stock
            _g(item, "availability", "in_stock" if in_stock else "out_of_stock")

            compare = variant.compare_at_price
            if compare is not None and compare.amount > variant.price.amount:
                _g(item, "price", _money(compare))
                _g(item, "sale_price", _money(variant.price))
            else:
                _g(item, "price", _money(variant.price))

            _g(item, "brand", BRAND)
            _g(item, "condition", "new")
            if size_options:
                _g(item, "item_group_title", _clean(product.name_ar)[:150])
                option = _g(item, "variant_option", "")
                _g(option, "name", "size")
                _g(option, "value", size_options[variant.pk])
            if google_category:
                _g(item, "google_product_category", google_category)
            if category_paths[product.category_id]:
                _g(item, "product_type", category_paths[product.category_id])
            if variant.weight_grams:
                _g(item, "product_weight", f"{variant.weight_grams} g")
            unit_pricing = _unit_pricing(variant)
            if unit_pricing:
                _g(item, "unit_pricing_measure", unit_pricing[0])
                _g(item, "unit_pricing_base_measure", unit_pricing[1])
            size = _size_label(variant)
            if size:
                _g(item, "size", size)
            delivery = f"0.00 {variant.price.currency}" if _ships_free(variant, free_from) else shipping_price
            if delivery:
                shipping = _g(item, "shipping", "")
                _g(shipping, "country", SHIPPING_COUNTRY)
                _g(shipping, "price", delivery)
            # Barcodes here are internal EAN-13s generated by the shop
            # (apps.catalog.codes), not registered GTINs.
            _g(item, "identifier_exists", "no")
            _add_facts(item, product)

    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


@require_GET
def google_merchant_feed(request):
    key = FEED_CACHE_KEY.format(host=request.get_host())
    body = cache.get(key)
    if body is None:
        body = build_feed(request)
        cache.set(key, body, FEED_CACHE_SECONDS)
    response = HttpResponse(body, content_type="application/xml; charset=utf-8")
    response["Cache-Control"] = f"public, max-age={FEED_CACHE_SECONDS}"
    return response
