"""
Titles for the Google product feed, put together by rule from the product's
own fields. Nothing here is written by hand per product: a changed name,
ingredient or size changes the title by itself, and a missing field only makes
the title shorter.

Google's rules (https://support.google.com/merchants/answer/6324415): say what
the product is with the important words first, tell the sizes apart, name what
is in a bundle; no price, delivery, offer words or company name, 150 characters
at most. The brand at the end is the one printed on the label.

    عسل الموالح 1 كيلو - عسل نحل طبيعي 100% من زهر الموالح (البرتقال واليوسفي) - الريف
"""
import re

MAX_TITLE = 150
SEP = " - "

# Offer and delivery words Google does not allow in a title.
_PROMO = re.compile(
    r"^عرض\s+|شامل\s+(?:الشحن|التوصيل)|(?:ال)?(?:شحن|توصيل)\s+مجان\S*|(?:ب)?خصم(?:\s+\S+)?|لفترة\s+محدودة"
)
# «من 2.5 لـ 3 كيلو»: a size that is a range, sold at one price.
_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:لـ|إلى|الى|-|–)\s*(\d+(?:\.\d+)?)\s*(?:كيلو|كجم)")
_VOLUME = re.compile(r"\d+(?:\.\d+)?\s*(?:مل|لتر)")
_AMOUNT = re.compile(r"^((?:نص|ربع)\s+كيلو|\d*\s*كيلو|\d+\s*جم)\s+(?=\S)")
_PARENTHESES = re.compile(r"\s*\([^)]*\)")


def weight_range(variant):
    """(low, high) in kilos when the size is sold as a range, else None."""
    found = _RANGE.search(variant.name_suffix or "")
    return found.groups() if found else None


def _size(variant) -> str:
    """The size in the words of the shop's own size buttons."""
    between = weight_range(variant)
    if between:
        return "من {} لـ {} كيلو".format(*between)
    grams = variant.weight_grams
    if not grams:
        volume = _VOLUME.search(variant.name_suffix or "")
        return volume.group(0) if volume else ""
    if grams == 500:
        return "نص كيلو (500 جم)"
    if grams >= 1000 and grams % 1000 == 0:
        return f"{grams // 1000} كيلو"
    return f"{grams} جم"


def _words(text) -> set:
    """Words to compare by, without the article: «القصب» and «قصب» are one."""
    return {re.sub(r"^(?:وال|بال|ال)", "", w) for w in re.findall(r"[^\W_]+", text or "")}


def _clean_name(product) -> str:
    name = " ".join((product.name_ar or "").split())
    return " ".join(_PROMO.sub(" ", name).split()) or name


def bundle_contents(product) -> list:
    """What a bundle holds: the list under «العرض فيه:» in its description."""
    items, inside = [], False
    for line in (product.description or "").splitlines():
        line = line.strip()
        if not inside:
            inside = line.endswith("فيه:")
        elif line.startswith("-"):
            entry = re.sub(r"^هدية\s*:\s*", "", line.lstrip("- ").strip())
            items.append(entry.split(":")[0].strip())
        elif line:
            break
    return items if len(items) > 1 else []


def _bundle_text(items) -> str:
    amounts = {m.group(1) if (m := _AMOUNT.match(i)) else "" for i in items}
    if len(amounts) == 1 and (amount := amounts.pop()):
        return " + ".join(_AMOUNT.sub("", i) for i in items) + f"، {amount} من كل نوع"
    return " + ".join(items)


def _ingredients(product) -> list:
    text = (product.food_metadata or {}).get("ingredients")
    if not isinstance(text, str):
        return []
    return [p.strip() for p in re.split(r"[،؛,]", _PARENTHESES.sub("", text)) if p.strip()]


def _alias(product, known) -> str:
    """The other name people use, when the product's search title gives one in
    brackets: «شمع العسل (شهد العسل)»."""
    found = re.search(r"\(([^)\d]{3,30})\)", product.seo_title or "")
    if not found or _PROMO.search(found.group(1)) or not _words(found.group(1)) - known:
        return ""
    return found.group(1).strip()


def _join(lead, middle, tail) -> str:
    return SEP.join(p for p in (lead, middle, tail) if p)


def item_title(product, variant, *, brand: str, honey: bool) -> str:
    name = _clean_name(product)
    tail = "" if _words(brand) <= _words(name) else brand

    contents = bundle_contents(product)
    if contents:
        # The bundle's own name comes last, and only when it is a name rather
        # than an offer line («عرض العريس») or the shop's name («جرّب الريف»).
        own = name if tail and name == " ".join((product.name_ar or "").split()) else ""
        text = _bundle_text(contents)
        for title in (_join(text, own, brand), _join(text, "", brand), text):
            if len(title) <= MAX_TITLE:
                return title

    if variant.weight_grams:
        name = re.sub(r"^كيلو\s+", "", name)
    parts = _ingredients(product)
    if parts and parts[0].startswith(name) and len(parts) == 1:
        name = parts[0]  # «عسل أسود» → «عسل أسود طبيعي 100% من قصب السكر»
    known = _words(name)

    if len(parts) == 1:
        # One ingredient: worth saying when it adds more than a word.
        detail = parts if len(_words(parts[0]) - known) > 1 else []
        nectar = (product.honey_metadata or {}).get("floral_source")
        if honey and detail and isinstance(nectar, str) and nectar.startswith("زهر"):
            detail = [f"{parts[0]} من {nectar}"]
    elif parts:
        detail = parts
    else:
        detail = ["عسل نحل"] if honey and re.match(r"(?:ال)?عسل\s", name) else []

    alias = _alias(product, known | _words(" ".join(detail)))
    lead = " ".join(p for p in (name, f"({alias})" if alias else "", _size(variant)) if p)
    # Too long: ingredients drop off whole, from the end. A title never lists
    # half an ingredient.
    while detail and len(_join(lead, "، ".join(detail), tail)) > MAX_TITLE:
        detail = detail[:-1]
    title = _join(lead, "، ".join(detail), tail)
    return title if len(title) <= MAX_TITLE else title[:MAX_TITLE].rsplit(" ", 1)[0]
