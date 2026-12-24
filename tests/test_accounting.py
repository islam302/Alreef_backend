"""The books: per-order profit, the period report, expenses and the courier rate."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.accounting import services
from apps.accounting.models import AccountingSettings, Expense
from apps.orders.models import Order, OrderStatus
from apps.orders.services import transition_status

pytestmark = pytest.mark.django_db

REPORT = "/api/v1/admin-api/accounting/report/"
EXPENSES = "/api/v1/admin-api/accounting/expenses/"
SETTINGS = "/api/v1/admin-api/accounting/settings/"


def _place(client, variant, address, shipping_setup, quantity=1):
    client.post("/api/v1/cart/items/", {"variant_id": variant.id, "quantity": quantity}, format="json")
    response = client.post(
        "/api/v1/checkout/",
        {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert response.status_code == 201, response.content
    return Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])


@pytest.fixture
def costed_variant(product_with_variant_and_stock):
    variant = product_with_variant_and_stock["variant"]
    variant.cost_price = Decimal("100.00")
    variant.save()
    return variant


def test_checkout_snapshots_supplier_and_courier_cost(authenticated_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup, quantity=2)
    assert order.shipping_cost == Decimal("85.00")
    assert order.items.get().unit_cost == Decimal("100.00")

    # Changing the price later does not rewrite what this order cost.
    costed_variant.cost_price = Decimal("999.00")
    costed_variant.save()
    figures = services.order_figures(Order.objects.get(pk=order.pk))
    assert figures["product_cost"] == Decimal("200.00")
    assert figures["shipping_cost"] == Decimal("85.00")
    assert figures["profit"] == order.grand_total.amount - Decimal("285.00")
    assert figures["stage"] == "in_progress"


def test_the_courier_rate_is_a_setting(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    assert staff_client.get(SETTINGS).json()["data"]["shipping_cost_per_order"] == "85.00"
    assert staff_client.patch(SETTINGS, {"shipping_cost_per_order": "90"}, format="json").status_code == 200
    assert AccountingSettings.load().shipping_cost_per_order == Decimal("90.00")
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    assert order.shipping_cost == Decimal("90.00")
    assert staff_client.patch(SETTINGS, {"shipping_cost_per_order": "-1"}, format="json").status_code == 400


def test_missing_cost_is_reported_not_hidden(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    order = _place(authenticated_client, product_with_variant_and_stock["variant"], address, shipping_setup)
    figures = services.order_figures(order)
    assert figures["product_cost"] == Decimal("0.00")
    assert figures["missing_costs"] == ["عسل السدر · 500g"]


def test_stages(authenticated_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    for status in (OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        order = transition_status(order, status)
    delivered = services.order_figures(order)
    assert delivered["stage"] == "delivered" and delivered["revenue"] == order.grand_total.amount

    # Came back after shipping: no sale, goods back, courier paid its return fee.
    order.status = OrderStatus.RETURNED
    returned = services.order_figures(order)
    assert returned == {**returned, "stage": "returned", "revenue": Decimal("0.00"), "product_cost": Decimal("0.00"),
                        "shipping_cost": Decimal("40.00"), "profit": Decimal("-40.00")}

    order.status = OrderStatus.CANCELLED
    assert services.order_figures(order)["profit"] == Decimal("0.00")


def test_period_report(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    first = _deliver(_place(authenticated_client, costed_variant, address, shipping_setup))
    second = _place(authenticated_client, costed_variant, address, shipping_setup)  # still on its way
    cancelled = _place(authenticated_client, costed_variant, address, shipping_setup)
    transition_status(cancelled, OrderStatus.CANCELLED)

    today = timezone.localdate()
    Expense.objects.create(date=today, category="salaries", amount=Decimal("3000"))
    Expense.objects.create(date=today, category="ads", amount=Decimal("500"))
    Expense.objects.create(date=today - dt.timedelta(days=400), category="rent", amount=Decimal("9999"))

    data = staff_client.get(REPORT, {"date_from": today.isoformat(), "date_to": today.isoformat()}).json()["data"]
    revenue = first.grand_total.amount + second.grand_total.amount
    assert data["orders"] == 2
    assert Decimal(data["revenue"]) == revenue
    # The supplier is owed for delivered orders only.
    assert Decimal(data["owed_supplier"]) == Decimal("100.00")
    assert Decimal(data["owed_courier"]) == Decimal("170.00")
    assert Decimal(data["gross_profit"]) == revenue - Decimal("370.00")
    assert Decimal(data["expenses"]["total"]) == Decimal("3500.00")
    assert Decimal(data["expenses"]["by_category"]["salaries"]) == Decimal("3000.00")
    assert Decimal(data["net_profit"]) == revenue - Decimal("370.00") - Decimal("3500.00")
    assert data["stages"]["in_progress"]["orders"] == 1 and data["stages"]["delivered"]["orders"] == 1
    assert {row["order_number"] for row in data["rows"]} == {first.order_number, second.order_number}


def test_report_defaults_to_this_month_and_rejects_bad_ranges(staff_client):
    data = staff_client.get(REPORT).json()["data"]
    today = timezone.localdate()
    assert data["date_from"] == today.replace(day=1).isoformat() and data["date_to"] == today.isoformat()
    assert staff_client.get(REPORT, {"date_from": "2026-05-02", "date_to": "2026-05-01"}).status_code == 400
    assert staff_client.get(REPORT, {"date_from": "2020-01-01", "date_to": "2026-01-01"}).status_code == 400
    assert staff_client.get(REPORT, {"date_from": "nope"}).status_code == 400


def test_expenses_crud(staff_client):
    created = staff_client.post(EXPENSES, {"date": "2026-12-01", "category": "salaries", "amount": "4500", "note": "مرتب ديسمبر"}, format="json")
    assert created.status_code == 201
    expense_id = created.json()["data"]["id"]
    assert created.json()["data"]["category_label"] == "رواتب"
    assert staff_client.patch(f"{EXPENSES}{expense_id}/", {"amount": "5000"}, format="json").status_code == 200
    assert Expense.objects.get(pk=expense_id).amount == Decimal("5000.00")
    assert staff_client.post(EXPENSES, {"date": "2026-12-01", "category": "salaries", "amount": "0"}, format="json").status_code == 400
    assert staff_client.post(EXPENSES, {"date": "2026-12-01", "category": "bribes", "amount": "10"}, format="json").status_code == 400
    assert staff_client.delete(f"{EXPENSES}{expense_id}/").status_code == 200
    assert not Expense.objects.exists()


def test_order_detail_carries_its_books(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    data = staff_client.get(f"/api/v1/admin-api/orders/{order.order_number}/").json()["data"]
    assert data["accounting"]["product_cost"] == "100.00"
    assert data["accounting"]["shipping_cost"] == "85.00"


@pytest.mark.parametrize("url", [REPORT, EXPENSES, SETTINGS])
def test_customers_cannot_see_the_books(authenticated_client, api_client, url):
    assert authenticated_client.get(url).status_code in (401, 403)
    assert api_client.get(url).status_code in (401, 403)


SUPPLIER_PAID = "/api/v1/admin-api/accounting/supplier-paid/"


def test_supplier_payment_is_tracked_per_order(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    first = _deliver(_place(authenticated_client, costed_variant, address, shipping_setup))
    second = _deliver(_place(authenticated_client, costed_variant, address, shipping_setup))
    _place(authenticated_client, costed_variant, address, shipping_setup)  # on its way: not owed yet
    today = timezone.localdate().isoformat()

    data = staff_client.get(REPORT, {"date_from": today, "date_to": today}).json()["data"]
    assert data["supplier_total"] == "200.00" and data["supplier_paid"] == "0.00" and data["owed_supplier"] == "200.00"

    response = staff_client.post(SUPPLIER_PAID, {"order_numbers": [first.order_number], "paid": True}, format="json")
    assert response.status_code == 200 and response.json()["data"]["changed"] == 1
    first.refresh_from_db()
    assert first.supplier_paid_at is not None

    data = staff_client.get(REPORT, {"date_from": today, "date_to": today}).json()["data"]
    assert data["supplier_paid"] == "100.00" and data["owed_supplier"] == "100.00"
    rows = {r["order_number"]: r for r in data["rows"]}
    assert rows[first.order_number]["supplier_paid"] is True and rows[second.order_number]["supplier_paid"] is False

    # Marking again changes nothing and keeps the first date.
    paid_at = first.supplier_paid_at
    again = staff_client.post(SUPPLIER_PAID, {"order_numbers": [first.order_number], "paid": True}, format="json")
    assert again.json()["data"]["changed"] == 0
    first.refresh_from_db()
    assert first.supplier_paid_at == paid_at

    # Undo.
    staff_client.post(SUPPLIER_PAID, {"order_numbers": [first.order_number], "paid": False}, format="json")
    first.refresh_from_db()
    assert first.supplier_paid_at is None


def test_cancelled_orders_cannot_be_marked_paid(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    transition_status(order, OrderStatus.CANCELLED)
    response = staff_client.post(SUPPLIER_PAID, {"order_numbers": [order.order_number], "paid": True}, format="json")
    assert response.json()["data"]["changed"] == 0
    assert staff_client.post(SUPPLIER_PAID, {"order_numbers": [], "paid": True}, format="json").status_code == 400
    assert staff_client.post(SUPPLIER_PAID, {"order_numbers": ["x"]}, format="json").status_code == 400


COURIER_DUES = "/api/v1/admin-api/accounting/courier-dues/"
COURIER_COLLECTED = "/api/v1/admin-api/accounting/courier-collected/"


def _deliver(order):
    for status in (OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        order = transition_status(order, status)
    return order


def test_courier_holds_the_cash_until_marked_collected(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    delivered = _deliver(_place(authenticated_client, costed_variant, address, shipping_setup))
    on_the_way = _place(authenticated_client, costed_variant, address, shipping_setup)
    today = timezone.localdate().isoformat()
    cash = delivered.grand_total.amount
    net = cash - Decimal("85.00")

    data = staff_client.get(REPORT, {"date_from": today, "date_to": today}).json()["data"]
    # Delivered is not collected: the courier still holds the money.
    assert data["courier_settled"] == "0.00" and data["courier_due"] == str(net)
    rows = {r["order_number"]: r for r in data["rows"]}
    assert rows[delivered.order_number]["courier_settled"] is False
    assert rows[delivered.order_number]["courier_cash"] == str(cash)
    assert rows[on_the_way.order_number]["courier_collectible"] is False

    dues = staff_client.get(COURIER_DUES).json()["data"]
    assert [r["order_number"] for r in dues["rows"]] == [delivered.order_number]  # on the way: nothing to collect yet
    assert dues["total"] == str(net) and dues["cash"] == str(cash)

    # Mark it collected (an order still on the way is ignored).
    response = staff_client.post(COURIER_COLLECTED, {"order_numbers": [delivered.order_number, on_the_way.order_number], "collected": True}, format="json")
    assert response.json()["data"]["changed"] == 1
    assert staff_client.get(COURIER_DUES).json()["data"]["rows"] == []
    data = staff_client.get(REPORT, {"date_from": today, "date_to": today}).json()["data"]
    assert data["courier_settled"] == "85.00" and data["courier_due"] == "0.00"
    assert {r["order_number"]: r for r in data["rows"]}[delivered.order_number]["supplier_paid"] is False
    detail = staff_client.get(f"/api/v1/admin-api/orders/{delivered.order_number}/").json()["data"]["accounting"]
    assert detail["courier_settled"] is True and detail["courier_collected_at"]

    # And undo.
    staff_client.post(COURIER_COLLECTED, {"order_numbers": [delivered.order_number], "collected": False}, format="json")
    assert len(staff_client.get(COURIER_DUES).json()["data"]["rows"]) == 1


def test_deposit_is_not_the_couriers_to_collect(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    from apps.payments.models import Payment

    order = _deliver(_place(authenticated_client, costed_variant, address, shipping_setup))
    payment = Payment.objects.filter(order=order).first()
    Payment.objects.create(
        order=order, provider=payment.provider, method="mobile_wallet", amount=Decimal("100.00"),
        status="captured", metadata={"role": "deposit"},
    )
    row = staff_client.get(COURIER_DUES).json()["data"]["rows"][0]
    assert row["courier_cash"] == str(order.grand_total.amount - Decimal("100.00"))


def test_a_returned_shipped_order_means_we_owe_the_courier_its_fee(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.RETURNED, shipped_at=timezone.now())
    row = staff_client.get(COURIER_DUES).json()["data"]["rows"][0]
    assert row["courier_cash"] == "0.00" and row["courier_net"] == "-40.00"


def test_the_return_fee_is_a_setting(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    assert staff_client.get(SETTINGS).json()["data"]["return_cost_per_order"] == "40.00"
    assert staff_client.patch(SETTINGS, {"return_cost_per_order": "50"}, format="json").status_code == 200
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.RETURNED, shipped_at=timezone.now())
    order.refresh_from_db()
    assert services.order_figures(order)["shipping_cost"] == Decimal("50.00")
    assert staff_client.patch(SETTINGS, {"return_cost_per_order": "-1"}, format="json").status_code == 400


def test_the_couriers_own_return_cost_wins(authenticated_client, staff_client, costed_variant, address, shipping_setup):
    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.RETURNED, shipped_at=timezone.now(), return_cost=Decimal("83.00"))
    order.refresh_from_db()
    assert services.order_figures(order)["shipping_cost"] == Decimal("83.00")


def test_a_returned_order_keeps_its_deposit_less_the_return_fee(authenticated_client, costed_variant, address, shipping_setup):
    from apps.payments.models import Payment

    order = _place(authenticated_client, costed_variant, address, shipping_setup)
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.RETURNED, shipped_at=timezone.now(), return_cost=Decimal("50.00"))
    payment = Payment.objects.filter(order=order).first()
    Payment.objects.create(
        order=order, provider=payment.provider, method="mobile_wallet", amount=Decimal("100.00"),
        status="captured", metadata={"role": "deposit"},
    )
    order.refresh_from_db()
    figures = services.order_figures(order)
    assert figures["revenue"] == Decimal("100.00")
    assert figures["product_cost"] == Decimal("0.00")
    assert figures["profit"] == Decimal("50.00")


def test_courier_endpoints_are_staff_only(api_client, authenticated_client):
    for client in (api_client, authenticated_client):
        assert client.get(COURIER_DUES).status_code in (401, 403)
        assert client.post(COURIER_COLLECTED, {"order_numbers": ["x"], "collected": True}, format="json").status_code in (401, 403)


def test_customers_cannot_mark_supplier_paid(authenticated_client):
    assert authenticated_client.post(SUPPLIER_PAID, {"order_numbers": ["x"], "paid": True}, format="json").status_code in (401, 403)
