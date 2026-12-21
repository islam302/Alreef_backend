from django.db.models import Q
from django.utils import timezone
from djmoney.money import Money

from apps.core.money import quantize_money
from apps.promotions.models import Promotion, PromotionType

# A promotion scoped to the `offers` category covers whatever is on sale, not
# the products filed under it: "offers" is a price rule (see
# apps.catalog.filters.OFFERS_SLUG), so a new offer is covered the moment it
# gets a compare-at price — e.g. «شحن مجاني على العروض».
OFFERS_SLUG = "offers"


def is_on_sale(product) -> bool:
    """The same rule as `apps.catalog.filters.on_sale_q`, for one product."""
    compare_at, price = product.compare_at_price, product.price
    return compare_at is not None and price is not None and price < compare_at


def covers_offers(promotion: Promotion) -> bool:
    """
    Only free shipping reads `offers` as "anything on sale". A percentage,
    fixed or buy-X-get-Y promotion scoped to `offers` keeps meaning the
    products filed under that category, so it can never stack a second
    discount onto every sale item in the store.
    """
    if promotion.promotion_type != PromotionType.FREE_SHIPPING:
        return False
    return any(c.slug == OFFERS_SLUG for c in promotion.categories.all())


def get_active_promotions():
    now = timezone.now()
    return (
        Promotion.objects.filter(is_active=True)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=now))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=now))
        .prefetch_related("products", "categories", "brands")
    )


def _scope_ids(promotion: Promotion):
    """
    The promotion's product/category/brand ids, read from the prefetched sets.

    `.filter().exists()` and `is_scoped` ignore a prefetch, so every promotion
    cost up to six queries per cart line, on every cart and checkout request.
    """
    cached = getattr(promotion, "_scope_ids_cache", None)
    if cached is None:
        cached = (
            {p.pk for p in promotion.products.all()},
            {c.pk for c in promotion.categories.all()},
            {b.pk for b in promotion.brands.all()},
        )
        promotion._scope_ids_cache = cached
    return cached


def _matches_scope(promotion: Promotion, product) -> bool:
    product_ids, category_ids, brand_ids = _scope_ids(promotion)
    if not (product_ids or category_ids or brand_ids):
        # An empty scope is the whole store — but only for a promotion staff
        # wrote that way. A dashboard-managed one whose last product was
        # deleted covers nothing, never every order.
        return not promotion.key
    if covers_offers(promotion) and is_on_sale(product):
        return True
    return product.pk in product_ids or product.category_id in category_ids or product.brand_id in brand_ids


def skips_for_coupon(promotion: Promotion, coupon_code: str = "") -> bool:
    """
    A promotion that is not `combinable_with_coupons` gives way to any code on
    the order — WELCOME, a reorder RE- code, anything: the customer gets the
    coupon instead, never both.
    """
    return bool(coupon_code) and not promotion.combinable_with_coupons


def compute_promotions_for_items(items, currency: str = "EGP", *, coupon_code: str = ""):
    """
    items: iterable with `.variant.product`, `.quantity`, `.unit_price_snapshot` / `.line_total`.
    Returns (total_discount: Money, applied: list[{"promotion": Promotion, "discount": Money}], free_shipping: bool)
    Non-stackable promotions: only the highest-priority match per matched
    item scope is applied; stackable promotions always add on top.
    `coupon_code`: the code on the order, if any — promotions that do not
    combine with coupons (`combinable_with_coupons=False`) are left out.
    """
    promotions = list(get_active_promotions())
    total_discount = Money(0, currency)
    applied = []
    free_shipping = False
    non_stackable_applied = False

    for promotion in promotions:
        if not promotion.stackable and non_stackable_applied:
            continue
        if skips_for_coupon(promotion, coupon_code):
            continue

        matching_items = [i for i in items if _matches_scope(promotion, i.variant.product)]
        if not matching_items:
            continue

        # Rounded per promotion, so the amounts listed as applied add up to the
        # discount charged.
        discount = quantize_money(_discount_for_promotion(promotion, matching_items, currency))
        if promotion.promotion_type == PromotionType.FREE_SHIPPING:
            free_shipping = True

        if discount.amount > 0 or promotion.promotion_type == PromotionType.FREE_SHIPPING:
            applied.append({"promotion": promotion, "discount": discount})
            total_discount += discount
            if not promotion.stackable:
                non_stackable_applied = True

    return total_discount, applied, free_shipping


def _discount_for_promotion(promotion: Promotion, items, currency: str) -> Money:
    subtotal = sum((i.line_total for i in items), start=Money(0, currency))

    if promotion.promotion_type == PromotionType.PERCENTAGE:
        return subtotal * (promotion.percentage_value / 100)

    if promotion.promotion_type == PromotionType.FIXED_AMOUNT:
        return min(promotion.fixed_amount_value, subtotal)

    if promotion.promotion_type == PromotionType.BUY_X_GET_Y:
        return _buy_x_get_y_discount(promotion, items, currency)

    return Money(0, currency)


