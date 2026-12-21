import logging
import math
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from django.conf import settings
from django.db import transaction
from djmoney.money import Money

from apps.carts.models import CartStatus
from apps.catalog.models import TaxCategory
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.money import quantize_money
from apps.orders.models import Order, OrderItem, OrderStatus, PaymentMethodSnapshot
from apps.shipping.services import get_quote_for_method, order_weight_kg

logger = logging.getLogger(__name__)

# The method -> route mapping used to live here as a dict. It now lives in
# apps/payments/config.py, next to the configuration that decides whether each
# method can be offered at all, because the two facts were drifting — and
# because one method (InstaPay) has two possible routes, which a flat dict
# cannot express.


@dataclass
class CheckoutTotals:
    subtotal: Money
    coupon_discount: Money
    promotion_discount: Money
    tax_total: Money
    shipping_total: Money
    cod_fee: Money
    grand_total: Money
    applied_promotions: list = field(default_factory=list)
    free_shipping: bool = False
    #: COD only, when a deposit is asked for: paid now by transfer, and what
    #: the courier then collects. Both None otherwise.
    deposit: Money | None = None
    due_on_delivery: Money | None = None
    #: The chosen rate's free-delivery threshold (None when it has none), and
    #: how much more cart `subtotal` — the gross figure, before discounts,
    #: which is what the shipping service compares — it would take to reach
    #: it. Zero once shipping is free for this order by any route.
    free_shipping_threshold: Money | None = None
    free_shipping_remaining: Money | None = None
    #: cart item pk -> (its share of the order's discounts, the VAT charged on
    #: what is left). Stored on the OrderItem, so a return refunds what that
    #: line was actually paid.
    lines: dict = field(default_factory=dict)


def tax_rate_for_product(product) -> Decimal:
    if product.tax_category == TaxCategory.STANDARD:
        return settings.EGYPT_VAT_RATE
    return Decimal("0")


def _zero(currency) -> Money:
    """A zero amount in the shape every other amount has ("0.00", not "0")."""
    return Money(Decimal("0.00"), currency)


def _cents(money: Money) -> int:
    return int((Decimal(money.amount) * 100).to_integral_value())


def _allocate_discounts(items, parts, currency) -> dict:
    """
    Spread the order's discounts over its lines; returns {item.pk: Money}.

    `parts` is [(amount, eligible items)]: each discount is shared over the
    lines it applies to (a scoped coupon or promotion only over its own
    products), in proportion to their line totals. A line never takes more than
    its own total; what would overflow it goes to the other lines. The exact
    shares are then rounded to piastres cumulatively, which keeps every share
    whole and non-negative and leaves the rounding remainder on the last line,
    so the parts add up to the order's discount to the piastre.
    """
    # Exact fractions, not Decimal: two discounts' shares of a line must add up
    # to the same figure as one discount of their sum, or a share sitting on a
    # half piastre could round either way.
    capacity = {item.pk: Fraction(_cents(item.line_total)) for item in items}
    target = {item.pk: Fraction(0) for item in items}

    for amount, eligible in parts:
        remaining = Fraction(_cents(amount))
        pool = [item.pk for item in eligible]
        while remaining > 0:
            pool = [pk for pk in pool if capacity[pk] > target[pk]]
            if not pool:
                # The eligible lines are full; the rest goes on the others.
                pool = [pk for pk in capacity if capacity[pk] > target[pk]]
                if not pool:
                    break
            weight = sum(capacity[pk] for pk in pool)
            given = Fraction(0)
            for pk in pool:
                share = min(remaining * capacity[pk] / weight, capacity[pk] - target[pk])
                target[pk] += share
                given += share
            remaining -= given

    allocation, running, rounded_before = {}, Fraction(0), 0
    for item in items:
        running += target[item.pk]
        rounded = math.floor(running + Fraction(1, 2))  # half up, in piastres
        allocation[item.pk] = quantize_money(Money(Decimal(rounded - rounded_before) / 100, currency))
        rounded_before = rounded
    return allocation


