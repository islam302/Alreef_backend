from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Avg, Count, FloatField, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce

from apps.reviews.models import Review


def _approved_reviews(product_ref):
    return Review.objects.filter(product=OuterRef(product_ref), approved=True).order_by().values("product")


def rating_count_subquery(product_ref="pk"):
    """
    Approved reviews of a product: the same set its public reviews endpoint
    lists (`ProductReviewListView`), so the stars a search engine is shown
    match the reviews a shopper can read. Unmoderated reviews never count.

    A correlated subquery rather than a join + Count, like
    `units_sold_subquery`: it can sit next to other annotations and filters
    that join many-valued relations without multiplying them.
    """
    counted = _approved_reviews(product_ref).annotate(n=Count("pk")).values("n")
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)


def rating_average_subquery(product_ref="pk"):
    """Average star rating of a product's approved reviews; NULL with none."""
    averaged = _approved_reviews(product_ref).annotate(avg=Avg("rating")).values("avg")
    return Subquery(averaged, output_field=FloatField())


def with_ratings(queryset):
    return queryset.annotate(rating_count=rating_count_subquery(), rating_average=rating_average_subquery())


def public_rating(product) -> tuple[int, Decimal | None]:
    """
    (count, average rounded to one place) for a product, from approved reviews
    only. Uses the queryset's annotations when present, or one aggregate
    query for a product loaded elsewhere (a wishlist line, a search hit).
    """
    if hasattr(product, "rating_count"):
        count, average = product.rating_count or 0, product.rating_average
    else:
        # Kept on the instance so the count and average fields share one query.
        if not hasattr(product, "_approved_rating"):
            product._approved_rating = Review.objects.filter(product=product, approved=True).aggregate(
                n=Count("pk"), avg=Avg("rating"),
            )
        count, average = product._approved_rating["n"] or 0, product._approved_rating["avg"]
    if not count or average is None:
        return 0, None
    return count, Decimal(str(average)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
