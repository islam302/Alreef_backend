"""
/api/v1/admin-api/accounting/…  — staff only.

report/    the period's books (default: this month so far)
expenses/  running costs entered by hand (salaries, ads, rent…)
settings/       what the courier charges per order
supplier-paid/  mark orders paid to the supplier, or undo it
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import filters, serializers
from rest_framework.permissions import IsAdminUser
from rest_framework.views import APIView

from apps.admin_api.mixins import AuditedMixin, EnvelopeViewSet
from apps.audit.models import AuditAction
from apps.audit.services import record
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.response import success_response

from . import services
from .models import AccountingSettings, Expense
from .serializers import AccountingSettingsSerializer, ExpenseSerializer

MAX_DAYS = 400


def _period(request):
    from apps.admin_api.views import _parse_date_range

    date_from, date_to = _parse_date_range(request)
    default_from, default_to = services.default_period()
    date_from, date_to = date_from or default_from, date_to or default_to
    if date_from > date_to:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "date_from must be on or before date_to.")
    if (date_to - date_from).days > MAX_DAYS:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"The period can be at most {MAX_DAYS} days.")
    return date_from, date_to


@extend_schema(tags=["Admin"], responses={200: OpenApiTypes.OBJECT})
class AccountingReportView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        return success_response(services.as_json(services.period_report(*_period(request))))


@extend_schema(tags=["Admin"])
class AccountingSettingsView(AuditedMixin, APIView):
    permission_classes = [IsAdminUser]
    audit_model_name = "AccountingSettings"

    def get(self, request):
        return success_response(AccountingSettingsSerializer(AccountingSettings.load()).data)

    def patch(self, request):
        instance = AccountingSettings.load()
        serializer = AccountingSettingsSerializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        self._audit(AuditAction.UPDATE, instance, {"updated": dict(serializer.data)})
        return success_response(serializer.data, message="Saved.")


@extend_schema(tags=["Admin"])
class AccountingExpenseViewSet(EnvelopeViewSet):
    serializer_class = ExpenseSerializer
    audit_model_name = "Expense"
    filter_backends = [filters.OrderingFilter]
    ordering = ["-date", "-created_at"]

    def get_queryset(self):
        queryset = Expense.objects.all()
        if self.request.query_params.get("date_from") or self.request.query_params.get("date_to"):
            date_from, date_to = _period(self.request)
            queryset = queryset.filter(date__gte=date_from, date__lte=date_to)
        category = self.request.query_params.get("category")
        if category:
            queryset = queryset.filter(category=category)
        return queryset


class SupplierPaidSerializer(serializers.Serializer):
    order_numbers = serializers.ListField(
        child=serializers.CharField(max_length=30), allow_empty=False, max_length=500,
    )
    paid = serializers.BooleanField()


@extend_schema(tags=["Admin"], request=SupplierPaidSerializer, responses={200: OpenApiTypes.OBJECT})
class SupplierPaidView(APIView):
    """POST {order_numbers: [...], paid: true|false} — settle (or reopen) the supplier for these orders."""

    permission_classes = [IsAdminUser]

    def post(self, request):
        serializer = SupplierPaidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        numbers = list(dict.fromkeys(serializer.validated_data["order_numbers"]))
        paid = serializer.validated_data["paid"]
        changed = services.mark_supplier_paid(numbers, paid)
        record(
            actor=request.user, action=AuditAction.UPDATE, model_name="Order", object_id="",
            changes={"supplier_paid": paid, "orders": numbers, "changed": changed}, request=request,
        )
        return success_response({"changed": changed}, message="Saved.")


class CourierCollectedSerializer(serializers.Serializer):
    order_numbers = serializers.ListField(
        child=serializers.CharField(max_length=30), allow_empty=False, max_length=500,
    )
    collected = serializers.BooleanField()


@extend_schema(tags=["Admin"], responses={200: OpenApiTypes.OBJECT})
class CourierDuesView(APIView):
    """GET — every order of any date the courier has not settled yet, with what it holds for each."""

    permission_classes = [IsAdminUser]

    def get(self, request):
        return success_response(services.as_json(services.courier_dues()))


@extend_schema(tags=["Admin"], request=CourierCollectedSerializer, responses={200: OpenApiTypes.OBJECT})
class CourierCollectedView(APIView):
    """POST {order_numbers: [...], collected: true|false} — the courier's money for these orders arrived (or not)."""

    permission_classes = [IsAdminUser]

    def post(self, request):
        serializer = CourierCollectedSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        numbers = list(dict.fromkeys(serializer.validated_data["order_numbers"]))
        collected = serializer.validated_data["collected"]
        changed = services.mark_courier_collected(numbers, collected)
        record(
            actor=request.user, action=AuditAction.UPDATE, model_name="Order", object_id="",
            changes={"courier_collected": collected, "orders": numbers, "changed": changed}, request=request,
        )
        return success_response({"changed": changed}, message="Saved.")