def _refresh_cart_lines(items):
    """
    Hold every line to what the store sells *today*.

    A cart line remembers the price it was added at, and nothing re-read it
    before checkout. So a customer who carted an item during a sale — or while
    a pricing mistake was live — could keep that price indefinitely, and an item
    staff had withdrawn (variant disabled, product unpublished or archived) could
    still be bought from a cart that already held it.
    """
    from apps.catalog.models import ProductStatus

    for item in items:
        variant = item.variant
        product = variant.product
        if not variant.is_active or not product.published or product.status != ProductStatus.ACTIVE:
            raise ApplicationError(
                ErrorCodes.VARIANT_NOT_FOUND,
                f"'{product.name_en}' is no longer available. Please remove it from your cart.",
            )
        if item.unit_price_snapshot != variant.price:
            item.unit_price_snapshot = variant.price
            item.save(update_fields=["unit_price_snapshot"])


def calculate_totals(
    *, cart, address, shipping_method_id, payment_method: str, coupon_code: str = "", user=None,
    phone: str = "",
) -> CheckoutTotals:
    """
    `phone` identifies a guest for the coupon's per-customer limit; a signed-in
    customer is identified by `user` and the phone is ignored.
    """
    items = list(cart.items.select_related("variant__product").all())
    if not items:
        raise ApplicationError(ErrorCodes.CART_EMPTY, "Cart is empty.")
    _refresh_cart_lines(items)

    currency = cart.currency
    subtotal = quantize_money(sum((i.line_total for i in items), start=_zero(currency)))

    from apps.promotions.services import _matches_scope, compute_promotions_for_items

    promotion_discount, applied_promotions, promo_free_shipping = compute_promotions_for_items(
        items, currency, coupon_code=coupon_code,
    )
    promotion_discount = quantize_money(promotion_discount)

    coupon = None
    coupon_discount = _zero(currency)
    if coupon_code:
        from apps.coupons.services import compute_discount, validate_coupon_for_cart

        # The full cart check, not just "does this code exist": the code comes
        # from the request body here, so the per-user limit, the minimum order
        # and the coupon's scope have to be enforced here too — otherwise the
        # cart's coupon endpoint is the only place they apply, and checkout
        # never asks it.
        # The phone goes in for a signed-in customer too: "one per customer"
        # counts the orders placed with this phone, so a use spent as a guest is
        # not given back by signing in.
        coupon = validate_coupon_for_cart(code=coupon_code, cart=cart, user=user, phone=phone)
        coupon_discount = quantize_money(compute_discount(coupon=coupon, items=items, subtotal=subtotal))
        if coupon.discount_type == "free_shipping":
            promo_free_shipping = True

    # The discounts are capped at what the cart is worth: promotions first,
    # the coupon takes what is left. Only the payable figure used to be
    # floored, so an order stored more discount than it gave and its parts no
    # longer added up to its total.
    if promotion_discount > subtotal:
        promotion_discount = subtotal
    if coupon_discount > subtotal - promotion_discount:
        coupon_discount = subtotal - promotion_discount
    discounted_subtotal = subtotal - coupon_discount - promotion_discount

    # Which lines each discount comes off, so VAT is charged on what the
    # customer actually pays for each line (Egyptian VAT is due on the
    # consideration received, after discounts).
    parts = []
    promo_left = promotion_discount
    for entry in applied_promotions:
        share = min(quantize_money(entry["discount"]), promo_left)
        promo_left -= share
        if share.amount > 0:
            parts.append((share, [i for i in items if _matches_scope(entry["promotion"], i.variant.product)]))
    if promo_left.amount > 0:
        parts.append((promo_left, items))
    if coupon_discount.amount > 0:
        from apps.coupons.services import _applicable_items

        parts.append((coupon_discount, _applicable_items(coupon, items) or items))
    line_discounts = _allocate_discounts(items, parts, currency)

    tax_total = _zero(currency)
    lines = {}
    for item in items:
        rate = tax_rate_for_product(item.variant.product)
        line_discount = line_discounts[item.pk]
        line_tax = quantize_money((item.line_total - line_discount) * rate) if rate > 0 else _zero(currency)
        tax_total += line_tax
        lines[item.pk] = (line_discount, line_tax)
    tax_total = quantize_money(tax_total)

    shipping_total = _zero(currency)
    free_shipping_threshold = free_shipping_remaining = None
    # `is not None`, not truthiness: id 0 used to skip the quote entirely and
    # ship for free (and skip the COD delivery-option check below). The
    # serializers require >= 1; this keeps a 0 from any other caller priced.
    if shipping_method_id is not None:
        quote = get_quote_for_method(
            governorate=address.governorate, method_id=shipping_method_id, subtotal=subtotal,
            weight_kg=order_weight_kg((i.variant, i.quantity) for i in items),
        )
        shipping_total = _zero(currency) if promo_free_shipping else quantize_money(quote.price)
        # Read off the same rate and the same `subtotal` the quote was priced
        # with, so "X away from free delivery" can never disagree with it.
        if quote.rate.free_shipping_threshold:
            free_shipping_threshold = quantize_money(quote.rate.free_shipping_threshold)
            if promo_free_shipping or quote.is_free:
                free_shipping_remaining = _zero(currency)
            else:
                free_shipping_remaining = quantize_money(max(free_shipping_threshold - subtotal, _zero(currency)))

    # Every method is checked for availability, not just COD: a method whose
    # gateway is switched off or half-configured must fail here, while the
    # customer is still on the checkout page, rather than after the order row
    # exists.
    from apps.payments import config as payment_config

    availability = payment_config.availability(payment_method)
    if not availability.available:
        # `availability.reason` names our own configuration, so it is logged
        # rather than returned. The customer gets the method label.
        logger.warning("checkout rejected method '%s': %s", payment_method, availability.reason)
        label = availability.spec.label_en if availability.spec else payment_method
        raise ApplicationError(
            ErrorCodes.PAYMENT_METHOD_NOT_AVAILABLE,
            f"{label} is not available at the moment. Please choose another payment method.",
        )

    cod_fee = _zero(currency)
    if payment_method == PaymentMethodSnapshot.COD:
        _fee, minimum, maximum = payment_config.cod_limits()

        # Checked against the order's own value, before the COD fee is added —
        # a minimum that the fee itself satisfies would be no minimum at all.
        payable = (discounted_subtotal + tax_total + shipping_total).amount
        # A share of that value, with a floor (payment_config.cod_fee_for).
        cod_fee = quantize_money(Money(payment_config.cod_fee_for(payable), currency))
        if minimum and payable < minimum:
            raise ApplicationError(
                ErrorCodes.PAYMENT_METHOD_NOT_AVAILABLE,
                f"Cash on delivery needs an order of at least {minimum} {currency}.",
            )
        if maximum and payable > maximum:
            raise ApplicationError(
                ErrorCodes.PAYMENT_METHOD_NOT_AVAILABLE,
                f"Cash on delivery is not available above {maximum} {currency}.",
            )

        allowed_shipping = payment_config.cod_allowed_shipping_method_ids()
        if allowed_shipping is not None and shipping_method_id is not None and int(shipping_method_id) not in allowed_shipping:
            raise ApplicationError(
                ErrorCodes.PAYMENT_METHOD_NOT_AVAILABLE,
                "The selected delivery option cannot be paid for on delivery.",
            )

    grand_total = quantize_money(discounted_subtotal + tax_total + shipping_total + cod_fee)

    deposit = due_on_delivery = None
    # Small orders pay everything at the door; the deposit is for orders whose
    # products (after discounts, before shipping and the COD fee) reach the minimum.
    if payment_method == PaymentMethodSnapshot.COD and payment_config.cod_deposit_applies(discounted_subtotal.amount):
        # Part of the total, not on top of it: never more than the order is worth.
        deposit = quantize_money(Money(min(payment_config.cod_deposit_amount(), grand_total.amount), currency))
        due_on_delivery = quantize_money(grand_total - deposit)

    return CheckoutTotals(
        subtotal=subtotal, coupon_discount=coupon_discount, promotion_discount=promotion_discount,
        tax_total=tax_total, shipping_total=shipping_total, cod_fee=cod_fee, grand_total=grand_total,
        applied_promotions=applied_promotions, free_shipping=promo_free_shipping,
        deposit=deposit, due_on_delivery=due_on_delivery, lines=lines,
        free_shipping_threshold=free_shipping_threshold, free_shipping_remaining=free_shipping_remaining,
    )


