"""
The store's books: what each order cost us and what is left after running costs.

Sale prices live on the order. What we paid lives here and on two snapshots:
`OrderItem.unit_cost` (the supplier price of the size when the order was
placed) and `Order.shipping_cost` (what the courier charges per order). The
running costs that are not tied to an order (salaries, ads, rent) are
`Expense` rows, entered by hand from the dashboard.
"""

import math
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from apps.core.models import BaseModel


class AccountingSettings(BaseModel):
    """One row. What the courier charges us for each order we ship, and for one it brings back."""

    shipping_cost_per_order = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("85.00"), validators=[MinValueValidator(0)],
    )
    #: What the courier charges for a parcel it brings back undelivered.
    return_cost_per_order = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("40.00"), validators=[MinValueValidator(0)],
    )
    #: The weight `shipping_cost_per_order` already covers.
    weight_free_kg = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal("1.000"), validators=[MinValueValidator(0)],
    )
    #: What the courier adds for every started kg past `weight_free_kg`.
    weight_extra_kg_cost = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("5.00"), validators=[MinValueValidator(0)],
    )

    class Meta:
        verbose_name = "Accounting settings"
        verbose_name_plural = "Accounting settings"

    def __str__(self):
        return "Accounting settings"

    @classmethod
    def load(cls) -> "AccountingSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def courier_cost_for_weight(self, weight_kg) -> Decimal:
        """What the courier charges for a parcel of `weight_kg`: see `courier_cost_for_weight`."""
        return courier_cost_for_weight(
            weight_kg, base=self.shipping_cost_per_order,
            free_kg=self.weight_free_kg, extra_per_kg=self.weight_extra_kg_cost,
        )


def courier_cost_for_weight(weight_kg, *, base, free_kg, extra_per_kg) -> Decimal:
    """
    The base rate covers the first `free_kg`; every started kg after that adds
    `extra_per_kg`. With base 85, 1 kg free and 5 per kg: 1.0 kg -> 85,
    1.2 kg -> 90, 2.0 kg -> 90, 2.5 kg -> 95.
    """
    base = Decimal(base)
    weight = Decimal(str(weight_kg or 0))
    free_kg, extra_per_kg = Decimal(free_kg), Decimal(extra_per_kg)
    if weight <= free_kg or extra_per_kg <= 0:
        return base
    extra_kgs = math.ceil(weight - free_kg)
    return (base + extra_per_kg * extra_kgs).quantize(Decimal("0.01"))


class ExpenseCategory(models.TextChoices):
    SALARIES = "salaries", "رواتب"
    ADS = "ads", "إعلانات"
    PACKAGING = "packaging", "تغليف"
    RENT = "rent", "إيجار"
    OTHER = "other", "مصاريف تانية"


class Expense(BaseModel):
    """A running cost on a date: a month's salaries, an ad top-up, rent."""

    date = models.DateField(db_index=True)
    category = models.CharField(max_length=20, choices=ExpenseCategory.choices, default=ExpenseCategory.OTHER)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.get_category_display()} {self.amount} ({self.date})"
