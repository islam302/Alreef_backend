"""The server-side GA4 purchase: sent once per order, nothing personal, never in the way of checkout."""

import uuid
from unittest import mock

import pytest
import requests

from apps.analytics import ga4
from apps.orders.models import Order

pytestmark = pytest.mark.django_db

CHECKOUT_URL = "/api/v1/checkout/"


def _place(client, product, address, shipping_setup, *, cookies=None, key=None):
    client.post("/api/v1/cart/items/", {"variant_id": product["variant"].id, "quantity": 2}, format="json")
    if cookies:
        for name, value in cookies.items():
            client.cookies[name] = value
    payload = {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"}
    return client.post(CHECKOUT_URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()))


@pytest.fixture
def ga4_on(settings):
    settings.GA4_MEASUREMENT_ID = "G-TEST123"
    settings.GA4_API_SECRET = "test-secret"


def test_off_without_credentials(authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    with mock.patch.object(ga4.send_purchase_task, "delay") as delay:
        response = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    assert response.status_code == 201
    delay.assert_not_called()


def test_checkout_queues_one_purchase_with_the_visitors_ga_client_id(
    ga4_on, authenticated_client, product_with_variant_and_stock, address, shipping_setup, django_capture_on_commit_callbacks,
):
    key = str(uuid.uuid4())
    with mock.patch.object(ga4.send_purchase_task, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            first = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup,
                           cookies={"_ga": "GA1.1.1234567890.1700000000"}, key=key)
        with django_capture_on_commit_callbacks(execute=True):
            # A retried request (same idempotency key) is the same order: no second purchase.
            again = authenticated_client.post(
                CHECKOUT_URL,
                {"address_id": address.id, "shipping_method_id": shipping_setup["method"].id, "payment_method": "cod"},
                format="json", HTTP_IDEMPOTENCY_KEY=key,
            )
    assert first.status_code == 201
    assert again.json()["data"]["order"]["order_number"] == first.json()["data"]["order"]["order_number"]
    order = Order.objects.get(order_number=first.json()["data"]["order"]["order_number"])
    delay.assert_called_once_with(order.pk, "1234567890.1700000000")


def test_payload_is_the_order_and_nothing_personal(
    ga4_on, authenticated_client, product_with_variant_and_stock, address, shipping_setup,
):
    with mock.patch.object(ga4.send_purchase_task, "delay"):
        response = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])

    payload = ga4.purchase_payload(order, "1.2")
    event = payload["events"][0]
    assert payload["client_id"] == "1.2"
    assert event["name"] == "purchase"
    assert event["params"]["transaction_id"] == order.order_number
    assert event["params"]["currency"] == "EGP"
    assert event["params"]["value"] == float(order.grand_total.amount)
    assert event["params"]["items"][0]["quantity"] == 2
    flat = str(payload)
    for personal in (order.customer_phone, order.customer_name, address.street):
        if personal:
            assert personal not in flat


def test_task_posts_to_the_measurement_protocol(ga4_on, authenticated_client, product_with_variant_and_stock, address, shipping_setup):
    with mock.patch.object(ga4.send_purchase_task, "delay"):
        response = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    order = Order.objects.get(order_number=response.json()["data"]["order"]["order_number"])

    with mock.patch.object(ga4.requests, "post") as post:
        post.return_value.raise_for_status.return_value = None
        assert ga4.send_purchase_task.apply(args=(order.pk, "1.2")).get() == "sent"
    args, kwargs = post.call_args
    assert args[0] == ga4.ENDPOINT
    assert kwargs["params"] == {"measurement_id": "G-TEST123", "api_secret": "test-secret"}


def test_a_ga_outage_never_fails_the_order(
    ga4_on, authenticated_client, product_with_variant_and_stock, address, shipping_setup, django_capture_on_commit_callbacks,
):
    with mock.patch.object(ga4.requests, "post", side_effect=requests.ConnectionError("down")):
        with django_capture_on_commit_callbacks(execute=True):
            response = _place(authenticated_client, product_with_variant_and_stock, address, shipping_setup)
    assert response.status_code == 201


def test_client_id_falls_back_without_a_cookie():
    class Req:
        COOKIES = {"_ga": "not-a-ga-cookie"}

    cid = ga4.client_id_from_request(Req())
    first, _, second = cid.partition(".")
    assert first.isdigit() and second.isdigit()