def _courier_cost(weight_kg=0):
    """What the courier will charge us for a parcel of `weight_kg`, from the accounting settings."""
    from apps.accounting.models import AccountingSettings

    return AccountingSettings.load().courier_cost_for_weight(weight_kg)


@transaction.atomic
def create_order_from_cart(
    *, user, cart, address, shipping_method_id, payment_method: str, coupon_code: str = "",
    notes: str = "", idempotency_key: str = "", contact_email: str = "", deposit_route: str = "",
):
    """
    Turn the cart into an Order and start its payment.

    `user` is None for a guest checkout. `address` is then an unsaved Address
    built from the request (a guest has no address book), and `contact_email`
    is the optional address they gave; a signed-in customer's email always
    comes from their account.

    `idempotency_key` is the checkout key from the request header. It is passed
    down to the Payment so that a retry which slips past the cache-backed
    mixin — because the cache was flushed, or because two requests raced — still
    cannot produce a second charge: the Payment table has a unique constraint on
    it.
    """
    from apps.carts.models import Cart
    from apps.inventory.services import reserve_stock
    from apps.orders.services import create_order_with_unique_number
    from apps.shipping.models import ShippingMethod

    # Take the cart under a row lock before anything reads it, and only accept
    # one that is still OPEN.
    #
    # The three guards that already existed all key on the request rather than
    # on the cart, and a second submission carrying a different Idempotency-Key
    # walked past every one of them: the mixin's cache lock is keyed on the
    # header, and Payment's unique constraint on `idempotency_key` only catches
    # a repeat of the *same* key. Nothing re-read the cart's status, and it is
    # set to CONVERTED at the end of this function — far too late to exclude a
    # request that is already inside it.
    #
    # So one cart could become two orders: stock deducted twice, two COD
    # liabilities, and later two payment intentions, for a customer who clicked
    # once in two tabs. The cart is what is being spent, so the cart is what has
    # to be serialised.
    cart = Cart.objects.select_for_update().get(pk=cart.pk)
    if cart.status != CartStatus.OPEN:
        raise ApplicationError(
            ErrorCodes.CART_ALREADY_CHECKED_OUT,
            "This cart has already been checked out.",
        )

    items = list(cart.items.select_related("variant__product").all())
    if not items:
        raise ApplicationError(ErrorCodes.CART_EMPTY, "Cart is empty.")
    _refresh_cart_lines(items)

    coupon = None
    if coupon_code:
        # Serialise checkouts spending the same coupon. Its limits are counted
        # from CouponUsage rows, and two checkouts that both read the count
        # before either wrote one each saw room for themselves — a single-use
        # code spent twice. Held until this transaction commits, so the second
        # checkout reads the first one's usage.
        from apps.coupons.models import Coupon

        coupon = Coupon.objects.select_for_update().filter(code__iexact=coupon_code).first()

    phone = str(address.phone)
    totals = calculate_totals(
        cart=cart, address=address, shipping_method_id=shipping_method_id, payment_method=payment_method,
        coupon_code=coupon_code, user=user, phone=phone,
    )

    shipping_method = ShippingMethod.objects.filter(pk=shipping_method_id).first() if shipping_method_id else None

    order = create_order_with_unique_number(
        user=user,
        currency=cart.currency,
        customer_name=address.full_name,
        customer_email=user.email if user else (contact_email or ""),
        customer_phone=phone,
        shipping_address_snapshot={
            "label": address.label, "full_name": address.full_name, "phone": phone,
            # Arabic for everything people read (the order page, tracking, the
            # invoice); the English names kept beside them for the card gateway.
            "governorate": address.governorate.name_ar or address.governorate.name_en,
            "city": (address.city.name_ar or address.city.name_en) if address.city else "",
            "governorate_en": address.governorate.name_en,
            "city_en": address.city.name_en if address.city else "",
            "district": address.district, "street": address.street, "building": address.building,
            "floor": address.floor, "apartment": address.apartment, "landmark": address.landmark,
            "postal_code": address.postal_code, "notes": address.notes,
        },
        shipping_method_name=shipping_method.name if shipping_method else "",
        shipping_method_name_ar=shipping_method.name_ar if shipping_method else "",
        payment_method=payment_method,
        subtotal=totals.subtotal,
        coupon_code=coupon_code,
        coupon_discount=totals.coupon_discount,
        promotion_discount=totals.promotion_discount,
        tax_total=totals.tax_total,
        shipping_total=totals.shipping_total,
        cod_fee=totals.cod_fee,
        grand_total=totals.grand_total,
        notes=notes,
        shipping_cost=_courier_cost(order_weight_kg((i.variant, i.quantity) for i in items)),
    )

    if coupon is not None:
        # The use is reserved now, while the coupon row is still locked, not when
        # the order is confirmed. Recording it at confirmation left a gap as long
        # as a card payment takes: every pending order was invisible to the
        # limit, so ten customers could all start paying with a code capped at
        # one — and the confirmations then skipped the record once the cap was
        # hit, so the extra uses were never even counted. Cancelling the order
        # gives the use back (orders.services.cancel_order).
        from apps.coupons.services import record_usage

        record_usage(coupon=coupon, user=user, order=order, discount_amount=totals.coupon_discount)

    for item in items:
        reserve_stock(variant=item.variant, quantity=item.quantity, order=order)
        OrderItem.objects.create(
            order=order, variant=item.variant, product=item.variant.product,
            # Arabic: the order page, tracking and invoice are read in Arabic, and
            # the English name showed there ("Sidr Honey · 500g").
            product_name_snapshot=item.variant.product.name_ar or item.variant.product.name_en,
            variant_name_snapshot=item.variant.name_suffix,
            sku_snapshot=item.variant.sku, unit_price=item.unit_price_snapshot, quantity=item.quantity,
            discount_amount=totals.lines[item.pk][0], tax_amount=totals.lines[item.pk][1],
            line_total=item.line_total,
            unit_cost=item.variant.cost_price.amount if item.variant.cost_price is not None else None,
        )

    from apps.payments import config as payment_config
    from apps.payments.services import create_payment_for_order

    provider_code = payment_config.gateway_for_method(payment_method)

    try:
        payment = create_payment_for_order(
            order=order,
            provider_code=provider_code,
            method=payment_method,
            idempotency_key=idempotency_key,
            # With a deposit, the courier collects only what is left.
            amount=totals.due_on_delivery,
        )
    except NotImplementedError as exc:
        # A disabled or unconfigured gateway. The adapter's message names our
        # own settings, so it is logged rather than returned to the customer.
        logger.warning("checkout: gateway '%s' unavailable: %s", provider_code, exc)
        raise ApplicationError(
            ErrorCodes.PAYMENT_PROVIDER_UNAVAILABLE,
            "That payment method is not available at the moment. Please choose another.",
        ) from exc

    if payment.order_id != order.id:
        # create_payment_for_order hands back an existing Payment for a key it
        # has already seen, whichever order that Payment belongs to. A key
        # reused across two different checkouts would otherwise attach somebody
        # else's payment — its reference, its redirect — to this response. The
        # order rolls back with the error.
        raise ApplicationError(
            ErrorCodes.IDEMPOTENCY_KEY_CONFLICT,
            "Idempotency-Key was already used for another order.",
        )

    cart.status = CartStatus.CONVERTED
    cart.save(update_fields=["status"])

    from apps.orders.services import alert_shop_new_order
    alert_shop_new_order(order)

    if payment_method == PaymentMethodSnapshot.COD and totals.deposit is not None:
        # The order waits, pending, for its deposit. Staff confirm the transfer
        # in the dashboard (record_manual_receipt), and that confirms the order.
        deposit = _create_deposit(order, totals, route=deposit_route, idempotency_key=idempotency_key)
        _send_transfer_details(order, deposit)
        return order, deposit

    if payment_method == PaymentMethodSnapshot.COD:
        # A COD order is confirmed but NOT paid. It used to be captured right
        # here, which said the money was ours before a courier had left the
        # building — and, because `captured` is the state refunds are issued
        # from, made it possible to "refund" cash nobody had collected. The
        # capture now happens in payments.services.record_cod_collection when
        # somebody records the collection.
        confirm_order(order, payment_received=False)
        payment.refresh_from_db()
        order.refresh_from_db()
    elif payment.provider in TRANSFER_ROUTES and payment.status == "requires_action":
        _send_transfer_details(order, payment)

    return order, payment


