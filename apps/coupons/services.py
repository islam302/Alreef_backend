from django.utils import timezone
from djmoney.money import Money

from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.money import quantize_money
from apps.coupons.models import Coupon, CouponDiscountType, CouponUsage


def get_valid_coupon(code: str) -> Coupon:
    coupon = Coupon.objects.filter(code__iexact=code, is_active=True).first()
    if not coupon:
        raise ApplicationError(ErrorCodes.INVALID_COUPON, "Coupon code is invalid.")
    now = timezone.now()
    if coupon.start_date and coupon.start_date > now:
        raise ApplicationError(ErrorCodes.INVALID_COUPON, "Coupon is not active yet.")
    if coupon.expiration_date and coupon.expiration_date < now:
        raise ApplicationError(ErrorCodes.COUPON_EXPIRED, "Coupon has expired.")
    if coupon.usage_limit is not None and coupon.times_used >= coupon.usage_limit:
        raise ApplicationError(ErrorCodes.COUPON_USAGE_LIMIT_REACHED, "Coupon usage limit has been reached.")
    return coupon


def check_owner(coupon: Coupon, user) -> None:
    """
    A personal coupon belongs to one account. To anybody else — another
    customer, or a guest — it answers exactly like a code that does not exist,
    so holding someone's code string tells you nothing and buys you nothing.
    """
    if coupon.owner_id is None:
        return
    if user is None or not getattr(user, "is_authenticated", False) or user.pk != coupon.owner_id:
        raise ApplicationError(ErrorCodes.INVALID_COUPON, "Coupon code is invalid.")


def _check_per_user_limit(coupon: Coupon, user, phone: str = ""):
    """
    The per-customer cap. A customer is their account when they have one, and
    their phone number when they check out as a guest.

    Keying a guest by phone, and counting every order placed with that phone
    (with or without an account), is what stops "one per customer" from being
    "one per customer, plus as many more as you like by not signing in". The
    phone is the order's E.164 snapshot, so formatting cannot split one person
    into several.
    """
    if coupon.per_user_limit is None:
        return
    from django.db.models import Q

    from apps.orders.guest import normalize_phone

    # A signed-in customer is counted by their account AND by the phone the
    # order goes to (and the account's own phone). Counting the account alone
    # let a use spent as a guest be spent again after signing in.
    phones = {normalize_phone(p) or str(p) for p in (phone, getattr(user, "phone", None) if user else None) if p}
    match = Q()
    if user:
        match |= Q(user=user)
    for number in phones:
        match |= Q(order__customer_phone=number)
    if not match:
        return
    used = CouponUsage.objects.filter(match, coupon=coupon).count()
    if used >= coupon.per_user_limit:
        raise ApplicationError(ErrorCodes.COUPON_USAGE_LIMIT_REACHED, "You have already used this coupon the maximum number of times.")


def _check_first_order_only(coupon: Coupon, user, phone: str = ""):
    """
    A welcome coupon is for a person's first order. Checked again at checkout
    against the phone the order goes to, so a second account — or a guest
    order on the same number — cannot spend a second welcome discount.
    """
    from apps.coupons.welcome import CODE_PREFIX, has_had_first_order

    if not coupon.code.upper().startswith(CODE_PREFIX):
        return
    if has_had_first_order(user, phone):
        raise ApplicationError(ErrorCodes.COUPON_USAGE_LIMIT_REACHED, "The welcome offer is for a first order only.")


def is_offer(item) -> bool:
    """
    An offer already carries its own discount, so a coupon does not stack on
    top of it. An offer is what the store lists under العروض: anything sold
    below its "was" price (the product's or the chosen size's), plus anything
    filed under the `offers` category.
    """
    from apps.catalog.filters import OFFERS_SLUG

    variant = item.variant
    product = variant.product
    for priced in (variant, product):
        was = getattr(priced, "compare_at_price", None)
        if was is not None and priced.price is not None and priced.price < was:
            return True
    category = product.category
    while category is not None:
        if category.slug == OFFERS_SLUG:
            return True
        category = category.parent
    return False


