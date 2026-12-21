from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.attributes.serializers import AttributeValueSerializer
from apps.brands.serializers import BrandSerializer
from apps.categories.serializers import CategoryListSerializer
from apps.catalog.models import (
    BundleItem,
    Product,
    ProductImage,
    ProductVariant,
    ProductVideo,
)
from apps.inventory.services import get_or_create_item
from apps.reviews.selectors import public_rating


class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = ["id", "image", "alt_text", "is_primary", "sort_order", "variant"]


class ProductVideoSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductVideo
        fields = ["id", "video_url", "thumbnail", "provider", "duration_seconds"]


def _stock_fields(item) -> dict:
    return {
        "available_quantity": item.available_quantity,
        "is_low_stock": item.is_low_stock,
        "is_out_of_stock": item.is_out_of_stock,
    }


class ProductVariantSerializer(serializers.ModelSerializer):
    attributes = AttributeValueSerializer(source="attribute_values", many=True, read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    stock = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = [
            "id", "sku", "barcode", "name_suffix", "price", "compare_at_price", "weight_grams",
            "is_default", "attributes", "images", "stock",
        ]

    def get_stock(self, obj):
        item = get_or_create_item(obj)
        return _stock_fields(item)


class BundleItemSerializer(serializers.ModelSerializer):
    component = ProductVariantSerializer(source="component_variant", read_only=True)

    class Meta:
        model = BundleItem
        fields = ["id", "component", "quantity"]


def _primary(product):
    images = product.images.all()
    return next((i for i in images if i.is_primary), None) or next(iter(images), None)


def _sold_count_min(context):
    """The shop's threshold, read once per response (a list shares one context)."""
    if "_sold_count_min" not in context:
        from apps.content.models import SiteSettings

        context["_sold_count_min"] = SiteSettings.load().sold_count_min
    return context["_sold_count_min"]


def public_sold_count(obj, context):
    """
    Jars sold, for the storefront's units-sold line: only once it reaches the
    shop's threshold (a "sold 2" line does more harm than none), and only
    where the view annotated `units_sold`. Otherwise None and nothing shows.
    """
    sold = getattr(obj, "units_sold", None)
    minimum = _sold_count_min(context)
    if sold is None or not minimum or sold < minimum:
        return None
    return sold


class PublicRatingMixin(serializers.Serializer):
    """`rating_count` and `rating_average` from approved reviews only — the
    same reviews the product's public reviews endpoint lists."""

    rating_count = serializers.SerializerMethodField()
    rating_average = serializers.SerializerMethodField()

    def get_rating_count(self, obj) -> int:
        return public_rating(obj)[0]

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_rating_average(self, obj):
        average = public_rating(obj)[1]
        return float(average) if average is not None else None


class ProductListSerializer(PublicRatingMixin, serializers.ModelSerializer):
    brand = BrandSerializer(read_only=True)
    category = CategoryListSerializer(read_only=True)
    primary_image = serializers.SerializerMethodField()
    secondary_image = serializers.SerializerMethodField()
    computed_badges = serializers.SerializerMethodField()
    in_stock = serializers.SerializerMethodField()
    sold_count = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id", "name_en", "name_ar", "slug", "short_description", "brand", "category",
            "price", "compare_at_price", "product_type", "badges", "computed_badges",
            "primary_image", "secondary_image", "in_stock", "featured", "sold_count",
            "rating_count", "rating_average",
        ]

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_sold_count(self, obj):
        return public_sold_count(obj, self.context)

    def get_primary_image(self, obj):
        image = _primary(obj)
        return ProductImageSerializer(image).data if image else None

    @extend_schema_field(ProductImageSerializer(allow_null=True))
    def get_secondary_image(self, obj):
        """The side shot a card crossfades to on hover: the first image after
        the primary one (by sort order, then upload order) that shows the same
        jar from another angle. That is a product-level photo, or, when the
        shop filed its photos under sizes, another photo of the primary's own
        size. A photo of a different size is left out — it shows another jar,
        not another angle."""
        primary = _primary(obj)
        if primary is None:
            return None
        others = [i for i in obj.images.all() if i.pk != primary.pk]
        same_jar = [i for i in others if i.variant_id is None] or [
            i for i in others if primary.variant_id is not None and i.variant_id == primary.variant_id
        ]
        same_jar.sort(key=lambda i: (i.sort_order, i.pk))
        return ProductImageSerializer(same_jar[0]).data if same_jar else None

    def get_computed_badges(self, obj) -> list[str]:
        badges = list(obj.badges)
        variants = list(obj.variants.filter(is_active=True))
        if variants:
            items = [get_or_create_item(v) for v in variants]
            if all(i.is_out_of_stock for i in items):
                badges.append("OUT_OF_STOCK")
            elif any(i.is_low_stock for i in items):
                badges.append("LOW_STOCK")
        if obj.compare_at_price and obj.price < obj.compare_at_price:
            badges.append("SALE")
        return badges

    def get_in_stock(self, obj) -> bool:
        variants = list(obj.variants.filter(is_active=True))
        # A product with no size cannot go in a cart (cart lines are sizes), so
        # it is not "in stock" — reporting True put a dead add button on cards.
        if not variants:
            return False
        return any(not get_or_create_item(v).is_out_of_stock for v in variants)


class ProductDetailSerializer(PublicRatingMixin, serializers.ModelSerializer):
    brand = BrandSerializer(read_only=True)
    category = CategoryListSerializer(read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    videos = ProductVideoSerializer(many=True, read_only=True)
    variants = serializers.SerializerMethodField()
    attributes = AttributeValueSerializer(source="attribute_values", many=True, read_only=True)
    bundle_items = BundleItemSerializer(many=True, read_only=True)
    computed_badges = serializers.SerializerMethodField()
    sold_count = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id", "name_en", "name_ar", "slug", "sku", "barcode", "description", "short_description",
            "brand", "category", "product_type", "price", "compare_at_price", "tax_category",
            "weight_grams", "packaging_type", "badges", "computed_badges", "food_metadata", "honey_metadata",
            "images", "videos", "variants", "attributes", "bundle_items", "seo_title", "seo_description",
            "sold_count", "rating_count", "rating_average",
        ]

    @extend_schema_field(ProductVariantSerializer(many=True))
    def get_variants(self, obj):
        # A size switched off in the dashboard is off the shelf: it must not be
        # offered on the page, in the schema or in the price guides.
        # Filtered in Python so the view's prefetch still serves it.
        active = [v for v in obj.variants.all() if v.is_active]
        return ProductVariantSerializer(active, many=True, context=self.context).data

    def get_computed_badges(self, obj) -> list[str]:
        return ProductListSerializer().get_computed_badges(obj)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_sold_count(self, obj):
        return public_sold_count(obj, self.context)
