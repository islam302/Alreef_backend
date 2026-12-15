import json

from rest_framework import serializers

from .models import Campaign, CampaignAudience, CampaignRecipient, CampaignStatus, WhatsAppContact, WhatsAppTemplate
from .services import campaign_counts, preview_text


class WhatsAppContactSerializer(serializers.ModelSerializer):
    sources = serializers.SerializerMethodField()
    orders = serializers.SerializerMethodField()

    class Meta:
        model = WhatsAppContact
        fields = [
            "id", "phone", "name", "opted_in", "opted_in_at", "opted_in_source", "opted_out_at", "note",
            "sources", "orders", "created_at",
        ]

    def _known(self, obj):
        return (self.context.get("known") or {}).get(obj.phone) or {}

    def get_sources(self, obj):
        return sorted(self._known(obj).get("sources") or [])

    def get_orders(self, obj):
        return self._known(obj).get("orders", 0)


class ConsentSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=255, help_text="How the customer agreed, e.g. «وافق في الشات».")


class NewContactSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=32)
    name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    note = serializers.CharField(max_length=255)


class WhatsAppTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = WhatsAppTemplate
        fields = [
            "id", "name", "language", "category", "status", "header_format", "body_text", "footer_text",
            "body_variables", "rejected_reason", "synced_at",
        ]


class NewTemplateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=512)
    language = serializers.CharField(max_length=16, default="ar")
    body = serializers.CharField(max_length=1024)
    footer = serializers.CharField(max_length=60, required=False, allow_blank=True)
    image = serializers.ImageField(required=False)


class CampaignRecipientSerializer(serializers.ModelSerializer):
    class Meta:
        model = CampaignRecipient
        fields = ["id", "phone", "name", "status", "attempts", "error", "sent_at"]


class CampaignSerializer(serializers.ModelSerializer):
    template_name = serializers.CharField(source="template.name", read_only=True)
    preview = serializers.SerializerMethodField()
    counts = serializers.SerializerMethodField()
    body_params = serializers.JSONField(required=False)

    class Meta:
        model = Campaign
        fields = [
            "id", "title", "template", "template_name", "image", "body_params", "audience", "status",
            "preview", "counts", "started_at", "finished_at", "created_at",
        ]
        read_only_fields = ["status", "started_at", "finished_at", "created_at"]

    def get_preview(self, obj):
        return preview_text(obj.template, obj.body_params)

    def get_counts(self, obj):
        return campaign_counts(obj)

    def validate_body_params(self, value):
        # Multipart sends it as a JSON string.
        if isinstance(value, str):
            try:
                value = json.loads(value or "[]")
            except ValueError as exc:
                raise serializers.ValidationError("قيم الفراغات مش مفهومة.") from exc
        if not isinstance(value, list) or len(value) > 10:
            raise serializers.ValidationError("قيم الفراغات لازم تكون قايمة.")
        return [" ".join(str(v).split())[:200] for v in value]

    def validate_audience(self, value):
        if value not in CampaignAudience.values:
            raise serializers.ValidationError("جمهور مش معروف.")
        return value

    def validate(self, attrs):
        if self.instance is not None and self.instance.status != CampaignStatus.DRAFT:
            raise serializers.ValidationError("الحملة اتبعتت، مينفعش تتعدّل.")
        return attrs
