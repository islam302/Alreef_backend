"""
Search that forgives normal Arabic spelling.

People type «اسود», «البركه» and «الملكى» for «أسود», «البركة» and «الملكي».
Both sides are folded to one spelling before they are compared: the typed words
here, the shop's text inside Postgres (TRANSLATE), so filtering and paging stay
in the database.
"""
import logging
from functools import reduce
from operator import and_

from django.db.models import Case, F, Func, IntegerField, Q, TextField, Value, When
from rest_framework.filters import SearchFilter

logger = logging.getLogger(__name__)

_LETTERS = "أإآٱةى" + "٠١٢٣٤٥٦٧٨٩" + "۰۱۲۳۴۵۶۷۸۹"
_FOLDED = "ااااهي" + "0123456789" * 2
# Tatweel, tashkeel and the small alef: marks that carry no letter.
_MARKS = "\u0640\u0670" + "".join(map(chr, range(0x064B, 0x0660)))
_TABLE = str.maketrans(_LETTERS, _FOLDED, _MARKS)

NAME_FIELDS = ["name_en", "name_ar"]
TEXT_FIELDS = [*NAME_FIELDS, "short_description", "description", "category__name_en", "category__name_ar"]


def fold_word(word: str) -> str:
    # Nothing but marks is kept as typed: it finds nothing, not everything.
    folded = word.translate(_TABLE) or word
    # «الملكي» and «ملكي» are one word. What is left must still be a word:
    # «الف» does not become «ف».
    return folded[2:] if folded.startswith("ال") and len(folded) >= 5 else folded


def fold_words(words) -> list[str]:
    return list(dict.fromkeys(fold_word(word) for word in words if word))


def every_word_in(field: str, words: list[str]) -> Q:
    return reduce(and_, (Q(**{f"{field}__icontains": word}) for word in words))


def _folded(fields):
    text = Func(Value("\n"), *map(F, fields), function="CONCAT_WS", output_field=TextField())
    # TRANSLATE drops the letters that have no counterpart: the marks.
    return Func(text, Value(_LETTERS + _MARKS), Value(_FOLDED), function="TRANSLATE", output_field=TextField())


def with_search_text(queryset, words: list[str]):
    """Adds `search_text` to match on, and `name_match` to put the products named so first."""
    return queryset.alias(search_text=_folded(TEXT_FIELDS), search_name=_folded(NAME_FIELDS)).annotate(
        name_match=Case(
            When(every_word_in("search_name", words), then=Value(1)), default=Value(0), output_field=IntegerField(),
        ),
    )


class SpellingSearchFilter(SearchFilter):
    """`?search=` with the typed words folded; the view searches `search_text`."""

    def get_search_terms(self, request):
        return fold_words(super().get_search_terms(request))

    def filter_queryset(self, request, queryset, view):
        words = self.get_search_terms(request)
        if not words:
            return queryset
        return super().filter_queryset(request, with_search_text(queryset, words), view)


def record_search(page) -> None:
    """
    Count one search and whether it found nothing. Never the words typed, nor who
    typed them: a search can hold a name or a phone number. Turning to a later
    page is not a new search.
    """
    from apps.analytics.models import AnalyticsEventType
    from apps.analytics.services import track

    if page.number > 1:
        return
    try:
        track(event_type=AnalyticsEventType.SEARCH, metadata={"found_nothing": page.paginator.count == 0})
    except Exception:  # noqa: BLE001 - never let counting break the search
        logger.warning("search was not counted", exc_info=True)
