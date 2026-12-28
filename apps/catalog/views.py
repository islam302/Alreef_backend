import logging

from django.db.models import Case, F, IntegerField, Q, Value, When
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.filters import OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.views import APIView

from apps.catalog.filters import ProductFilter
from apps.catalog.models import Product, ProductStatus
from apps.catalog.serializers import ProductDetailSerializer, ProductListSerializer
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.response import success_response
from apps.core.schema import envelope
from apps.orders.selectors import units_sold_subquery
from apps.reviews.selectors import rating_average_subquery, rating_count_subquery
from apps.search.spelling import SpellingSearchFilter, record_search

logger = logging.getLogger(__name__)

PRODUCT_LIST_PREFETCH = ["images", "variants__attribute_values__attribute", "variants__images", "attribute_values__attribute"]


def _published_products():
    return (
        Product.objects.filter(status=ProductStatus.ACTIVE, published=True)
        .select_related("brand", "category")
        .prefetch_related(*PRODUCT_LIST_PREFETCH)
        .annotate(
            units_sold=units_sold_subquery(),
            rating_count=rating_count_subquery(),
            rating_average=rating_average_subquery(),
        )
    )


# The shop's own order: offers first, then what the shop marked best seller,
# then its featured picks, then newest. `?ordering=recommended` asks for it by
# name; it is also what the list returns when no ordering is given.
RECOMMENDED_ORDERING = ["-offer_rank", "-best_rank", "-featured", "-created_at"]


class StoreOrderingFilter(OrderingFilter):
    def get_ordering(self, request, queryset, view):
        ordering = self.get_shop_ordering(request, queryset, view)
        # In a search the products named so come before those that only mention
        # it, unless the shopper sorted by something else (price, newest).
        if "name_match" in queryset.query.annotations and ordering[0] in ("-units_sold", RECOMMENDED_ORDERING[0]):
            return ["-name_match", *ordering]
        return ordering

    def get_shop_ordering(self, request, queryset, view):
        if request.query_params.get(self.ordering_param, "").strip() == "recommended":
            return RECOMMENDED_ORDERING
        ordering = super().get_ordering(request, queryset, view)
        if ordering and any(field.lstrip("-") == "units_sold" for field in ordering):
            # Best sellers; products that sold the same keep the shop's own order.
            ordering = [*ordering, *RECOMMENDED_ORDERING, "-pk"]
        return ordering


@extend_schema(tags=["Products"])
class ProductListView(ListAPIView):
    serializer_class = ProductListSerializer
    permission_classes = [permissions.AllowAny]
    filterset_class = ProductFilter
    search_fields = ["search_text", "sku", "barcode"]  # search_text: apps.search.spelling
    filter_backends = [DjangoFilterBackend, SpellingSearchFilter, StoreOrderingFilter]
    ordering_fields = ["price", "created_at", "name_en", "units_sold"]
    ordering = RECOMMENDED_ORDERING

    # Browsing the shelves (home sections, a category, the shop page) is a
    # public read budgeted as "catalog"; a free-text search keeps the stricter
    # "search" budget (chosen per request in `initial`, before the throttles run).
    throttle_scope = "catalog"

    def initial(self, request, *args, **kwargs):
        if request.query_params.get("search"):
            self.throttle_scope = "search"
        super().initial(request, *args, **kwargs)

    def get_queryset(self):
        return _published_products().annotate(
            offer_rank=Case(
                When(compare_at_price__isnull=False, price__lt=F("compare_at_price"), then=Value(1)),
                default=Value(0), output_field=IntegerField(),
            ),
            best_rank=Case(
                When(badges__contains=["BEST_SELLER"], then=Value(1)),
                default=Value(0), output_field=IntegerField(),
            ),
        )

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if request.query_params.get("search", "").strip():
            record_search(self.paginator.page)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)


@extend_schema(tags=["Products"])
class ProductDetailView(RetrieveAPIView):
    throttle_scope = "catalog"  # public read: apps.core.throttling
    serializer_class = ProductDetailSerializer
    permission_classes = [permissions.AllowAny]
    lookup_field = "slug"

    def get_queryset(self):
        return _published_products()

    def retrieve(self, request, *args, **kwargs):
        try:
            product = self.get_object()
        except Http404:
            destination = _retired_product_destination(kwargs.get("slug"))
            if destination is None:
                raise
            raise ApplicationError(ErrorCodes.PRODUCT_NOT_FOUND, "Product not found.", destination) from None
        _track_recently_viewed(request, product)
        return success_response(self.get_serializer(product).data)


