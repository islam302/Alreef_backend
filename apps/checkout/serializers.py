from phonenumber_field.serializerfields import PhoneNumberField
from rest_framework import serializers

from apps.core.money import quantize_money
from apps.orders.models import PaymentMethodSnapshot
from apps.orders.serializers import OrderDetailSerializer
from apps.shipping.models import City, Governorate
from apps.users.models import Address


class LenientTextField(serializers.Field):
    """
    An optional answer that can never fail the checkout: a string is passed
    through (apps.orders.attribution keeps it only if it is a known choice),
    anything else becomes "".
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", "")
        kwargs.setdefault("allow_null", True)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        return data.strip()[:50] if isinstance(data, str) else ""

    def to_representation(self, value):
        return value


class CheckoutInputSerializer(serializers.Serializer):
    address_id = serializers.IntegerField()
    shipping_method_id = serializers.IntegerField(min_value=1)
    payment_method = serializers.ChoiceField(choices=PaymentMethodSnapshot.choices)
    coupon_code = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    # How the visitor reached the store (apps.orders.attribution cleans it).
    attribution = serializers.DictField(required=False, allow_empty=True)
    # «عرفتنا منين؟» (apps.orders.models.HeardFrom). An unknown answer is dropped, never an error.
    heard_from = LenientTextField()
    # The customer ticked «ابعتولي العروض على واتساب». Never assumed: absent is no.
    whatsapp_offers = serializers.BooleanField(required=False, default=False)
    # COD with a deposit: how the deposit is sent. Blank picks the first
    # configured route; ignored for every other payment method.
    deposit_route = serializers.ChoiceField(choices=["vodafone_cash", "instapay"], required=False, allow_blank=True, default="")


# ---------------------------------------------------------------------------
# Guest checkout
# ---------------------------------------------------------------------------
# A guest has no address book, so the address travels inline and is validated
# against the same model (and the same length limits) an account's saved address
# is. It is never saved as an Address row: there is no user to own it, and the
# order keeps its own snapshot anyway.


class GuestContactSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    # Required: it is how the courier reaches them, how a COD order is confirmed
    # by phone, and the secret half of looking the order up later.
    phone = PhoneNumberField()
    # Optional: without one the guest simply gets no emails.
    email = serializers.EmailField(required=False, allow_blank=True, default="")

    def validate_full_name(self, value):
        value = value.strip()
        if len(value) < 2:
            raise serializers.ValidationError("Please enter your name.")
        return value


class GuestAddressSerializer(serializers.ModelSerializer):
    governorate = serializers.PrimaryKeyRelatedField(queryset=Governorate.objects.filter(is_active=True))
    city = serializers.PrimaryKeyRelatedField(
        queryset=City.objects.filter(is_active=True), required=False, allow_null=True, default=None,
    )

    class Meta:
        model = Address
        fields = [
            "governorate", "city", "district", "street", "building", "floor", "apartment",
            "landmark", "postal_code", "notes",
        ]
        # The courier needs the area and the building, not just a street name.
        extra_kwargs = {
            "district": {"required": True, "allow_blank": False},
            "building": {"required": True, "allow_blank": False},
        }

    def validate(self, attrs):
        city = attrs.get("city")
        if city is not None and city.governorate_id != attrs["governorate"].id:
            raise serializers.ValidationError({"city": "This city is not in the selected governorate."})
        return attrs


class GuestCheckoutInputSerializer(serializers.Serializer):
    contact = GuestContactSerializer()
    address = GuestAddressSerializer()
    shipping_method_id = serializers.IntegerField(min_value=1)
    payment_method = serializers.ChoiceField(choices=PaymentMethodSnapshot.choices)
    coupon_code = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    # How the visitor reached the store (apps.orders.attribution cleans it).
    attribution = serializers.DictField(required=False, allow_empty=True)
    # «عرفتنا منين؟» (apps.orders.models.HeardFrom). An unknown answer is dropped, never an error.
    heard_from = LenientTextField()
    # The customer ticked «ابعتولي العروض على واتساب». Never assumed: absent is no.
    whatsapp_offers = serializers.BooleanField(required=False, default=False)
    # COD with a deposit: how the deposit is sent. Blank picks the first
    # configured route; ignored for every other payment method.
    deposit_route = serializers.ChoiceField(choices=["vodafone_cash", "instapay"], required=False, allow_blank=True, default="")

    def build_address(self) -> Address:
        """An unsaved Address: what checkout reads, with nobody to own it."""
        data = self.validated_data
        return Address(
            full_name=data["contact"]["full_name"], phone=data["contact"]["phone"], **data["address"],
        )


class GuestCheckoutSummarySerializer(serializers.Serializer):
    """
    The preview needs less than the order: the governorate prices shipping, and
    the phone — when the guest has typed it — lets the coupon's per-customer
    limit be checked before they press the button rather than after.
    """

    governorate = serializers.PrimaryKeyRelatedField(queryset=Governorate.objects.filter(is_active=True))
    phone = PhoneNumberField(required=False, allow_null=True, default=None)
    shipping_method_id = serializers.IntegerField(min_value=1)
    payment_method = serializers.ChoiceField(choices=PaymentMethodSnapshot.choices)
    coupon_code = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    def build_address(self) -> Address:
        data = self.validated_data
        return Address(governorate=data["governorate"], phone=data.get("phone") or "")


def _amount(money) -> str:
    """Two decimals always, the way the order prints the same figure ("0.00", never "0")."""
    return str(quantize_money(money).amount)


class CheckoutTotalsSerializer(serializers.Serializer):
    subtotal = serializers.SerializerMethodField()
    coupon_discount = serializers.SerializerMethodField()
    promotion_discount = serializers.SerializerMethodField()
    tax_total = serializers.SerializerMethodField()
    shipping_total = serializers.SerializerMethodField()
    cod_fee = serializers.SerializerMethodField()
    grand_total = serializers.SerializerMethodField()
    currency = serializers.SerializerMethodField()
    free_shipping = serializers.BooleanField()
    #: COD with a deposit: transferred now, and collected by the courier. Null otherwise.
    deposit_amount = serializers.SerializerMethodField()
    due_on_delivery = serializers.SerializerMethodField()
    #: The chosen delivery option's free-delivery threshold, and what the cart
    #: `subtotal` (before discounts) still lacks to reach it ("0.00" once
    #: delivery is free). Both null when that option has no threshold.
    free_shipping_threshold = serializers.SerializerMethodField()
    free_shipping_remaining = serializers.SerializerMethodField()

    def get_free_shipping_threshold(self, obj) -> str | None:
        return _amount(obj.free_shipping_threshold) if obj.free_shipping_threshold is not None else None

    def get_free_shipping_remaining(self, obj) -> str | None:
        return _amount(obj.free_shipping_remaining) if obj.free_shipping_remaining is not None else None

    def get_deposit_amount(self, obj) -> str | None:
        return _amount(obj.deposit) if obj.deposit is not None else None

    def get_due_on_delivery(self, obj) -> str | None:
        return _amount(obj.due_on_delivery) if obj.due_on_delivery is not None else None

    def get_subtotal(self, obj):
        return _amount(obj.subtotal)

    def get_coupon_discount(self, obj):
        return _amount(obj.coupon_discount)

    def get_promotion_discount(self, obj):
        return _amount(obj.promotion_discount)

    def get_tax_total(self, obj):
        return _amount(obj.tax_total)

    def get_shipping_total(self, obj):
        return _amount(obj.shipping_total)

    def get_cod_fee(self, obj):
        return _amount(obj.cod_fee)

    def get_grand_total(self, obj):
        return _amount(obj.grand_total)

    def get_currency(self, obj) -> str:
        return str(obj.grand_total.currency)


class CheckoutResultSerializer(serializers.Serializer):
    order = OrderDetailSerializer()
    payment = serializers.DictField()
    # Guest checkouts only: the one key that opens this order again without an
    # account. Shown once; the storefront keeps it for the tracking page.
    access_token = serializers.CharField(required=False)