def _buy_x_get_y_discount(promotion: Promotion, items, currency: str) -> Money:
    x, y = promotion.buy_quantity or 0, promotion.get_quantity or 0
    if x <= 0 or y <= 0:
        return Money(0, currency)

    if promotion.per_variant:
        # Each size is its own pool: 2 × wax 1 kg is a pair, wax 1 kg + wax
        # ½ kg (or wax + clover) is not.
        by_variant = {}
        for i in items:
            by_variant.setdefault(i.variant.pk, []).append(i)
        total = Money(0, currency)
        for lines in by_variant.values():
            total += _buy_x_get_y_pool(promotion, lines, currency, x, y)
        return total
    return _buy_x_get_y_pool(promotion, items, currency, x, y)


def _buy_x_get_y_pool(promotion: Promotion, items, currency: str, x: int, y: int) -> Money:
    total_qty = sum(i.quantity for i in items)
    cycle = x + y
    free_units = (total_qty // cycle) * y
    if free_units <= 0:
        return Money(0, currency)

    # Discount the cheapest units first (customer-favorable, standard BOGO behavior).
    unit_prices = sorted(
        (i.unit_price_snapshot for i in items for _ in range(i.quantity)),
        key=lambda m: m.amount,
    )
    discounted_units = unit_prices[:free_units]
    total = sum(discounted_units, start=Money(0, currency)) if discounted_units else Money(0, currency)
    return total * (promotion.get_discount_percent / 100)


# ---------------------------------------------------------------------------
# Free shipping, managed from the dashboard's offers screen
# ---------------------------------------------------------------------------
# One automatic free-shipping promotion the dashboard owns: the products staff
# switch on, plus (optionally) everything on sale through the `offers` scope.
# A cart holding any of them ships free — the rule every free-shipping
# promotion already follows at checkout and on the storefront.
FREE_SHIPPING_KEY = "dashboard-free-shipping"
FREE_SHIPPING_NAME = "شحن مجاني"
# What deploy/scripts/offers-free-shipping.py created by hand before this
# screen existed; adopted rather than duplicated.
_LEGACY_FREE_SHIPPING_NAME = "شحن مجاني على العروض"


def _free_shipping_promotion(*, for_update: bool = False) -> Promotion | None:
    queryset = Promotion.objects.select_for_update() if for_update else Promotion.objects.all()
    promotion = queryset.filter(key=FREE_SHIPPING_KEY).first()
    if promotion is None:
        promotion = queryset.filter(
            key__isnull=True, promotion_type=PromotionType.FREE_SHIPPING, name=_LEGACY_FREE_SHIPPING_NAME,
        ).first()
    return promotion


def _is_live(promotion: Promotion) -> bool:
    now = timezone.now()
    return (
        promotion.is_active
        and (promotion.start_date is None or promotion.start_date <= now)
        and (promotion.end_date is None or promotion.end_date >= now)
    )


def free_shipping_state() -> dict:
    """What ships free right now, as the offers screen shows it."""
    promotion = _free_shipping_promotion()
    if promotion is None or not _is_live(promotion):
        return {"all_offers": False, "product_ids": []}
    return {
        "all_offers": promotion.categories.filter(slug=OFFERS_SLUG).exists(),
        "product_ids": sorted(promotion.products.values_list("pk", flat=True)),
    }


def set_free_shipping(*, products_on=(), products_off=(), all_offers: bool | None = None) -> dict:
    """
    Switch free shipping on or off for products and/or for everything on sale.

    The promotion is switched off whenever it covers nothing: an empty scope
    reads as "the whole store" everywhere else, and that must never be the
    result of turning the last product off.
    """
    from django.db import transaction

    from apps.categories.models import Category

    with transaction.atomic():
        promotion = _free_shipping_promotion(for_update=True)
        if promotion is None:
            # get_or_create on the unique key: two first saves at once end up
            # with one promotion, not an IntegrityError.
            Promotion.objects.get_or_create(
                key=FREE_SHIPPING_KEY,
                defaults={"name": FREE_SHIPPING_NAME, "promotion_type": PromotionType.FREE_SHIPPING, "is_active": False},
            )
            promotion = _free_shipping_promotion(for_update=True)
        if not _is_live(promotion):
            # Paused or expired (e.g. from the Django admin): the screen showed
            # nothing shipping free, so start from exactly that.
            promotion.products.clear()
            promotion.categories.clear()
        # The dashboard owns this promotion's whole scope: nothing it cannot
        # show may keep shipping free behind its back.
        promotion.brands.clear()
        promotion.categories.remove(*promotion.categories.exclude(slug=OFFERS_SLUG))

        if all_offers is not None:
            offers = Category.objects.filter(slug=OFFERS_SLUG).first()
            if all_offers:
                if offers is None:
                    # A scope marker, not a shelf: hidden from the storefront's
                    # category lists (its offers filter is a price rule).
                    offers = Category.objects.create(slug=OFFERS_SLUG, name_en="Offers", name_ar="العروض", is_active=False)
                promotion.categories.add(offers)
            elif offers is not None:
                promotion.categories.remove(offers)
        if products_on:
            promotion.products.add(*products_on)
        if products_off:
            promotion.products.remove(*products_off)

        promotion.key = FREE_SHIPPING_KEY
        promotion.start_date = promotion.end_date = None
        promotion.stackable = True
        promotion.is_active = promotion.products.exists() or promotion.categories.exists()
        promotion.save()
    return free_shipping_state()