#: Routes where the customer sends the money themselves and a person confirms it.
TRANSFER_ROUTES = ("instapay", "vodafone_cash")


def _create_deposit(order, totals, *, route: str, idempotency_key: str):
    """
    The COD deposit: a transfer for `totals.deposit` on the route the customer
    chose (or the first one configured), with its own idempotency key so a
    retried checkout finds it instead of asking for a second deposit.
    """
    from apps.payments import config as payment_config
    from apps.payments.services import create_payment_for_order

    routes = payment_config.deposit_routes()
    chosen = next((r for r in routes if r["code"] == route), None) if route else (routes[0] if routes else None)
    if chosen is None:
        raise ApplicationError(
            ErrorCodes.PAYMENT_METHOD_NOT_AVAILABLE,
            "That way of paying the deposit is not available. Please choose another.",
        )
    try:
        deposit = create_payment_for_order(
            order=order,
            provider_code=chosen["code"],
            method=chosen["method"],
            idempotency_key=f"{idempotency_key}:deposit" if idempotency_key else "",
            amount=totals.deposit,
            metadata={"role": "deposit", "due_on_delivery": str(totals.due_on_delivery.amount)},
        )
    except NotImplementedError as exc:
        logger.warning("checkout: deposit route '%s' unavailable: %s", chosen["code"], exc)
        raise ApplicationError(
            ErrorCodes.PAYMENT_PROVIDER_UNAVAILABLE,
            "The deposit cannot be paid that way at the moment. Please choose another.",
        ) from exc

    # Said in the customer's terms: this is the deposit, and this is what is
    # left for the courier.
    metadata = deposit.metadata or {}
    pay_to = metadata.get("wallet_number") or metadata.get("instapay_address", "")
    rest = totals.due_on_delivery.amount
    deposit.metadata = {
        **metadata,
        "instructions_ar": (
            f"عشان نأكد طلبك، حوّل دفعة تأكيد {totals.deposit.amount:.2f} ج.م {chosen['label_ar']} على {pay_to}، "
            f"واكتب رقم الطلب {order.order_number} في رسالة التحويل. "
            f"الباقي {rest:.2f} ج.م بتدفعه عند الاستلام."
        ),
    }
    deposit.save(update_fields=["metadata"])
    return deposit


