from rest_framework import serializers

from .models import AccountingSettings, Expense


class ExpenseSerializer(serializers.ModelSerializer):
    category_label = serializers.CharField(source="get_category_display", read_only=True)

    class Meta:
        model = Expense
        fields = ["id", "date", "category", "category_label", "amount", "note", "created_at"]
        read_only_fields = ["id", "category_label", "created_at"]


class AccountingSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountingSettings
        fields = ["shipping_cost_per_order", "return_cost_per_order", "weight_free_kg", "weight_extra_kg_cost"]
