"""
Staff editing an order after it was placed, before it ships.

A customer calls to swap a jar, add one, drop one, or fix their address. Until
the parcel leaves (pending, confirmed, processing, packed) staff can change:

- the lines: any variant and quantity. A line that was already on the order
  keeps the price the customer was quoted; a new one is priced at today's
  price. Stock moves with it: what is given back returns to its batch, what is
  added is reserved (and taken, for a confirmed order) from the shelf.
- the customer's name and phone, and the delivery address.

Everything that hangs off the lines is recomputed together: promotions, the
order's coupon (its recorded use too), VAT per line, delivery (including the
free-delivery threshold, and a different governorate's rate), and the grand
total. For cash on delivery the courier's amount follows the new total; a
deposit already asked for stays as it is.

Orders paid up front (card, InstaPay, wallet) keep their lines: the money
received would no longer match. Their customer and address can still change.

`preview=True` runs the whole edit and rolls it back, so the dashboard can show
the new total, and any stock problem, before anything is saved.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from djmoney.money import Money

from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.money import quantize_money

from .models import Order, OrderItem, OrderStatus, OrderStatusHistory, PaymentMethodSnapshot

EDITABLE_STATUSES = {OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.PACKED}

ADDRESS_FIELDS = ("full_name", "phone", "district", "street", "building", "floor", "apartment", "landmark", "notes")


class _Preview(Exception):
    """Raised inside the transaction to roll a preview back, carrying its result."""

    def __init__(self, result):
        self.result = result


@dataclass
class _Line:
    """What the checkout pricing helpers expect of a cart line."""

    pk: int
    variant: object
    quantity: int
    unit_price_snapshot: Money

    @property
    def line_total(self) -> Money:
        return self.unit_price_snapshot * self.quantity


def _refuse(message: str, code=ErrorCodes.VALIDATION_ERROR):
    raise ApplicationError(code, message)


def edit_order(order: Order, *, items=None, customer=None, address=None, edited_by=None, preview: bool = False) -> dict:
    """
    items:    [{"variant_id": int, "quantity": int}] — the order's complete new list, or None to keep it.
    customer: {"name": str, "phone": str} (either key optional), or None.
    address:  {"governorate_id", "city_id", and any of ADDRESS_FIELDS}, or None.
    Returns {"order": Order, "before": {...}, "after": {...}, "changes": [str]}.
    """
    try:
        with transaction.atomic():
            result = _edit(order, items=items, customer=customer, address=address, edited_by=edited_by)
            if preview:
                raise _Preview(result)
            return result
    except _Preview as done:
        return done.result


def _totals(order: Order) -> dict:
    return {
        "subtotal": order.subtotal.amount, "coupon_discount": order.coupon_discount.amount,
        "promotion_discount": order.promotion_discount.amount, "tax_total": order.tax_total.amount,
        "shipping_total": order.shipping_total.amount, "cod_fee": order.cod_fee.amount,
        "grand_total": order.grand_total.amount,
    }


def _edit(order, *, items, customer, address, edited_by):
    from apps.catalog.models import ProductStatus, ProductVariant
    from apps.shipping.models import City, Governorate

    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status not in EDITABLE_STATUSES:
        _refuse("الطلب ينفع يتعدّل بس قبل ما يتشحن.", ErrorCodes.ORDER_INVALID_TRANSITION)
    before = _totals(order)
    changes: list[str] = []

    # ---- customer --------------------------------------------------------
    snapshot = dict(order.shipping_address_snapshot or {})
    if customer:
        name = (customer.get("name") or "").strip()
        phone = (customer.get("phone") or "").strip()
        if name and name != order.customer_name:
            changes.append(f"الاسم: {order.customer_name} ← {name}")
            order.customer_name = name
            snapshot["full_name"] = name
        if phone and phone != order.customer_phone:
            changes.append(f"التليفون: {order.customer_phone} ← {phone}")
            order.customer_phone = phone
            snapshot["phone"] = phone

    # ---- address ---------------------------------------------------------
    governorate = None
    if address:
        if address.get("governorate_id"):
            governorate = Governorate.objects.filter(pk=address["governorate_id"], is_active=True).first()
            if governorate is None:
                _refuse("المحافظة دي مش موجودة.")
            name_ar = governorate.name_ar or governorate.name_en
            if name_ar != snapshot.get("governorate"):
                changes.append(f"المحافظة: {snapshot.get('governorate', '')} ← {name_ar}")
            snapshot["governorate"], snapshot["governorate_en"] = name_ar, governorate.name_en
        if "city_id" in address:
            city = City.objects.filter(pk=address["city_id"]).first() if address["city_id"] else None
            if address["city_id"] and city is None:
                _refuse("المدينة دي مش موجودة.")
            target_gov = governorate or _snapshot_governorate(snapshot)
            if city is not None and target_gov is not None and city.governorate_id != target_gov.pk:
                _refuse("المدينة دي مش تبع المحافظة اللي اخترتها.")
            snapshot["city"] = (city.name_ar or city.name_en) if city else ""
            snapshot["city_en"] = city.name_en if city else ""
        for key in ADDRESS_FIELDS:
            if key in address:
                value = (address.get(key) or "").strip()
                if value != (snapshot.get(key) or ""):
                    if key not in ("full_name", "phone"):
                        changes.append(f"العنوان ({key})")
                    snapshot[key] = value
        if snapshot.get("full_name") and snapshot["full_name"] != order.customer_name:
            order.customer_name = snapshot["full_name"]
        if snapshot.get("phone") and snapshot["phone"] != order.customer_phone:
            order.customer_phone = snapshot["phone"]
    order.shipping_address_snapshot = snapshot

    # ---- lines -----------------------------------------------------------
    current = {item.variant_id: item for item in order.items.select_related("variant__product").all()}
    lines_changed = False
    if items is not None:
        wanted: dict[int, int] = {}
        for row in items:
            variant_id, quantity = int(row["variant_id"]), int(row["quantity"])
            if quantity < 0 or quantity > 999:
                _refuse("الكمية لازم تكون من 0 لـ 999.")
            if quantity:
                wanted[variant_id] = wanted.get(variant_id, 0) + quantity
        if not wanted:
            _refuse("الطلب لازم يفضل فيه منتج واحد على الأقل. لو العميل مش عاوز حاجة، ألغِ الطلب.")
        old = {vid: item.quantity for vid, item in current.items()}
        lines_changed = wanted != old

    if lines_changed and order.payment_method != PaymentMethodSnapshot.COD:
        _refuse(
            "الطلب ده اتدفع أونلاين، فمنتجاته مش هتتغيّر من هنا. ألغيه ورجّع الفلوس واعمل طلب جديد. (العنوان وبيانات العميل ينفع تتعدّل.)",
            ErrorCodes.ORDER_ALREADY_PAID,
        )

    if lines_changed:
        variants = {
            v.pk: v for v in ProductVariant.objects.select_related("product").filter(pk__in=list(wanted))
        }
        for variant_id in wanted:
            variant = variants.get(variant_id)
            if variant is None:
                _refuse(f"المنتج ده مش موجود ({variant_id}).", ErrorCodes.VARIANT_NOT_FOUND)
            if variant_id not in current and (
                not variant.is_active or not variant.product.published or variant.product.status != ProductStatus.ACTIVE
            ):
                _refuse(f"«{variant}» مش معروض للبيع دلوقتي.", ErrorCodes.VARIANT_NOT_FOUND)

        _move_stock(order, current, wanted, variants)

        lines = []
        for variant_id, quantity in wanted.items():
            existing = current.get(variant_id)
            price = existing.unit_price if existing else variants[variant_id].price
            lines.append(_Line(pk=variant_id, variant=variants[variant_id], quantity=quantity, unit_price_snapshot=price))
        for variant_id, quantity in wanted.items():
            name = current[variant_id].product_name_snapshot if variant_id in current else (
                variants[variant_id].product.name_ar or variants[variant_id].product.name_en
            )
            size = variants[variant_id].name_suffix
            was = current[variant_id].quantity if variant_id in current else 0
            if was != quantity:
                changes.append(f"{name} {size}: {was} ← {quantity}")
        for variant_id, item in current.items():
            if variant_id not in wanted:
                changes.append(f"{item.product_name_snapshot} {item.variant_name_snapshot}: {item.quantity} ← 0")
    else:
        lines = [
            _Line(pk=vid, variant=item.variant, quantity=item.quantity, unit_price_snapshot=item.unit_price)
            for vid, item in current.items() if item.variant is not None
        ]

    governorate_changed = governorate is not None
    if lines_changed or governorate_changed:
        _reprice(order, lines, current, governorate=governorate or _snapshot_governorate(snapshot), rewrite_lines=lines_changed)

    if not changes:
        _refuse("مفيش حاجة اتغيّرت.")

    order.save()
    summary = "اتعدّل الطلب: " + "، ".join(changes)
    OrderStatusHistory.objects.create(
        order=order, from_status=order.status, to_status=order.status, changed_by=edited_by, note=summary[:255],
    )
    from apps.audit.models import AuditAction
    from apps.audit.services import record

    record(
        actor=edited_by, action=AuditAction.UPDATE, model_name="Order", object_id=order.pk,
        changes={"edit": changes, "before": {k: str(v) for k, v in before.items()},
                 "after": {k: str(v) for k, v in _totals(order).items()}},
    )
    order.refresh_from_db()
    return {"order": order, "before": before, "after": _totals(order), "changes": changes}


def _snapshot_governorate(snapshot):
    from apps.shipping.models import Governorate

    name = snapshot.get("governorate")
    if not name:
        return None
    return (
        Governorate.objects.filter(name_ar=name).first()
        or Governorate.objects.filter(name_en=snapshot.get("governorate_en") or name).first()
    )


def _move_stock(order, current, wanted, variants):
    """Give back what the old lines held for every variant that changed, then hold the new quantity."""
    from apps.inventory.models import (
        Batch,
        InventoryItem,
        InventoryMovement,
        InventoryMovementType,
        StockReservation,
        StockReservationStatus,
    )
    from apps.inventory.services import consume_for_confirmation, release_reservation, reserve_stock

    touched = {vid for vid in set(current) | set(wanted) if current.get(vid) is None or wanted.get(vid, 0) != current[vid].quantity}
    for variant_id in touched:
        item = InventoryItem.objects.filter(variant_id=variant_id).first()
        if item is not None:
            for reservation in StockReservation.objects.filter(order=order, item=item, status=StockReservationStatus.ACTIVE):
                release_reservation(reservation)
            # Units already taken off the shelf (a confirmed order) go back to
            # their batch, and the hold is closed so a later cancel cannot
            # put them back a second time.
            for reservation in StockReservation.objects.select_for_update().filter(
                order=order, item=item, status=StockReservationStatus.CONSUMED,
            ):
                if reservation.batch_id:
                    batch = Batch.objects.select_for_update().get(pk=reservation.batch_id)
                    batch.quantity += reservation.quantity
                    batch.save(update_fields=["quantity"])
                    InventoryMovement.objects.create(
                        item=item, batch=batch, movement_type=InventoryMovementType.RETURN,
                        quantity_delta=reservation.quantity, reference=f"{order.order_number} (edit)",
                    )
                reservation.status = StockReservationStatus.RELEASED
                reservation.save(update_fields=["status"])
        quantity = wanted.get(variant_id, 0)
        if quantity:
            try:
                reservations = reserve_stock(variant=variants[variant_id], quantity=quantity, order=order)
            except ApplicationError as exc:
                if exc.code != ErrorCodes.INSUFFICIENT_STOCK:
                    raise
                available = InventoryItem.objects.get(pk=item.pk).available_quantity if item is not None else 0
                raise ApplicationError(
                    ErrorCodes.INSUFFICIENT_STOCK,
                    f"المخزون مش مكفّي من «{variants[variant_id]}»: المتاح {max(available, 0)} والمطلوب {quantity}.",
                ) from exc
            if order.status != OrderStatus.PENDING:
                for reservation in reservations:
                    consume_for_confirmation(reservation)


def _live_coupon_code(order) -> str:
    """The order's code if the coupon still exists — the one _reprice discounts with."""
    from apps.coupons.models import Coupon

    code = order.coupon_code or ""
    return code if code and Coupon.objects.filter(code__iexact=code).exists() else ""