def _retired_product_destination(slug):
    """
    Where an old link to a product the shop took off sale should land.

    An archived or unpublished product keeps its slug, and its old links live on
    in Facebook posts, WhatsApp chats and search results: sending those visitors
    to the 404 page lost them (the White Friday offer did, for weeks). They now
    go to the product's category, which sells what replaced it. A slug that
    never existed still gets a plain 404.
    """
    if not slug:
        return None
    product = Product.objects.filter(slug=slug).select_related("category").first()
    category = product.category if product else None
    if not category or not category.is_active:
        return {"redirect_to": "/products"} if product else None
    return {"redirect_to": f"/products/{category.slug}"}


def _track_recently_viewed(request, product):
    """
    Remember that this visitor looked at this product.

    Wrapped in its own transaction and its own except: this is a convenience
    feature on the busiest page in the shop, and it must never be the reason
    the page fails. It already was once — a unique constraint that Postgres
    silently ignored (NULL is distinct from NULL) let duplicate rows in, and
    update_or_create then raised MultipleObjectsReturned on every later view,
    so the product page stayed broken for that visitor for good. The
    constraint is fixed in migration 0004; this is the second line of defence
    so the next surprise costs a log line instead of the page.
    """
    from django.db import transaction

    from apps.catalog.models import RecentlyViewed

    try:
        user = request.user if request.user.is_authenticated else None
        session_key = None if user else request.session.session_key
        # A visitor with no session yet is not given one here: a product page
        # read must not write (a cookie-less loop used to add a session and a
        # row per request). Their history starts once something else — the
        # first cart item — has opened a session.
        if user is None and not session_key:
            return
        with transaction.atomic():
            RecentlyViewed.objects.update_or_create(
                user=user,
                session_key=session_key,
                product=product,
                defaults={},
            )
            RecentlyViewed.trim_history(user=user, session_key=session_key)
    except Exception:  # noqa: BLE001 - never let tracking break the page
        logger.warning("recently-viewed tracking failed for product %s", product.pk, exc_info=True)


@extend_schema(tags=["Products"], responses=envelope(ProductListSerializer, many=True, name="RelatedProducts"))
class RelatedProductsView(APIView):
    """Rule-based: same category, excluding self, featured first. Architecture
    supports swapping in ML-based recommendations later without changing the
    endpoint contract (spec §27)."""
    throttle_scope = "catalog"  # public read: apps.core.throttling

    permission_classes = [permissions.AllowAny]

    def get(self, request, slug):
        product = _published_products().filter(slug=slug).first()
        if not product:
            raise ApplicationError(ErrorCodes.PRODUCT_NOT_FOUND, "Product not found.")
        related = (
            _published_products()
            .filter(category=product.category)
            .exclude(pk=product.pk)
            .order_by("-featured", "-created_at")[:12]
        )
        return success_response(ProductListSerializer(related, many=True).data)


@extend_schema(tags=["Products"], responses=envelope(ProductListSerializer, many=True, name="RecentlyViewed"))
class RecentlyViewedView(APIView):
    throttle_scope = "catalog"  # public read: apps.core.throttling
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from apps.catalog.models import RecentlyViewed

        user = request.user if request.user.is_authenticated else None
        session_key = None if user else request.session.session_key
        # No user and no session means no history. Filtering on a null key would
        # match the rows of signed-in customers, which carry no session key.
        if user is None and not session_key:
            return success_response([])
        qs = RecentlyViewed.objects.filter(user=user) if user else RecentlyViewed.objects.filter(session_key=session_key)
        product_ids = list(qs.order_by("-viewed_at").values_list("product_id", flat=True)[:20])
        products = _published_products().filter(id__in=product_ids)
        products_by_id = {p.id: p for p in products}
        ordered = [products_by_id[pid] for pid in product_ids if pid in products_by_id]
        return success_response(ProductListSerializer(ordered, many=True).data)
