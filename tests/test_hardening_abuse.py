"""
Fixes from the BugHunter review: what a stranger could make the shop do
without an account — flood one inbox, lock a customer out of their order,
or open a subscription that skips checkout's totals.
"""

import pytest
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def test_password_reset_emails_one_inbox_at_most_once_per_window(user, monkeypatch):
    sent = []
    monkeypatch.setattr("apps.users.views.send_email_task.delay", lambda **kw: sent.append(kw))
    for _ in range(5):
        response = APIClient().post("/api/v1/auth/password-reset/", {"email": user.email}, format="json")
        assert response.status_code == 200  # same answer every time
    assert len(sent) == 1


def test_register_sends_one_email_and_welcome_waits_for_verification(monkeypatch):
    sent = []
    monkeypatch.setattr("apps.users.views.send_email_task.delay", lambda **kw: sent.append(kw["template_name"]))
    response = APIClient().post(
        "/api/v1/auth/register/",
        {"email": "new@example.com", "password": "Str0ng-Pass-2026!", "password_confirm": "Str0ng-Pass-2026!",
         "first_name": "N", "last_name": "C"},
        format="json",
    )
    assert response.status_code == 201, response.content
    assert sent == ["verify_email"]


def test_a_stranger_guessing_phones_does_not_lock_the_customer_out():
    from apps.orders import guest

    for _ in range(guest.LOOKUP_FAILURES_ALLOWED):
        guest.order_for_number_and_phone("ORD-1", "+201000000009", client="203.0.113.9")
    with pytest.raises(guest.LookupLocked):
        guest.order_for_number_and_phone("ORD-1", "+201000000009", client="203.0.113.9")
    # The real customer, from their own connection, is still answered.
    guest.order_for_number_and_phone("ORD-1", "+201000000001", client="198.51.100.7")


def test_many_clients_together_still_hit_the_order_wide_lock():
    from apps.orders import guest

    for i in range(guest.LOOKUP_FAILURES_ALLOWED_ALL_CLIENTS):
        guest.order_for_number_and_phone("ORD-2", "+201000000009", client=f"10.0.{i // 250}.{i % 250}")
    with pytest.raises(guest.LookupLocked):
        guest.order_for_number_and_phone("ORD-2", "+201000000001", client="198.51.100.7")


@override_settings(SUBSCRIPTIONS_ENABLED=False)
def test_subscriptions_are_off_unless_enabled(authenticated_client):
    response = authenticated_client.post("/api/v1/subscriptions/create/", {}, format="json")
    assert response.status_code == 404

    from apps.subscriptions.tasks import process_due_subscriptions_task

    assert process_due_subscriptions_task() == 0