def _reprice(order, lines, current, *, governorate, rewrite_lines: bool):
    """Recompute everything the lines drive, the way checkout prices a cart."""
    from apps.checkout.services import _allocate_discounts, _zero, tax_rate_for_product
    from apps.promotions.services import _matches_scope, compute_promotions_for_items
    from apps.shipping.models import ShippingMethod
    from apps.shipping.services import get_quote_for_method, order_weight_kg

    currency = order.currency
    subtotal = quantize_money(sum((line.line_total for line in lines), start=_zero(currency)))

    promotion_discount, applied, free_shipping = compute_promotions_for_items(
        lines, currency, coupon_code=_live_coupon_code(order),
    )
    promotion_discount = quantize_money(promotion_discount)

    coupon = None
    coupon_discount = _zero(currency)
    if order.coupon_code:
        from apps.coupons.models import Coupon
        from apps.coupons.services import compute_discount

        coupon = Coupon.objects.filter(code__iexact=order.coupon_code).first()
        if coupon is not None:
            below_minimum = coupon.minimum_order_amount is not None and subtotal < coupon.minimum_order_amount
            if not below_minimum:
                coupon_discount = quantize_money(compute_discount(coupon=coupon, items=lines, subtotal=subtotal))
            if coupon.discount_type == "free_shipping" and not below_minimum:
                free_shipping = True

    if promotion_discount > subtotal:
        promotion_discount = subtotal
    if coupon_discount > subtotal - promotion_discount:
        coupon_discount = subtotal - promotion_discount
    discounted = subtotal - coupon_discount - promotion_discount

    parts, left = [], promotion_discount
    for entry in applied:
        share = min(quantize_money(entry["discount"]), left)
        left -= share
        if share.amount > 0:
            parts.append((share, [line for line in lines if _matches_scope(entry["promotion"], line.variant.product)]))
    if left.amount > 0:
        parts.append((left, lines))
    if coupon_discount.amount > 0 and coupon is not None:
        from apps.coupons.services import _applicable_items

        parts.append((coupon_discount, _applicable_items(coupon, lines) or lines))
    line_discounts = _allocate_discounts(lines, parts, currency)

    tax_total, per_line = _zero(currency), {}
    for line in lines:
        rate = tax_rate_for_product(line.variant.product)
        line_tax = quantize_money((line.line_total - line_discounts[line.pk]) * rate) if rate > 0 else _zero(currency)
        tax_total += line_tax
        per_line[line.pk] = (line_discounts[line.pk], line_tax)
    tax_total = quantize_money(tax_total)

    shipping_total = order.shipping_total
    method = ShippingMethod.objects.filter(name=order.shipping_method_name).first() if order.shipping_method_name else None
    if method is not None and governorate is not None:
        try:
            quote = get_quote_for_method(
                governorate=governorate, method_id=method.pk, subtotal=subtotal,
                weight_kg=order_weight_kg((line.variant, line.quantity) for line in lines),
            )
            shipping_total = _zero(currency) if free_shipping else quantize_money(quote.price)
        except ApplicationError:
            # The new governorate is not served by this method: keep the fee and let staff decide.
            pass
    elif free_shipping:
        shipping_total = _zero(currency)

    # The cash fee is a share of what the courier collects, so it follows the new
    # lines and delivery (checkout.services does the same sum).
    cod_fee = order.cod_fee
    if order.payment_method == PaymentMethodSnapshot.COD:
        from apps.payments import config as payment_config

        cod_fee = quantize_money(Money(
            payment_config.cod_fee_for((discounted + tax_total + shipping_total).amount), currency,
        ))
    grand_total = quantize_money(discounted + tax_total + shipping_total + cod_fee)

    order.subtotal = subtotal
    order.promotion_discount = promotion_discount
    order.coupon_discount = coupon_discount
    order.tax_total = tax_total
    order.shipping_total = shipping_total
    order.cod_fee = cod_fee
    order.grand_total = grand_total

    if rewrite_lines:
        for variant_id, item in current.items():
            if not any(line.pk == variant_id for line in lines):
                item.delete()
        for line in lines:
            discount, tax = per_line[line.pk]
            existing = current.get(line.pk)
            if existing is not None:
                existing.quantity = line.quantity
                existing.discount_amount = discount
                existing.tax_amount = tax
                existing.line_total = line.line_total
                existing.save(update_fields=["quantity", "discount_amount", "tax_amount", "line_total", "updated_at"])
            else:
                variant = line.variant
                OrderItem.objects.create(
                    order=order, variant=variant, product=variant.product,
                    product_name_snapshot=variant.product.name_ar or variant.product.name_en,
                    variant_name_snapshot=variant.name_suffix, sku_snapshot=variant.sku,
                    unit_price=line.unit_price_snapshot, quantity=line.quantity,
                    discount_amount=discount, tax_amount=tax, line_total=line.line_total,
                    unit_cost=variant.cost_price.amount if variant.cost_price is not None else None,
                )
    else:
        for line in lines:
            discount, tax = per_line[line.pk]
            OrderItem.objects.filter(pk=current[line.pk].pk).update(discount_amount=discount, tax_amount=tax)

    if coupon is not None:
        from apps.coupons.models import CouponUsage

        for usage in CouponUsage.objects.filter(order=order):
            usage.discount_amount = coupon_discount
            usage.save(update_fields=["discount_amount", "discount_amount_currency"])

    _follow_with_payments(order, grand_total)