def _send_transfer_details(order, payment):
    """
    Where to send the money, by email and WhatsApp as well as on screen.

    A customer who closes the confirmation page before writing down the wallet
    number or InstaPay address has no other way to pay, and phones us. After
    commit, so a checkout that rolls back sends nothing.
    """
    from apps.notifications.services import queue_email
    from apps.orders.services import format_money, order_email_context, queue_order_whatsapp

    # Every order that is not confirmed on the spot comes through here, so this
    # is where a transfer or deposit customer first hears from us on WhatsApp.
    # A card order hears nothing until it is paid: the "confirmed" message
    # follows the payment, and an abandoned card page should leave no message.
    transfer = payment.metadata or {}
    queue_order_whatsapp(
        order, "order_awaiting_payment", event="order_created",
        extra={
            "amount": format_money(payment.amount.amount, str(payment.amount.currency)),
            "pay_to": transfer.get("wallet_number") or transfer.get("instapay_address", ""),
            "account_name": transfer.get("wallet_account_name") or transfer.get("instapay_account_name", ""),
            "reference": transfer.get("transfer_reference", order.order_number),
        },
    )

    metadata = payment.metadata or {}
    queue_email(
        to=order.customer_email,
        subject="payment_instructions",
        template_name="payment_instructions",
        context={
            **order_email_context(order),
            "route": payment.provider,
            "pay_to": metadata.get("wallet_number") or metadata.get("instapay_address", ""),
            "account_name": metadata.get("wallet_account_name") or metadata.get("instapay_account_name", ""),
            "amount": metadata.get("transfer_amount") or str(payment.amount.amount),
            "reference": metadata.get("transfer_reference", order.order_number),
            "confirm_window_hours": metadata.get("confirm_window_hours", 24),
            # A COD deposit: what the courier collects afterwards.
            "due_on_delivery": metadata.get("due_on_delivery", "") if metadata.get("role") == "deposit" else "",
        },
        event="order_created",
        user_id=order.user_id,
    )


