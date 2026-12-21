"""
The reorder perk: one personal code for a past buyer, sent on WhatsApp.

    RE-AHMED-482 — 90 EGP off an order of 500 EGP or more, one use,
    valid 14 days from the moment it is made.

Staff make one from the dashboard (POST /admin-api/coupons/reorder/) when the
D21/D35 reorder nudge goes out. The code carries the buyer's first name,
transliterated to Latin so it can be typed on any keyboard, and three random
digits — never the phone number.

What it inherits from every coupon (apps.coupons.services), so nothing extra
is enforced here:
- offers never count toward it (`is_offer`), like every code;
- an order carries one code, so it can never be combined with WELCOME.

It has no owner: the buyer may order as a guest, and a personal coupon with an
owner answers "invalid" to anyone not signed in to that account. One use in
total (`usage_limit=1`) is what keeps it personal.
"""

import re
import secrets
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from djmoney.money import Money

from apps.coupons.models import Coupon, CouponDiscountType

PREFIX = "RE"
AMOUNT = Decimal("90")
MINIMUM_ORDER = Decimal("500")
LIFETIME = timedelta(days=14)
NAME_MAX = 8
FALLBACK_NAME = "ALREEF"

# The spellings Egyptians write their own names with, for the common ones;
# anything else goes letter by letter below.
_NAMES = {
    "محمد": "MOHAMED", "احمد": "AHMED", "محمود": "MAHMOUD", "مصطفى": "MOSTAFA", "مصطفي": "MOSTAFA",
    "علي": "ALI", "على": "ALI", "عمر": "OMAR", "عمرو": "AMR", "يوسف": "YOUSEF", "ابراهيم": "IBRAHIM",
    "اسلام": "ISLAM", "حسن": "HASSAN", "حسين": "HUSSEIN", "خالد": "KHALED", "كريم": "KARIM",
    "طارق": "TAREK", "عبدالله": "ABDALLAH", "عبدالرحمن": "ABDO", "هشام": "HESHAM", "وليد": "WALID",
    "ياسر": "YASSER", "سامح": "SAMEH", "شريف": "SHERIF", "ايمن": "AYMAN", "هاني": "HANY", "هانى": "HANY",
    "فاطمة": "FATMA", "فاطمه": "FATMA", "مريم": "MARIAM", "نورا": "NORA", "نور": "NOUR", "سارة": "SARA",
    "ساره": "SARA", "منى": "MONA", "مني": "MONA", "هدى": "HODA", "هدي": "HODA", "اية": "AYA", "ايه": "AYA",
    "اسماء": "ASMAA", "اميرة": "AMIRA", "اميره": "AMIRA", "اسراء": "ESRAA", "دينا": "DINA", "رانيا": "RANIA",
    "ياسمين": "YASMIN", "هبة": "HEBA", "هبه": "HEBA", "شيماء": "SHAIMAA", "نادية": "NADIA", "ناديه": "NADIA",
    "سلمى": "SALMA", "سلمي": "SALMA", "رحاب": "REHAB", "ام": "OM",
}

_LETTERS = {
    "ا": "A", "أ": "A", "إ": "E", "آ": "A", "ء": "", "ؤ": "O", "ئ": "E", "ب": "B", "ت": "T", "ث": "TH",
    "ج": "G", "ح": "H", "خ": "KH", "د": "D", "ذ": "Z", "ر": "R", "ز": "Z", "س": "S", "ش": "SH", "ص": "S",
    "ض": "D", "ط": "T", "ظ": "Z", "ع": "A", "غ": "GH", "ف": "F", "ق": "K", "ك": "K", "ل": "L", "م": "M",
    "ن": "N", "ه": "H", "ة": "A", "و": "O", "ي": "Y", "ى": "A", "پ": "P", "چ": "G", "ڤ": "V", "گ": "G",
}
# Harakat, tatweel and other marks that carry no letter.
_MARKS = re.compile(r"[\u064B-\u065F\u0670\u0640]")


def _normalise_arabic(word: str) -> str:
    word = _MARKS.sub("", word)
    return re.sub("[أإآ]", "ا", word)


def latin_first_name(name: str) -> str:
    """'أحمد سامي' -> 'AHMED'; 'Sara Ali' -> 'SARA'; '' or digits only -> 'ALREEF'."""
    words = (name or "").split()
    first = words[0] if words else ""
    # "عبد الله" is one name written as two words.
    if first in {"عبد", "ابو", "أبو"} and len(words) > 1:
        first = first + words[1]
    plain = _normalise_arabic(first)
    if plain in _NAMES:
        latin = _NAMES[plain]
    else:
        latin = "".join(_LETTERS.get(ch, ch) for ch in first)
    latin = re.sub(r"[^A-Z]", "", latin.upper())[:NAME_MAX]
    return latin or FALLBACK_NAME


def _code_for(first: str) -> str:
    return f"{PREFIX}-{first}-{secrets.randbelow(900) + 100}"


def create_reorder_coupon(*, name: str, order_number: str = "", currency: str = "EGP", attempts: int = 30) -> Coupon:
    """Make one reorder code. Retries on a taken code; never returns a duplicate."""
    first = latin_first_name(name)
    now = timezone.now()
    label = f"Reorder perk for {(name or '').strip()[:80] or first}"
    if order_number:
        label += f" ({order_number[:30]})"
    for _ in range(attempts):
        code = _code_for(first)
        if Coupon.objects.filter(code__iexact=code).exists():
            continue
        try:
            with transaction.atomic():
                return Coupon.objects.create(
                    code=code,
                    description=label[:255],
                    discount_type=CouponDiscountType.FIXED_AMOUNT,
                    fixed_amount_value=Money(AMOUNT, currency),
                    minimum_order_amount=Money(MINIMUM_ORDER, currency),
                    start_date=now,
                    expiration_date=now + LIFETIME,
                    usage_limit=1,
                    per_user_limit=1,
                    is_active=True,
                )
        except IntegrityError:
            # Taken between the check and the insert: draw again.
            continue
    raise RuntimeError("Could not find a free reorder code; try again.")
