from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions
from rest_framework.filters import search_smart_split
from rest_framework.generics import ListAPIView

from apps.catalog.filters import ProductFilter
from apps.catalog.models import Product, ProductStatus
from apps.catalog.serializers import ProductListSerializer
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.reviews.selectors import with_ratings
from apps.search.spelling import every_word_in, fold_words, record_search, with_search_text


@extend_schema(
    tags=["Search"],
    parameters=[OpenApiParameter("q", str, OpenApiParameter.QUERY, required=True, description="Search query, e.g. ?q=honey")],
)
class ProductSearchView(ListAPIView):
    """
    Full-text search across name, description, SKU, barcode, brand, category
    (spec §28-29), plus every product whose text holds all the words typed,
    however they are spelled (apps.search.spelling). Names first, then rank.
    """

    serializer_class = ProductListSerializer
    permission_classes = [permissions.AllowAny]
    filterset_class = ProductFilter
    ordering_fields = ["price", "created_at", "rank"]
    throttle_scope = "search"

    def get_queryset(self):
        query = self.request.query_params.get("q", "").strip()
        if not query:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "Query parameter 'q' is required.")
        words = fold_words(search_smart_split(query))
        if not words:  # nothing but quotes or commas
            return Product.objects.none()

        vector = SearchVector("name_en", weight="A") + SearchVector("name_ar", weight="A") + \
            SearchVector("sku", weight="B") + SearchVector("barcode", weight="B") + \
            SearchVector("brand__name", weight="C") + SearchVector("category__name_en", weight="C") + \
            SearchVector("description", weight="D")
        search_query = SearchQuery(query)

        return with_ratings(
            with_search_text(Product.objects.filter(status=ProductStatus.ACTIVE, published=True), words)
            .alias(vector=vector)
            .annotate(rank=SearchRank(vector, search_query))
            # Not `rank > 0`: Postgres ranks a two-word miss just above zero.
            .filter(Q(vector=search_query) | every_word_in("search_text", words))
            .select_related("brand", "category")
            .prefetch_related("images", "variants")
            .order_by("-name_match", "-rank", "-pk")
        )

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        record_search(self.paginator.page)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)
