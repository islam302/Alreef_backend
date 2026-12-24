"""
Per-order profit and the period's books.

An order's figures:
    revenue        what the customer pays (grand total: goods, delivery, COD fee)
    product_cost   what the supplier is paid for what's in it
    shipping_cost  what the courier charges us for it
    profit         revenue - product_cost - shipping_cost

Which orders count:
    pending, cancelled           not counted: nothing was sold
    confirmed … out_for_delivery in progress: expected, not yet collected
    delivered, return_requested,
    partially_refunded           delivered
    returned, refunded           the goods came back: no product cost, the
                                 courier is still owed if it shipped, and the
                                 only revenue is a deposit the shop received
                                 (it is kept, not refunded).

Costs come from the snapshots taken when the order was placed; an order from
before they existed falls back to the size's current cost and the current
courier rate. A line whose size never had a cost is counted as 0 and reported
in `missing_costs`, so the gap is visible rather than a silently inflated profit.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from apps.orders.models import Order, OrderStatus

from .models import AccountingSettings, Expense, ExpenseCategory

ZERO = Decimal("0.00")

NOT_COUNTED = {OrderStatus.PENDING, OrderStatus.CANCELLED}
IN_PROGRESS = {
    OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.PACKED,
    OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY,
}
DELIVERED = {OrderStatus.DELIVERED, OrderStatus.RETURN_REQUESTED, OrderStatus.PARTIALLY_REFUNDED}
CAME_BACK = {OrderStatus.RETURNED, OrderStatus.REFUNDED}

MAX_ROWS = 1000


def stage_of(status: str) -> str:
    if status in NOT_COUNTED:
        return "not_counted"
    if status in IN_PROGRESS:
        return "in_progress"
    if status in CAME_BACK:
        return "returned"
    return "delivered"


def _money(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"))


PAID_STATES = {"captured", "partially_refunded", "refunded"}


def deposit_paid(order: Order) -> Decimal:
    """A COD order's deposit the shop already received (it is not the courier's to collect)."""
    total = ZERO
    for payment in order.payments.all():
        if (payment.metadata or {}).get("role") == "deposit" and payment.status in PAID_STATES:
            total += payment.amount.amount
    return total


def courier_cash(order: Order, stage: str) -> Decimal:
    """What the courier took from the customer at the door for this order."""
    if order.payment_method != "cod" or stage != "delivered":
        return ZERO
    return max(order.grand_total.amount - deposit_paid(order), ZERO)


COLLECTIBLE = {"delivered", "returned"}


def order_figures(order: Order, default_shipping: Decimal | None = None, return_cost: Decimal | None = None) -> dict:
    """The order's own books. `order.items` should be prefetched with their variants."""
    if default_shipping is None or return_cost is None:
        settings = AccountingSettings.load()
        if default_shipping is None:
            default_shipping = settings.shipping_cost_per_order
        if return_cost is None:
            return_cost = settings.return_cost_per_order
    stage = stage_of(order.status)

    product_cost = ZERO
    missing = []
    for item in order.items.all():
        cost = item.unit_cost
        if cost is None and item.variant is not None and item.variant.cost_price is not None:
            cost = item.variant.cost_price.amount
        if cost is None:
            missing.append(item.product_name_snapshot + (f" · {item.variant_name_snapshot}" if item.variant_name_snapshot else ""))
            cost = ZERO
        product_cost += cost * item.quantity

    revenue = order.grand_total.amount
    shipping = order.shipping_cost if order.shipping_cost is not None else default_shipping

    if stage == "not_counted":
        revenue = product_cost = shipping = ZERO
    elif stage == "returned":
        # The goods came back, but a deposit the shop received is kept: it
        # pays the courier's return fee and the rest is the shop's.
        revenue = deposit_paid(order)
        product_cost = ZERO
        # The courier charges its return fee, not the delivery price, for a
        # parcel it brings back; nothing at all if it never left the shop.
        # The courier's own figure for this order wins over the default.
        if not order.shipped_at:
            shipping = ZERO
        elif order.return_cost is not None:
            shipping = order.return_cost
        else:
            shipping = Decimal(return_cost)

    cash = courier_cash(order, stage)
    # What settling this order with the courier moves: the cash it collected
    # less its fee. Negative when we owe it (a prepaid or returned order).
    collectible = stage in COLLECTIBLE and not (stage == "returned" and shipping == ZERO)
    return {
        "stage": stage,
        "supplier_paid": order.supplier_paid_at is not None,
        "supplier_paid_at": order.supplier_paid_at,
        # Settled with the courier once we marked its money received.
        "courier_settled": order.courier_collected_at is not None,
        "courier_collected_at": order.courier_collected_at,
        "courier_collectible": collectible,
        "courier_cash": _money(cash),
        "courier_net": _money(cash - shipping) if collectible else ZERO,
        "revenue": _money(revenue),
        "product_cost": _money(product_cost),
        "shipping_cost": _money(shipping),
        "profit": _money(revenue - product_cost - shipping),
        "missing_costs": missing,
    }


