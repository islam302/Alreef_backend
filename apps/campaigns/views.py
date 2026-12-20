"""Staff endpoints for WhatsApp campaigns (mounted under /api/v1/admin-api/whatsapp/)."""

from django.db.models import Q
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAdminUser
from rest_framework.views import APIView

from apps.admin_api.mixins import AuditedMixin
from apps.audit.models import AuditAction
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.response import success_response

from . import meta, services
from .models import Campaign, CampaignStatus, WhatsAppContact, WhatsAppTemplate
from .serializers import (
    CampaignRecipientSerializer,
    CampaignSerializer,
    ConsentSerializer,
    NewContactSerializer,
    NewTemplateSerializer,
    WhatsAppContactSerializer,
    WhatsAppTemplateSerializer,
)


class WhatsAppStatusView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        return success_response({
            "configured": meta.is_configured(),
            "missing": meta.missing_settings(),
            "audience": services.audience_counts(),
        })


class WhatsAppContactViewSet(AuditedMixin, viewsets.GenericViewSet):
    permission_classes = [IsAdminUser]
    serializer_class = WhatsAppContactSerializer
    audit_model_name = "WhatsAppContact"
    queryset = WhatsAppContact.objects.all()

    def list(self, request):
        known = services.sync_contacts()
        rows = WhatsAppContact.objects.all()
        show = request.query_params.get("show")
        if show == "opted_in":
            rows = rows.filter(opted_in=True, opted_out_at__isnull=True)
        elif show == "not_asked":
            rows = rows.filter(opted_in=False, opted_out_at__isnull=True)
        elif show == "opted_out":
            rows = rows.filter(opted_out_at__isnull=False)
        elif show == "no_orders":
            # Signed up but never ordered: no order on the account, none on
            # its number. Who to nudge towards a first order.
            rows = rows.filter(phone__in=services.accounts_without_orders(known), opted_out_at__isnull=True)
        search = (request.query_params.get("search") or "").strip()
        if search:
            digits = "".join(ch for ch in search if ch.isdigit()).lstrip("0")
            query = Q(name__icontains=search)
            if digits:
                query |= Q(phone__contains=digits)
            rows = rows.filter(query)
        data = WhatsAppContactSerializer(rows[:1000], many=True, context={"known": known}).data
        return success_response(data)

    def create(self, request):
        """A number the shop got some other way (the branch, a call), with the customer's OK."""
        body = NewContactSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        contact = services.record_consent(
            phone=body.validated_data["phone"], name=body.validated_data.get("name", ""),
            note=body.validated_data["note"],
        )
        if contact is None:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "الرقم ده مش رقم موبايل ينفع عليه واتساب.")
        self._audit(AuditAction.CREATE, contact, {"consent": "staff", "note": contact.note})
        return success_response(WhatsAppContactSerializer(contact).data, status=201)

    @action(detail=True, methods=["post"])
    def consent(self, request, pk=None):
        contact = self.get_object()
        body = ConsentSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        contact = services.record_consent(phone=contact.phone, note=body.validated_data["note"])
        self._audit(AuditAction.UPDATE, contact, {"consent": "staff", "note": contact.note})
        return success_response(WhatsAppContactSerializer(contact).data)

    @action(detail=True, methods=["post"], url_path="opt-out")
    def opt_out(self, request, pk=None):
        contact = services.record_opt_out(self.get_object(), note=str(request.data.get("note") or "")[:255])
        self._audit(AuditAction.UPDATE, contact, {"opted_out": True})
        return success_response(WhatsAppContactSerializer(contact).data)


class WhatsAppTemplateViewSet(AuditedMixin, viewsets.GenericViewSet):
    permission_classes = [IsAdminUser]
    serializer_class = WhatsAppTemplateSerializer
    audit_model_name = "WhatsAppTemplate"
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    queryset = WhatsAppTemplate.objects.all()

    def list(self, request):
        return success_response(WhatsAppTemplateSerializer(WhatsAppTemplate.objects.all(), many=True).data)

    def create(self, request):
        body = NewTemplateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        template = services.create_template(
            name=data["name"], language=data["language"], body=data["body"],
            footer=data.get("footer", ""), image=data.get("image"),
        )
        self._audit(AuditAction.CREATE, template, {"name": template.name})
        return success_response(WhatsAppTemplateSerializer(template).data, status=201)

    @action(detail=False, methods=["post"])
    def sync(self, request):
        count = services.sync_templates()
        return success_response({"synced": count, "templates": WhatsAppTemplateSerializer(WhatsAppTemplate.objects.all(), many=True).data})


class CampaignViewSet(AuditedMixin, viewsets.ModelViewSet):
    permission_classes = [IsAdminUser]
    serializer_class = CampaignSerializer
    audit_model_name = "Campaign"
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    queryset = Campaign.objects.select_related("template")
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete"]

    def list(self, request, *args, **kwargs):
        return success_response(CampaignSerializer(self.get_queryset()[:200], many=True, context={"request": request}).data)

    def retrieve(self, request, *args, **kwargs):
        campaign = self.get_object()
        data = CampaignSerializer(campaign, context={"request": request}).data
        data["recipients"] = CampaignRecipientSerializer(campaign.recipients.all()[:2000], many=True).data
        return success_response(data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        campaign = serializer.save(created_by=request.user)
        self._audit(AuditAction.CREATE, campaign, {"title": campaign.title})
        return success_response(self.get_serializer(campaign).data, status=201)

    def partial_update(self, request, *args, **kwargs):
        campaign = self.get_object()
        serializer = self.get_serializer(campaign, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        campaign = serializer.save()
        self._audit(AuditAction.UPDATE, campaign, {"updated": list(serializer.validated_data)})
        return success_response(self.get_serializer(campaign).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        campaign = self.get_object()
        if campaign.status != CampaignStatus.DRAFT:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "الحملة اتبعتت، مينفعش تتمسح.")
        self._audit(AuditAction.DELETE, campaign, {"title": campaign.title})
        campaign.delete()
        return success_response(None)

    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        campaign = services.start_campaign(self.get_object())
        self._audit(AuditAction.UPDATE, campaign, {"sent": True, "audience": campaign.audience})
        return success_response(CampaignSerializer(campaign, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        campaign = services.cancel_campaign(self.get_object())
        self._audit(AuditAction.UPDATE, campaign, {"cancelled": True})
        return success_response(CampaignSerializer(campaign, context={"request": request}).data)
