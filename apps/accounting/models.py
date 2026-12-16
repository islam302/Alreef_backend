"""
The store's books: what each order cost us and what is left after running costs.

Sale prices live on the order. What we paid lives here and on two snapshots:
`OrderItem.unit_cost` (the supplier price of the size when the order was
placed) and `Order.shipping_cost` (what the courier charges per order). The
running costs that are not tied to an order (salaries, ads, rent) are
`Expense` rows, entered by hand from the dashboard.
"""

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

    class Meta:
        verbose_name = "Accounting settings"
        verbose_name_plural = "Accounting settings"

    def __str__(self):
        return "Accounting settings"

    @classmethod
    def load(cls) -> "AccountingSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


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
