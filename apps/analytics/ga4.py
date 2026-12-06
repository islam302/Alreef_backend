"""
GA4 purchases, sent from the server.

The storefront already sends a `purchase` event from the browser, but browsers
and blockers that drop Google Analytics (Brave, Safari's tracking prevention,
ad blockers) lose it: in November GA4 counted one buyer while the shop had five
real customer orders. The server always knows when an order is placed, so it
also sends the purchase through GA4's Measurement Protocol.

GA4 deduplicates purchases by `transaction_id`, so the browser copy and this one
count once. The client id is read from the visitor's own `_ga` cookie, which
ties the purchase to the session that brought them (source, landing page). With
no cookie (blocked, or consent refused by the browser) a random id is used: the
order and its revenue still count, only without its traffic source.

Off unless both GA4_MEASUREMENT_ID and GA4_API_SECRET are set. Nothing personal
is sent: no name, phone, email or address, only the order number, amounts and
the items.
"""

from __future__ import annotations

import logging
import re
import uuid

import requests
from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)

ENDPOINT = "https://www.google-analytics.com/mp/collect"
_GA_COOKIE = re.compile(r"^GA\d\.\d+\.(\d+\.\d+)$")


def enabled() -> bool:
    return bool(getattr(settings, "GA4_MEASUREMENT_ID", "") and getattr(settings, "GA4_API_SECRET", ""))


def client_id_from_request(request) -> str:
    """The `_ga` cookie's client id (`GA1.1.123.456` -> `123.456`), or a fresh one."""
    match = _GA_COOKIE.match(request.COOKIES.get("_ga", "") if request is not None else "")
    return match.group(1) if match else f"{uuid.uuid4().int % 10**10}.{uuid.uuid4().int % 10**10}"


def _money(value) -> float:
    amount = getattr(value, "amount", value)
    try:
        return round(float(amount or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def purchase_payload(order, client_id: str) -> dict:
    items = []
    for item in order.items.all():
        items.append({
            "item_id": item.sku_snapshot or str(item.variant_id or item.product_id or ""),
            "item_name": item.product_name_snapshot,
            "item_brand": "الريف",
            "item_variant": item.variant_name_snapshot or None,
            "price": _money(item.unit_price),
            "quantity": item.quantity,
        })
    params = {
        "transaction_id": order.order_number,
        "currency": "EGP",
        "value": _money(order.grand_total),
        "shipping": _money(order.shipping_total),
        "tax": _money(order.tax_total),
        "items": [{k: v for k, v in i.items() if v is not None} for i in items],
        # Counted as an engaged session even though no page was open.
        "engagement_time_msec": 1,
    }
    if order.coupon_code:
        params["coupon"] = order.coupon_code
    return {"client_id": client_id, "non_personalized_ads": True, "events": [{"name": "purchase", "params": params}]}


@shared_task(bind=True, max_retries=3, default_retry_delay=60, acks_late=True)
def send_purchase_task(self, order_id: int, client_id: str):
    from apps.orders.models import Order

    if not enabled():
        return "disabled"
    order = Order.objects.filter(pk=order_id).prefetch_related("items").first()
    if order is None:
        return "missing"
    try:
        response = requests.post(
            ENDPOINT,
            params={"measurement_id": settings.GA4_MEASUREMENT_ID, "api_secret": settings.GA4_API_SECRET},
            json=purchase_payload(order, client_id),
            timeout=10,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        # Analytics never blocks or fails an order: retry a few times, then let it go.
        logger.warning("GA4 purchase for %s not sent: %s", order.order_number, exc)
        raise self.retry(exc=exc)
    return "sent"


def send_purchase(order, request) -> None:
    """Queue the server-side purchase once the order is committed. Never raises."""
    if not enabled():
        return
    try:
        from django.db import transaction

        client_id = client_id_from_request(request)

        def queue():
            try:
                send_purchase_task.delay(order.pk, client_id)
            except Exception:  # noqa: BLE001 — a broker or GA outage must not surface at checkout
                logger.exception("GA4 purchase for %s not queued", order.order_number)

        transaction.on_commit(queue)
    except Exception:  # noqa: BLE001 — analytics must not break checkout
        logger.exception("GA4 purchase for %s not queued", getattr(order, "order_number", "?"))
