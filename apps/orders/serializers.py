from rest_framework import serializers

from apps.orders.models import (
    Order,
    OrderItem,
    OrderStatusHistory,
    ReturnItem,
    ReturnRequest,
)


def item_reviewed(item) -> bool:
    """Whether this purchased line already has a review (prefetch items__review)."""
    return bool(item.review.all())


class OrderItemSerializer(serializers.ModelSerializer):
    # A delivered line with a product and no review yet can be reviewed.
    reviewed = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            "id", "product", "variant", "product_name_snapshot", "variant_name_snapshot", "sku_snapshot",
            "unit_price", "quantity", "discount_amount", "tax_amount", "line_total", "reviewed",
        ]

    def get_reviewed(self, obj) -> bool:
        return item_reviewed(obj)


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderStatusHistory
        fields = ["from_status", "to_status", "note", "created_at"]


class OrderListSerializer(serializers.ModelSerializer):
    item_count = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ["id", "order_number", "status", "grand_total", "currency", "item_count", "created_at"]

    def get_item_count(self, obj) -> int:
        return sum(i.quantity for i in obj.items.all())


def payment_summary(order):
    """
    The order's latest payment as the customer may see it, or None.

    The same published instructions checkout returned — where to send a transfer
    and what to quote — so a customer who closed the confirmation page can still
    pay from their order page. Nothing secret, and never the provider's payload.
    """
    payments = list(order.payments.order_by("-created_at"))
    if not payments:
        return None
    # A COD order with a deposit has two payments. The one the customer still
    # has to act on (the deposit transfer) comes first; once it is in, the
    # cash-on-delivery part is what is left to show.
    payment = next((p for p in payments if p.status == "requires_action"), payments[0])
    if (payment.metadata or {}).get("role") == "deposit" and payment.status != "requires_action":
        payment = next((p for p in payments if p.provider == "cod"), payment)
    deposit = next((p for p in payments if (p.metadata or {}).get("role") == "deposit"), None)
    metadata = payment.metadata or {}
    return {
        "id": payment.id,
        "method": payment.method,
        # Which route settles it: the storefront words a transfer to a Vodafone
        # Cash number differently from one to an InstaPay address.
        "provider": payment.provider,
        "status": payment.status,
        "amount": str(payment.amount.amount),
        "instructions_ar": metadata.get("instructions_ar", ""),
        "pay_to": metadata.get("instapay_address") or metadata.get("wallet_number", ""),
        "pay_to_name": metadata.get("wallet_account_name") or metadata.get("instapay_account_name", ""),
        "pay_link": metadata.get("instapay_link", ""),
        "pay_reference": metadata.get("transfer_reference", order.order_number),
        # How long the order waits for its transfer before it is cancelled.
        "confirm_window_hours": metadata.get("confirm_window_hours"),
        "role": metadata.get("role", ""),
        # The deposit, whichever payment is shown: how much, and whether it is in.
        "deposit": (
            {
                "amount": str(deposit.amount.amount),
                "status": deposit.status,
                "due_on_delivery": (deposit.metadata or {}).get("due_on_delivery", ""),
            }
            if deposit is not None
            else None
        ),
    }


class OrderDetailSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    status_history = OrderStatusHistorySerializer(many=True, read_only=True)
    payment = serializers.SerializerMethodField()

    def get_payment(self, obj):
        return payment_summary(obj)

    class Meta:
        model = Order
        fields = [
            "id", "order_number", "status", "currency", "customer_name", "customer_email", "customer_phone",
            "shipping_address_snapshot", "shipping_method_name", "shipping_method_name_ar", "payment_method",
            "subtotal", "coupon_code", "coupon_discount", "promotion_discount", "loyalty_discount",
            "gift_card_amount_used", "store_credit_amount_used", "tax_total", "shipping_total", "cod_fee",
            "grand_total", "notes", "cancel_reason", "items", "status_history",
            "confirmed_at", "shipped_at", "delivered_at", "cancelled_at", "created_at", "payment",
        ]
        read_only_fields = fields


class GuestOrderLookupSerializer(serializers.Serializer):
    """Either the token checkout returned, or the order number and its phone."""

    token = serializers.CharField(required=False, allow_blank=True, max_length=512, default="")
    order_number = serializers.CharField(required=False, allow_blank=True, max_length=30, default="")
    phone = serializers.CharField(required=False, allow_blank=True, max_length=32, default="")

    def validate(self, attrs):
        if attrs["token"]:
            return attrs
        if attrs["order_number"].strip() and attrs["phone"].strip():
            return attrs
        raise serializers.ValidationError("Send the order number and the phone it was placed with.")


class GuestOrderStatusSerializer(serializers.ModelSerializer):
    """
    What a guest sees when they look their order up.

    Narrower than the account view on purpose. The phone-based lookup is the
    weaker of the two keys, so nothing here should be worth more to a stranger
    than the order number and phone they already hold: no street, building or
    landmark, no email, no staff notes from the status history. Where it is
    going is shown as governorate and city — enough for the customer to know
    it is theirs.
    """

    items = serializers.SerializerMethodField()
    status_history = serializers.SerializerMethodField()
    destination = serializers.SerializerMethodField()
    payment = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "order_number", "status", "currency", "payment_method", "shipping_method_name", "shipping_method_name_ar", "destination",
            "subtotal", "coupon_discount", "promotion_discount", "tax_total", "shipping_total", "cod_fee",
            "grand_total", "items", "status_history", "payment",
            "confirmed_at", "shipped_at", "delivered_at", "cancelled_at", "created_at",
        ]
        read_only_fields = fields

    def get_items(self, obj):
        return [
            {
                "id": item.id,
                "product": item.product_id,
                "reviewed": item_reviewed(item),
                "product_name_snapshot": item.product_name_snapshot,
                "variant_name_snapshot": item.variant_name_snapshot,
                "quantity": item.quantity,
                "unit_price": str(item.unit_price.amount),
                "line_total": str(item.line_total.amount),
            }
            for item in obj.items.all()
        ]

    def get_status_history(self, obj):
        return [{"to_status": h.to_status, "created_at": h.created_at} for h in obj.status_history.all()]

    def get_destination(self, obj):
        snapshot = obj.shipping_address_snapshot or {}
        return {"governorate": snapshot.get("governorate", ""), "city": snapshot.get("city", "")}

    def get_payment(self, obj):
        return payment_summary(obj)


class OrderCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class ReturnItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReturnItem
        fields = ["order_item", "quantity"]


class ReturnRequestSerializer(serializers.ModelSerializer):
    items = ReturnItemSerializer(many=True, read_only=True)

    class Meta:
        model = ReturnRequest
        fields = ["id", "order", "reason", "description", "status", "resolution_note", "items", "created_at"]
        read_only_fields = ["id", "status", "resolution_note", "created_at"]


class ReturnItemInputSerializer(serializers.Serializer):
    """
    One line of a return. Typed, because a bare DictField let "abc", -1 or a
    missing id through to the service, which 500ed on them and accepted 0.
    Whether the quantity fits the order line is checked against the order in
    the service.
    """

    order_item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1)


class ReturnRequestCreateSerializer(serializers.Serializer):
    reason = serializers.CharField()
    description = serializers.CharField(required=False, allow_blank=True, default="")
    items = ReturnItemInputSerializer(many=True, allow_empty=False, help_text='[{"order_item_id": 1, "quantity": 1}]')

    def validate_items(self, items):
        ids = [entry["order_item_id"] for entry in items]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Each order item may appear only once.")
        return items
