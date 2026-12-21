from rest_framework import serializers

from apps.promotions.models import Promotion
from apps.promotions.services import covers_offers


class PromotionScopeSerializer(serializers.Serializer):
    """
    What a promotion covers, so the storefront can say "free shipping" on the
    products it really applies to. All empty = the whole store. `offers` =
    anything on sale right now. Read from the prefetched sets.
    """

    product_ids = serializers.SerializerMethodField()
    category_slugs = serializers.SerializerMethodField()
    brand_slugs = serializers.SerializerMethodField()
    offers = serializers.SerializerMethodField()

    def get_product_ids(self, obj) -> list[int]:
        return sorted(p.pk for p in obj.products.all())

    def get_category_slugs(self, obj) -> list[str]:
        return sorted(c.slug for c in obj.categories.all())

    def get_brand_slugs(self, obj) -> list[str]:
        return sorted(b.slug for b in obj.brands.all())

    def get_offers(self, obj):
        return covers_offers(obj)


class PromotionSerializer(serializers.ModelSerializer):
    scope = PromotionScopeSerializer(source="*", read_only=True)

    class Meta:
        model = Promotion
        fields = [
            "id", "name", "description", "promotion_type", "percentage_value", "fixed_amount_value",
            "buy_quantity", "get_quantity", "get_discount_percent", "per_variant", "combinable_with_coupons", "start_date", "end_date", "scope",
        ]
