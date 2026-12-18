"""
Where the period's orders came from — the dashboard's «مصادر الطلبات» report.

Three answers per order: the channel of the visit that bought (`source`), the
channel of the first visit (`first_source`), and what the customer said
(`heard_from`). The AI buckets separate the three ways an AI assistant can
earn a sale, each order counted in the first that applies:

    link         came through an AI link on the visit that bought
    first_visit  first came through an AI link, bought on a later visit
    name_search  said ChatGPT / another AI, with no AI link on either visit

Orders are counted by the store's local date and exclude cancelled and
returned ones. Revenue is grand_total, as exact decimal strings.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.utils import timezone

from .models import HeardFrom, Order, OrderSource, OrderStatus

EXCLUDED = (OrderStatus.CANCELLED, OrderStatus.RETURNED)
AI_ANSWERS = {HeardFrom.CHATGPT, HeardFrom.OTHER_AI}
ZERO = Decimal("0.00")

UNKNOWN_SOURCE = "مش معروف"
NO_ANSWER = "ما جاوبش"


def default_period(today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    """This month so far."""
    today = today or timezone.localdate()
    return today.replace(day=1), today


def ai_bucket(source: str, first_source: str, heard_from: str) -> str:
    """Which AI bucket an order falls in ("" for none)."""
    if source == OrderSource.AI:
        return "link"
    if first_source == OrderSource.AI:
        return "first_visit"
    if heard_from in AI_ANSWERS:
        return "name_search"
    return ""


def _money(value) -> str:
    return str(Decimal(value).quantize(Decimal("0.01")))


def _cell():
    return {"orders": 0, "revenue": ZERO}


def _rows(counts: dict, labels: dict, blank_label: str) -> list[dict]:
    rows = [
        {
            "key": key,
            "label": labels.get(key, key) if key else blank_label,
            "orders": cell["orders"],
            "revenue": _money(cell["revenue"]),
        }
        for key, cell in counts.items()
    ]
    rows.sort(key=lambda r: (-r["orders"], -Decimal(r["revenue"]), r["key"]))
    return rows


def _months(date_from: dt.date, date_to: dt.date) -> list[str]:
    out, year, month = [], date_from.year, date_from.month
    while (year, month) <= (date_to.year, date_to.month):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def build(date_from: dt.date, date_to: dt.date) -> dict:
    orders = (
        Order.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
        .exclude(status__in=EXCLUDED)
        .values_list("created_at", "source", "first_source", "heard_from", "grand_total")
    )

    total = _cell()
    by_source, by_first, by_heard = defaultdict(_cell), defaultdict(_cell), defaultdict(_cell)
    ai = {name: _cell() for name in ("link", "first_visit", "name_search", "total")}
    months = {m: {"orders": 0, "revenue": ZERO, "ai_orders": 0} for m in _months(date_from, date_to)}

    for created_at, source, first_source, heard_from, grand_total in orders.iterator(chunk_size=500):
        amount = Decimal(grand_total or 0)
        source, first_source, heard_from = source or "", first_source or "", heard_from or ""
        bucket = ai_bucket(source, first_source, heard_from)

        for cell in (total, by_source[source], by_first[first_source], by_heard[heard_from]):
            cell["orders"] += 1
            cell["revenue"] += amount
        if bucket:
            for cell in (ai[bucket], ai["total"]):
                cell["orders"] += 1
                cell["revenue"] += amount

        month = months.setdefault(
            timezone.localtime(created_at).strftime("%Y-%m"), {"orders": 0, "revenue": ZERO, "ai_orders": 0},
        )
        month["orders"] += 1
        month["revenue"] += amount
        month["ai_orders"] += 1 if bucket else 0

    source_labels = dict(OrderSource.choices)
    return {
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "total": {"orders": total["orders"], "revenue": _money(total["revenue"])},
        "by_source": _rows(by_source, source_labels, UNKNOWN_SOURCE),
        "by_first_source": _rows(by_first, source_labels, UNKNOWN_SOURCE),
        "by_heard_from": _rows(by_heard, dict(HeardFrom.choices), NO_ANSWER),
        "ai": {name: {"orders": cell["orders"], "revenue": _money(cell["revenue"])} for name, cell in ai.items()},
        "months": [
            {"month": key, "orders": m["orders"], "revenue": _money(m["revenue"]), "ai_orders": m["ai_orders"]}
            for key, m in sorted(months.items())
        ],
    }
