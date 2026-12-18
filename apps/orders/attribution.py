"""
Where an order came from.

The storefront remembers how the visitor arrived (campaign tags, ad click
markers, the referring site's host) and sends that with checkout. This module
cleans it and decides the channel. The browser's input is only ever a hint:
it's trimmed to a fixed allowlist, capped in length, and the channel is worked
out here so a crafted request can't write arbitrary labels into the dashboard.

Nothing personal is kept: no full referrer URL, no click ids (only whether one
was present), no query strings.
"""

from __future__ import annotations

import re

from .models import HeardFrom, OrderSource

_TEXT_KEYS = ("utm_source", "utm_medium", "utm_campaign", "referrer", "landing")
_FLAG_KEYS = ("gclid", "fbclid", "ttclid")
_MAX = 100
_SAFE = re.compile(r"[^\w\-./ +|:%]", re.UNICODE)

_PAID_MEDIUMS = {"cpc", "ppc", "cpm", "cpv", "paid", "ads", "ad", "display", "paidsocial", "paid_social", "paid-social", "sponsored"}

# Checked in order: the first channel whose words appear in the source wins.
_CHANNEL_WORDS = (
    (OrderSource.INSTAGRAM, ("instagram", "ig")),
    (OrderSource.FACEBOOK, ("facebook", "fb", "meta", "messenger")),
    (OrderSource.TIKTOK, ("tiktok",)),
    (OrderSource.WHATSAPP, ("whatsapp", "wa.me", "wa")),
    (OrderSource.AI, ("chatgpt", "openai", "perplexity", "gemini", "copilot", "claude")),
    (OrderSource.GOOGLE, ("google",)),
    (OrderSource.OTHER_SEARCH, ("bing", "yahoo", "duckduckgo", "yandex", "ecosia", "baidu")),
)


def clean(raw) -> dict | None:
    """The browser's hint, reduced to the allowlist. None when nothing usable was sent."""
    if not isinstance(raw, dict):
        return None
    out: dict = {}
    for key in _TEXT_KEYS:
        value = raw.get(key)
        if isinstance(value, str):
            value = _SAFE.sub("", value.strip())[:_MAX]
            if value:
                out[key] = value
    for key in _FLAG_KEYS:
        if raw.get(key) is True:
            out[key] = True
    return out


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}


def _matches(text: str, words) -> bool:
    if not text:
        return False
    lowered = text.lower()
    tokens = _tokens(lowered)
    for word in words:
        if "." in word or len(word) > 3:
            if word in lowered:
                return True
        elif word in tokens:  # short words ("ig", "fb", "wa") only as a whole token
            return True
    return False


def classify(detail: dict) -> tuple[str, bool]:
    """(channel, paid) for a cleaned hint."""
    source = detail.get("utm_source", "")
    medium = detail.get("utm_medium", "").lower()
    referrer = detail.get("referrer", "")

    paid = bool(detail.get("gclid") or detail.get("ttclid")) or medium in _PAID_MEDIUMS or "paid" in medium

    channel = ""
    for candidate in (source, referrer):
        for name, words in _CHANNEL_WORDS:
            if _matches(candidate, words):
                channel = name
                break
        if channel:
            break

    if detail.get("gclid"):
        channel = OrderSource.GOOGLE_ADS
    elif channel == OrderSource.GOOGLE and paid:
        channel = OrderSource.GOOGLE_ADS
    elif not channel and detail.get("ttclid"):
        channel = OrderSource.TIKTOK
    elif not channel and detail.get("fbclid"):
        channel = OrderSource.FACEBOOK
    elif not channel and medium == "email":
        channel = OrderSource.EMAIL
    elif not channel:
        channel = OrderSource.REFERRAL if (source or referrer) else OrderSource.DIRECT

    if channel == OrderSource.GOOGLE_ADS:
        paid = True
    return str(channel), paid


def _first_touch(raw) -> dict | None:
    """The first visit's hint (raw["first"]), cleaned and classified. None when not sent."""
    if not isinstance(raw, dict):
        return None
    first = clean(raw.get("first"))
    if not first:
        return None
    channel, _paid = classify(first)
    first["channel"] = channel
    return first


def clean_heard_from(value) -> str:
    """The customer's «عرفتنا منين؟» answer, or "" for anything we don't offer."""
    if isinstance(value, str) and value.strip() in HeardFrom.values:
        return value.strip()
    return ""


def apply(order, raw, heard_from=None) -> None:
    """Record the order's source. Never raises: attribution must not cost a sale.

    `raw` is the last visit's hint; its optional "first" key is the first
    visit's (ignored by clean(), handled by _first_touch()).
    """
    try:
        fields = []
        answer = clean_heard_from(heard_from)
        if answer:
            order.heard_from = answer
            fields.append("heard_from")

        detail = clean(raw)
        if detail is not None:
            channel, paid = classify(detail)
            if paid:
                detail["paid"] = True
            first = _first_touch(raw)
            if first is not None:
                detail["first"] = first
            order.source = channel
            order.first_source = first["channel"] if first is not None else channel
            order.source_detail = detail
            fields += ["source", "first_source", "source_detail"]

        if fields:
            order.save(update_fields=fields)
    except Exception:  # pragma: no cover - defensive
        import logging

        logging.getLogger(__name__).exception("order attribution failed for %s", getattr(order, "pk", None))
