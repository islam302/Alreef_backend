"""
Facts for the Google product feed, read from the product's own fields:

* product_detail: a small table (ingredients, nectar source, origin, storage…)
  https://support.google.com/merchants/answer/9218260
* product_highlight: two to six short lines about taste, colour and use, taken
  whole from the product's description
  https://support.google.com/merchants/answer/9216100

Google asks for facts about this product only: no price, delivery, shop name,
links or other products, 150 characters each. A line that says any of that is
skipped, and a product with fewer than two good lines gives none.
"""
import re

MAX_CHARS = 150
MAX_HIGHLIGHTS = 6
MIN_HIGHLIGHTS = 2  # Google refuses a product with one.

PACKAGING = {"jar": "برطمان", "bottle": "زجاجة", "box": "صندوق", "can": "علبة", "bag": "كيس", "pouch": "كيس"}

# The parts of a description that describe the product itself: a paragraph
# under one of these headings, or one that opens with the word.
_ABOUT = re.compile(r"^(?:طعمه|لونه|قوامه|ألوانها|بيتاكل|بتتاكل|المواصفات)")
_SKIP = re.compile(
    r"https?://|ج\.م|جنيه|سعر|شحن|توصيل|بنوصّل|محافظ|الريف|عندنا|كلّمنا|اسأل|يسأل|حساسية|دكتور|مريض|أطفال|الرضيع|السكر|غش|الجدول"
)
# Other honeys: a highlight never compares. A name the product has itself is fine.
_KINDS = ("برسيم", "موالح", "سدر", "ينسون", "حبة البركة")


def _split(text, limit=MAX_CHARS) -> list:
    """A list too long for one line goes on a second one, never cut mid-item."""
    lines, current = [], ""
    for piece in re.split(r"(?<=[،؛])\s+", text.strip()):
        if current and len(current) + 1 + len(piece) > limit:
            lines.append(current.rstrip("،؛ "))
            current = ""
        current = f"{current} {piece}".strip()
    if current:
        lines.append(current)
    return [line for line in lines if len(line) <= limit]


def _text(value) -> str:
    if isinstance(value, (list, tuple)):
        value = "، ".join(str(v) for v in value if v)
    return " ".join(value.split()) if isinstance(value, str) else ""


def product_details(product, *, honey: bool) -> list:
    """(name, value) pairs. Only what the product record states."""
    food, about = product.food_metadata or {}, product.honey_metadata or {}
    rows = []

    ingredients = _split(_text(food.get("ingredients")))
    rows += [("المكونات" if n == 0 else "باقي المكونات", line) for n, line in enumerate(ingredients)]
    nectar = _text(about.get("floral_source"))
    if nectar.startswith("زهر"):  # A bundle keeps its list of honeys here.
        rows.append(("مصدر الرحيق", nectar))
    rows.append(("المنشأ", _text(about.get("origin"))))
    rows.append(("مسببات الحساسية", _text(food.get("allergens"))))
    rows.append(("العبوة", PACKAGING.get(product.packaging_type or "", "")))
    storage = _text(food.get("storage_instructions"))
    while len(storage) > MAX_CHARS:  # whole sentences only
        storage = " ".join(_sentences(storage)[:-1])
    rows.append(("الحفظ", storage))
    if honey:
        rows.append(("الأطفال أقل من سنة", "العسل مش مناسب ليهم"))
    return [(name, value) for name, value in rows if value and len(value) <= MAX_CHARS]


def _sentences(text) -> list:
    return [s.strip() for s in re.split(r"(?<=[.؟!])\s+(?=[^\d])", text) if s.strip()]


def _good(line, name) -> bool:
    if not 16 <= len(line) <= MAX_CHARS or _SKIP.search(line):
        return False
    return not any(kind in line and kind not in name for kind in _KINDS)


def product_highlights(product) -> list:
    name, lines, bullets, inside, heading = product.name_ar or "", [], [], False, ""

    def add(text, whole=False):
        # «بيتاكل مع إيه: على الزبادي…» → «بيتاكل على الزبادي…», and a list of
        # «- …» lines reads as one line after its heading.
        if re.match(r"(?:على|في|مع)\s", text) and heading:
            text = f"{heading.split()[0]} {text}"
        elif whole:
            text = f"{heading}: {text}"
        lines.append(re.sub(r"^و(?=(?:لونه|طعمه|طعمها|قوامه|في|هو|كمان)\s)", "", text))

    def close():
        if bullets:
            add("، ".join(bullets), whole=True)
            bullets.clear()

    paragraphs = [p.strip() for p in (product.description or "").splitlines() if p.strip()]
    for number, line in enumerate(paragraphs):
        if line.endswith(":") and len(line) < 60:
            close()
            inside, heading = bool(_ABOUT.match(line)), line.rstrip(": ")
        elif line[0] in "-•":
            if inside:
                bullets.append(line.lstrip("-• ").rstrip("."))
        else:
            close()
            if inside or number == 0 or _ABOUT.match(line):
                for sentence in _sentences(line):
                    add(sentence)
            heading, inside = "", False
    close()

    good = [" ".join(line.rstrip(".").split()) for line in lines]
    good = [line for n, line in enumerate(good) if _good(line, name) and line not in good[:n]]
    return good[:MAX_HIGHLIGHTS] if len(good) >= MIN_HIGHLIGHTS else []