def _applicable_items(coupon: Coupon, items):
    """items: iterable of objects with `.variant.product` and `.line_total`. Offers never count."""
    items = [item for item in items if not is_offer(item)]
    if not coupon.is_scoped:
        return items
    product_ids = set(coupon.products.values_list("id", flat=True))
    category_ids = set(coupon.categories.values_list("id", flat=True))
    brand_ids = set(coupon.brands.values_list("id", flat=True))
    applicable = []
    for item in items:
        product = item.variant.product
        if product.id in product_ids or product.category_id in category_ids or product.brand_id in brand_ids:
            applicable.append(item)
    return applicable


def validate_coupon_for_cart(*, code: str, cart, user=None, phone: str = "") -> Coupon:
    coupon = get_valid_coupon(code)
    check_owner(coupon, user)
    _check_per_user_limit(coupon, user, phone)
    _check_first_order_only(coupon, user, phone)

    from apps.carts.services import get_cart_subtotal

    items = list(cart.items.select_related("variant__product").all())
    if not items:
        raise ApplicationError(ErrorCodes.CART_EMPTY, "Cannot apply a coupon to an empty cart.")

    subtotal = get_cart_subtotal(cart)
    if coupon.minimum_order_amount and subtotal < coupon.minimum_order_amount:
        raise ApplicationError(
            ErrorCodes.COUPON_MINIMUM_NOT_MET,
            f"This coupon requires a minimum order of {coupon.minimum_order_amount}.",
        )

    # Free shipping is not a price cut, so an unscoped one is fine on an offer.
    needs_items = coupon.is_scoped or coupon.discount_type != CouponDiscountType.FREE_SHIPPING
    if needs_items and not _applicable_items(coupon, items):
        raise ApplicationError(
            ErrorCodes.COUPON_NOT_APPLICABLE,
            "الكود ده مش بيتطبق على العروض ولا على المنتجات اللي في السلة.",
        )

    return coupon


def compute_discount(*, coupon: Coupon, items, subtotal: Money) -> Money:
    """Returns the discount amount (not free-shipping — that's handled by checkout's shipping step)."""
    applicable = _applicable_items(coupon, items)
    applicable_subtotal = sum((i.line_total for i in applicable), start=Money(0, subtotal.currency))

    if coupon.discount_type == CouponDiscountType.FREE_SHIPPING:
        return Money(0, subtotal.currency)

    if coupon.discount_type == CouponDiscountType.PERCENTAGE:
        discount = applicable_subtotal * (coupon.percentage_value / 100)
    elif coupon.discount_type == CouponDiscountType.FIXED_AMOUNT:
        discount = min(coupon.fixed_amount_value, applicable_subtotal)
    else:
        discount = Money(0, subtotal.currency)

    if coupon.maximum_discount_amount and discount > coupon.maximum_discount_amount:
        discount = coupon.maximum_discount_amount

    # A percentage of a total carries four places; charge and show two.
    return quantize_money(discount)


def record_usage(*, coupon: Coupon, user, order, discount_amount: Money):
    """
    Record that this coupon was used on this order. Idempotent.

    `create` here was a latent double-count: order confirmation is reachable
    more than once for the same order (a cash-on-delivery order is confirmed at
    checkout and again when the cash is collected, and a re-delivered gateway
    webhook can confirm one too). Each extra row spent another unit of the
    coupon's global limit and another of the customer's per-user limit, so a
    code capped at 100 uses would die after fifty orders.
    """
    usage, _ = CouponUsage.objects.get_or_create(
        coupon=coupon,
        order=order,
        defaults={"user": user, "discount_amount": discount_amount},
    )
    return usage


def release_usage(*, order) -> int:
    """
    Give back the coupon use an order had reserved. Returns how many rows went.

    A use is reserved when the order is created (see
    checkout.services.create_order_from_cart), so an order that is then
    cancelled — by the customer, by staff, or by the sweep that drops unpaid
    card orders — must hand it back, or a single-use code would be spent on an
    order that never happened. The row is deleted rather than flagged because
    the limits are counted from these rows, and every query that counts them
    would otherwise have to remember to skip the released ones.
    """
    deleted, _ = CouponUsage.objects.filter(order=order).delete()
    return deleted