def _follow_with_payments(order, grand_total: Money):
    """Cash on delivery: the courier collects the new total, less any deposit."""
    from apps.payments.models import Payment, PaymentStatus

    payments = list(Payment.objects.select_for_update().filter(order=order))
    deposit = next((p for p in payments if (p.metadata or {}).get("role") == "deposit"
                    and p.status not in (PaymentStatus.CANCELLED, PaymentStatus.FAILED, PaymentStatus.EXPIRED)), None)
    deposit_amount = deposit.amount if deposit is not None else Money(Decimal("0"), order.currency)
    if grand_total < deposit_amount:
        _refuse("الإجمالي الجديد هيبقى أقل من دفعة تأكيد الطلب اللي العميل دفعها.")
    due = quantize_money(grand_total - deposit_amount)

    for payment in payments:
        if payment.provider == "cod" and payment.status not in (
            PaymentStatus.CAPTURED, PaymentStatus.CANCELLED, PaymentStatus.FAILED, PaymentStatus.EXPIRED,
        ):
            payment.amount = due
            payment.save(update_fields=["amount", "updated_at"])
    if deposit is not None:
        deposit.metadata = {**(deposit.metadata or {}), "due_on_delivery": str(due.amount)}
        deposit.save(update_fields=["metadata", "updated_at"])