@transaction.atomic
def confirm_order_after_payment(order: Order):
    """The money arrived. Confirm the order and tell the customer both things."""
    return confirm_order(order, payment_received=True)


@transaction.atomic
def confirm_order(order: Order, *, payment_received: bool = True):
    """
    Move a paid-or-promised order into CONFIRMED and do the work that follows.

    `payment_received=False` is the cash-on-delivery case: the order is real,
    the stock is committed, the confirmation email goes out — but no "payment
    received" email does, because no payment has been. Sending one anyway was
    the visible half of the COD bug; a customer would be told we had their money
    while the parcel had not left.
    """
    from apps.inventory.models import StockReservation, StockReservationStatus
    from apps.inventory.services import consume_for_confirmation
    from apps.notifications.services import queue_email
    from apps.orders.services import order_email_context, transition_status

    # The "order confirmed" email is sent by the transition itself
    # (orders.services.STATUS_EMAILS), so it goes out once, on the move to
    # CONFIRMED, however many times this function is reached for the order.
    if order.status == OrderStatus.PENDING:
        order = transition_status(order, OrderStatus.CONFIRMED)

    for reservation in StockReservation.objects.filter(order=order, status=StockReservationStatus.ACTIVE):
        # Never fails the confirmation over a batch that expired mid-payment.
        consume_for_confirmation(reservation)

    if order.coupon_code:
        # The use is reserved at checkout. This covers orders placed before
        # that was true and still being paid for: record what was promised
        # without re-validating — the customer already has the discount, and
        # refusing to count it would only hide it from the limit.
        from apps.coupons.models import Coupon, CouponUsage
        from apps.coupons.services import record_usage

        if not CouponUsage.objects.filter(order=order).exists():
            coupon = Coupon.objects.filter(code__iexact=order.coupon_code).first()
            if coupon is not None:
                record_usage(coupon=coupon, user=order.user, order=order, discount_amount=order.coupon_discount)

    # Not for cash on delivery: that money is handed to the courier at the
    # door, and this function runs again when the collection is recorded — a
    # "payment received" email after the "delivered" one is noise. Asked of the
    # payment that was captured rather than the order's method snapshot, because
    # the payment is what actually arrived.
    from apps.payments.models import PaymentStatus

    paid_in_cash = order.payments.filter(provider="cod", status=PaymentStatus.CAPTURED).exists()
    if payment_received and not paid_in_cash:
        context = order_email_context(order)
        context["amount"] = context["total"]
        queue_email(
            to=order.customer_email, subject="payment_confirmation", template_name="payment_confirmation",
            context=context, event="payment_success", user_id=order.user_id,
        )

    if order.user_id is not None:
        # Points belong to an account. A guest has none to hold them.
        try:
            from apps.loyalty.services import award_points_for_order

            award_points_for_order(order)
        except ImportError:
            pass
    return order
