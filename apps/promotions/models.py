from django.db import models
from djmoney.models.fields import MoneyField

from apps.core.models import BaseModel


class PromotionType(models.TextChoices):
    PERCENTAGE = "percentage", "Percentage discount"
    FIXED_AMOUNT = "fixed_amount", "Fixed discount"
    FREE_SHIPPING = "free_shipping", "Free shipping"
    BUY_X_GET_Y = "buy_x_get_y", "Buy X get Y (incl. BOGO)"
    BUNDLE_DISCOUNT = "bundle_discount", "Bundle discount"


class Promotion(BaseModel):
    """
    Automatic promotion — applies at checkout without a customer-entered
    code (spec §32). Flash sales use start_date/end_date; category/brand
    promotions use the `categories`/`brands` scope fields.
    """

    name = models.CharField(max_length=150)
    description = models.CharField(max_length=255, blank=True)
    promotion_type = models.CharField(max_length=20, choices=PromotionType.choices)

    percentage_value = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    fixed_amount_value = MoneyField(max_digits=12, decimal_places=2, default_currency="EGP", null=True, blank=True)

    buy_quantity = models.PositiveIntegerField(null=True, blank=True, help_text="X in buy X get Y")
    get_quantity = models.PositiveIntegerField(null=True, blank=True, help_text="Y in buy X get Y")
    get_discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=100, help_text="Discount applied to the 'get' items — 100 = free"
    )

    products = models.ManyToManyField("catalog.Product", blank=True, related_name="promotions")
    categories = models.ManyToManyField("categories.Category", blank=True, related_name="promotions")
    brands = models.ManyToManyField("brands.Brand", blank=True, related_name="promotions")

    start_date = models.DateTimeField(null=True, blank=True)
    end_date = models.DateTimeField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=0, help_text="Higher priority wins when promotions are not stackable")
    stackable = models.BooleanField(default=False)
    # Buy X get Y counted per size: the cycles are counted within each variant
    # (same product AND same size), and each variant's own units are the ones
    # discounted — so ½ kg clover + 1 kg sidr never make a pair. Off, the
    # quantities of every matched line are pooled (the original behaviour).
    per_variant = models.BooleanField(
        default=False, help_text="Buy X get Y: count the pairs within each product size, never across sizes or products",
    )
    # Off: the promotion steps aside whenever the order carries a coupon
    # (WELCOME, a reorder code, any code) — the coupon replaces it, never both.
    combinable_with_coupons = models.BooleanField(
        default=True, help_text="Off: skipped whenever a coupon is applied — the coupon is used instead",
    )
    is_active = models.BooleanField(default=True)
    # Marks a promotion the dashboard manages itself (e.g. the free-shipping
    # switches on the offers screen), so it is found by role, not by a name
    # staff might change. Null on everything created by hand.
    key = models.CharField(max_length=40, null=True, blank=True, unique=True, editable=False)

    class Meta:
        ordering = ["-priority"]
        indexes = [models.Index(fields=["is_active", "start_date", "end_date"])]

    def __str__(self):
        return self.name

    @property
    def is_scoped(self) -> bool:
        return self.products.exists() or self.categories.exists() or self.brands.exists()