def default_period(today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    """This month so far."""
    today = today or timezone.localdate()
    return today.replace(day=1), today


def _orders(date_from: dt.date, date_to: dt.date):
    return (
        Order.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
        .exclude(status__in=NOT_COUNTED)
        .prefetch_related("items__variant", "payments")
        .order_by("-created_at")
    )


def period_report(date_from: dt.date, date_to: dt.date) -> dict:
    settings = AccountingSettings.load()
    default_shipping, return_cost = settings.shipping_cost_per_order, settings.return_cost_per_order

    totals = defaultdict(lambda: ZERO)
    stages = {s: {"orders": 0, "revenue": ZERO, "profit": ZERO} for s in ("delivered", "in_progress", "returned")}
    missing: dict[str, int] = defaultdict(int)
    rows = []
    count = 0

    for order in _orders(date_from, date_to).iterator(chunk_size=200):
        figures = order_figures(order, default_shipping, return_cost)
        count += 1
        for key in ("revenue", "product_cost", "shipping_cost", "profit"):
            totals[key] += figures[key]
        # The supplier is owed for delivered orders only: one still on its way
        # (or only confirmed) is not counted until it is delivered.
        if figures["stage"] == "delivered":
            totals["supplier_due_total"] += figures["product_cost"]
            if figures["supplier_paid"]:
                totals["supplier_paid"] += figures["product_cost"]
        if figures["courier_settled"]:
            totals["courier_settled"] += figures["shipping_cost"]
        elif figures["courier_collectible"]:
            totals["courier_due"] += figures["courier_net"]
        stage = stages[figures["stage"]]
        stage["orders"] += 1
        stage["revenue"] += figures["revenue"]
        stage["profit"] += figures["profit"]
        for name in figures["missing_costs"]:
            missing[name] += 1
        if len(rows) < MAX_ROWS:
            rows.append({
                "order_number": order.order_number,
                "created_at": order.created_at,
                "status": order.status,
                "customer_name": order.customer_name,
                **{k: figures[k] for k in (
                    "stage", "revenue", "product_cost", "shipping_cost", "profit",
                    "supplier_paid", "supplier_paid_at", "courier_settled", "courier_collected_at",
                    "courier_collectible", "courier_cash", "courier_net",
                )},
                "missing_cost": bool(figures["missing_costs"]),
            })

    expenses_qs = Expense.objects.filter(date__gte=date_from, date__lte=date_to)
    by_category = {c: ZERO for c in ExpenseCategory.values}
    for row in expenses_qs.values("category").annotate(total=Sum("amount")):
        by_category[row["category"]] = _money(row["total"])
    expenses_total = _money(sum(by_category.values(), ZERO))

    gross = _money(totals["profit"])
    return {
        "date_from": date_from,
        "date_to": date_to,
        "shipping_cost_per_order": default_shipping,
        "return_cost_per_order": return_cost,
        "orders": count,
        "revenue": _money(totals["revenue"]),
        # The supplier: the goods in this period's delivered orders, what is paid, what is still owed.
        "supplier_total": _money(totals["supplier_due_total"]),
        "supplier_paid": _money(totals["supplier_paid"]),
        "owed_supplier": _money(totals["supplier_due_total"] - totals["supplier_paid"]),
        # The courier's fees: settled once we marked its money received.
        "courier_total": _money(totals["shipping_cost"]),
        "courier_settled": _money(totals["courier_settled"]),
        "owed_courier": _money(totals["shipping_cost"] - totals["courier_settled"]),
        # What the courier still holds for this period's delivered orders, net of its fees.
        "courier_due": _money(totals["courier_due"]),
        "gross_profit": gross,
        "expenses": {"total": expenses_total, "by_category": by_category},
        "net_profit": _money(gross - expenses_total),
        "stages": {k: {**v, "revenue": _money(v["revenue"]), "profit": _money(v["profit"])} for k, v in stages.items()},
        "missing_costs": [{"name": name, "orders": n} for name, n in sorted(missing.items(), key=lambda x: -x[1])],
        "rows": rows,
        "rows_truncated": count > MAX_ROWS,
    }


def as_json(value):
    """Money as exact strings ("1234.50"), never floats, all the way down."""
    if isinstance(value, Decimal):
        return str(_money(value))
    if isinstance(value, dict):
        return {k: as_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [as_json(v) for v in value]
    return value


def mark_supplier_paid(order_numbers, paid: bool) -> int:
    """Mark these orders' goods as paid to the supplier (or undo it). Returns how many changed.

    Only orders that count (not pending, not cancelled) can be marked: the
    others have no goods to pay for.
    """
    orders = Order.objects.filter(order_number__in=order_numbers).exclude(status__in=NOT_COUNTED)
    if paid:
        return orders.filter(supplier_paid_at__isnull=True).update(supplier_paid_at=timezone.now())
    return orders.filter(supplier_paid_at__isnull=False).update(supplier_paid_at=None)


def courier_dues() -> dict:
    """
    Every order, of any date, the courier has not settled yet: delivered
    (it holds the cash) or returned after shipping (we owe it the fee).
    Oldest first, the order a courier's statement lists them in.
    """
    settings = AccountingSettings.load()
    default_shipping, return_cost = settings.shipping_cost_per_order, settings.return_cost_per_order
    orders = (
        Order.objects.filter(courier_collected_at__isnull=True, status__in=DELIVERED | CAME_BACK)
        .prefetch_related("items__variant", "payments")
        .order_by("created_at")
    )
    rows, total, cash = [], ZERO, ZERO
    for order in orders[:MAX_ROWS]:
        figures = order_figures(order, default_shipping, return_cost)
        if not figures["courier_collectible"]:
            continue
        total += figures["courier_net"]
        cash += figures["courier_cash"]
        rows.append({
            "order_number": order.order_number,
            "created_at": order.created_at,
            "delivered_at": order.delivered_at,
            "status": order.status,
            "customer_name": order.customer_name,
            "payment_method": order.payment_method,
            "courier_cash": figures["courier_cash"],
            "shipping_cost": figures["shipping_cost"],
            "courier_net": figures["courier_net"],
        })
    last = Order.objects.filter(courier_collected_at__isnull=False).order_by("-courier_collected_at").first()
    return {
        "orders": len(rows),
        "cash": _money(cash),
        "total": _money(total),
        "rows": rows,
        "last_collected_at": last.courier_collected_at if last else None,
    }


def mark_courier_collected(order_numbers, collected: bool) -> int:
    """Mark the courier's money for these orders as received (or undo it). Returns how many changed.

    Only delivered or returned orders can be settled: for one still on the
    way the courier holds nothing yet.
    """
    orders = Order.objects.filter(order_number__in=order_numbers, status__in=DELIVERED | CAME_BACK)
    if collected:
        return orders.filter(courier_collected_at__isnull=True).update(courier_collected_at=timezone.now())
    return orders.filter(courier_collected_at__isnull=False).update(courier_collected_at=None)
