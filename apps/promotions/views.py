from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.generics import ListAPIView

from apps.core.response import success_response
from apps.promotions.services import _scope_ids, get_active_promotions
from apps.promotions.serializers import PromotionSerializer


@extend_schema(tags=["Promotions"])
class ActivePromotionListView(ListAPIView):
    throttle_scope = "catalog"  # public read: apps.core.throttling
    serializer_class = PromotionSerializer
    permission_classes = [permissions.AllowAny]
    pagination_class = None

    def get_queryset(self):
        return get_active_promotions()

    def list(self, request, *args, **kwargs):
        # A dashboard-managed promotion left with an empty scope covers
        # nothing (services._matches_scope); listed, the storefront would read
        # that empty scope as "the whole store".
        promotions = [p for p in self.get_queryset() if not p.key or any(_scope_ids(p))]
        return success_response(self.get_serializer(promotions, many=True).data)
