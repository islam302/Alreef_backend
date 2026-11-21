"""
The storefront's chat assistant, answered by the Zaychain RAG API.

The browser never sees the API key: it posts to /api/v1/chat/, and this module
forwards the question with `Authorization: ApiKey <key>`. Only the answer
comes back — the provider's reply also carries token counts, cost and the
account's points balance, none of which a shopper should be able to read.
"""

import logging

import requests
from django.conf import settings
from django.core.cache import cache

from apps.core.error_codes import ApplicationError, ErrorCodes

logger = logging.getLogger(__name__)


def _count(key, timeout):
    if cache.add(key, 1, timeout=timeout):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        cache.add(key, 1, timeout=timeout)
        return 1


def _spend_budget(client: str) -> None:
    """Daily caps: per visitor, and for the whole shop (apps settings CHATBOT_*)."""
    import hashlib

    from django.utils import timezone

    day = timezone.localdate().isoformat()
    who = hashlib.sha256((client or "-").encode()).hexdigest()[:24]
    if _count(f"chat:day:{day}:client:{who}", 86400) > settings.CHATBOT_DAILY_PER_CLIENT:
        raise ApplicationError(ErrorCodes.THROTTLED, "You have reached today's limit for the assistant. Contact us on WhatsApp.")
    if _count(f"chat:day:{day}:total", 86400) > settings.CHATBOT_DAILY_TOTAL:
        logger.warning("Chat assistant daily budget reached")
        raise _unavailable()


def ask(question, history, client: str = ""):
    """Forward one question with its recent history → the assistant's answer."""
    from apps.content.models import SiteSettings

    if not settings.CHATBOT_API_KEY or not SiteSettings.load().chatbot_enabled:
        raise ApplicationError(ErrorCodes.CHAT_DISABLED, "The chat assistant is not enabled.")

    _spend_budget(client)

    # At most CHATBOT_MAX_IN_FLIGHT questions waiting on the provider at once,
    # so a slow upstream cannot hold every API worker.
    in_flight = _count("chat:in-flight", settings.CHATBOT_TIMEOUT_SECONDS + 10)
    try:
        if in_flight > settings.CHATBOT_MAX_IN_FLIGHT:
            raise _unavailable()
        return _forward(question, history)
    finally:
        try:
            cache.decr("chat:in-flight")
        except ValueError:
            pass


def _forward(question, history):
    try:
        response = requests.post(
            settings.CHATBOT_API_URL,
            json={"question": question, "history": history},
            headers={"Authorization": f"ApiKey {settings.CHATBOT_API_KEY}", "Accept": "application/json"},
            timeout=settings.CHATBOT_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.warning("Chat assistant unreachable: %s", exc.__class__.__name__)
        raise _unavailable() from exc

    if response.status_code != 200:
        # Logged without the body: an upstream error page may echo the request.
        logger.warning("Chat assistant answered HTTP %s", response.status_code)
        raise _unavailable()

    try:
        answer = response.json().get("answer")
    except (ValueError, AttributeError):
        answer = None
    if not isinstance(answer, str) or not answer.strip():
        logger.warning("Chat assistant reply had no answer")
        raise _unavailable()
    return answer.strip()


def _unavailable():
    return ApplicationError(ErrorCodes.CHAT_UNAVAILABLE, "The chat assistant is not available right now. Try again.")
