"""
/api/v1/admin-api/accounting/…  — staff only.

report/    the period's books (default: this month so far)
expenses/  running costs entered by hand (salaries, ads, rent…)
settings/  what the courier charges per order
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import filters
from rest_framework.permissions import IsAdminUser
from rest_framework.views import APIView

from apps.admin_api.mixins import AuditedMixin, EnvelopeViewSet
from apps.audit.models import AuditAction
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
