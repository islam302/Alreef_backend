"""
The Graph API calls campaigns need, beyond the order-update sends in
apps.notifications.providers.meta_cloud:

- the shop's message templates: list them, and submit a new one for review
  (a picture header needs the image uploaded through the Resumable Upload API
  first, which answers with the "handle" Meta reviews it by);
- a marketing send: a template with a picture header and its body filled in.

Credentials come from the environment only (WHATSAPP_ACCESS_TOKEN,
WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_BUSINESS_ACCOUNT_ID, WHATSAPP_APP_ID).
Nothing here logs or returns the token.
"""

import logging
import re

import requests
from django.conf import settings

from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.notifications.providers.meta_cloud import RETRYABLE_ERROR_CODES, clean_param

logger = logging.getLogger(__name__)

GRAPH = "https://graph.facebook.com/{version}"

# Meta wants lowercase letters, digits and underscores, up to 512.
TEMPLATE_NAME = re.compile(r"^[a-z0-9_]{1,512}$")
VARIABLE = re.compile(r"\{\{\s*(\d+)\s*\}\}")


def is_configured() -> bool:
    return bool(settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID and settings.WHATSAPP_BUSINESS_ACCOUNT_ID)


def missing_settings() -> list[str]:
    wanted = {
        "WHATSAPP_ACCESS_TOKEN": settings.WHATSAPP_ACCESS_TOKEN,
        "WHATSAPP_PHONE_NUMBER_ID": settings.WHATSAPP_PHONE_NUMBER_ID,
        "WHATSAPP_BUSINESS_ACCOUNT_ID": settings.WHATSAPP_BUSINESS_ACCOUNT_ID,
        "WHATSAPP_APP_ID": settings.WHATSAPP_APP_ID,
    }
    return [name for name, value in wanted.items() if not value]


def _base() -> str:
    return GRAPH.format(version=settings.WHATSAPP_GRAPH_API_VERSION)


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}


def _require():
    if not is_configured():
        raise ApplicationError(
            ErrorCodes.VALIDATION_ERROR,
            "واتساب الرسمي لسه مش متوصّل. محتاجين بيانات حساب Meta على السيرفر: " + "، ".join(missing_settings()),
        )


def _error_text(response) -> str:
    try:
        error = (response.json() or {}).get("error") or {}
    except ValueError:
        error = {}
    detail = (error.get("error_data") or {}).get("details") if isinstance(error.get("error_data"), dict) else ""
    user_msg = error.get("error_user_msg") or ""
    text = user_msg or error.get("message") or f"HTTP {response.status_code}"
    return f"{text} ({detail})" if detail and detail not in text else text


def count_variables(text: str) -> int:
    numbers = {int(n) for n in VARIABLE.findall(text or "")}
    return max(numbers) if numbers else 0


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
def list_templates() -> list[dict]:
    """Every template of the business account, flattened to what the dashboard shows."""
    _require()
    url = f"{_base()}/{settings.WHATSAPP_BUSINESS_ACCOUNT_ID}/message_templates"
    params = {"fields": "id,name,language,status,category,components,rejected_reason", "limit": 100}
    out = []
    for _ in range(20):  # 2000 templates is far more than a shop has
        response = requests.get(url, params=params, headers=_headers(), timeout=settings.WHATSAPP_TIMEOUT_SECONDS)
        if response.status_code != 200:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"Meta رفضت طلب القوالب: {_error_text(response)}")
        data = response.json() or {}
        for row in data.get("data") or []:
            out.append(_flatten(row))
        after = ((data.get("paging") or {}).get("cursors") or {}).get("after")
        if not after or not (data.get("paging") or {}).get("next"):
            break
        params["after"] = after
    return out


def _flatten(row: dict) -> dict:
    header_format = body = footer = ""
    for component in row.get("components") or []:
        kind = (component.get("type") or "").upper()
        if kind == "HEADER":
            header_format = (component.get("format") or "").upper()
        elif kind == "BODY":
            body = component.get("text") or ""
        elif kind == "FOOTER":
            footer = component.get("text") or ""
    return {
        "meta_id": str(row.get("id") or ""),
        "name": row.get("name") or "",
        "language": row.get("language") or "",
        "status": (row.get("status") or "").upper(),
        "category": (row.get("category") or "").upper(),
        "header_format": header_format,
        "body_text": body,
        "footer_text": footer[:60],
        "body_variables": count_variables(body),
        "rejected_reason": str(row.get("rejected_reason") or "")[:255],
    }


def upload_header_image(data: bytes, content_type: str) -> str:
    """Resumable Upload API: returns the handle a template's picture header is reviewed by."""
    _require()
    if not settings.WHATSAPP_APP_ID:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "محتاجين WHATSAPP_APP_ID على السيرفر عشان نرفع صورة القالب.")
    start = requests.post(
        f"{_base()}/{settings.WHATSAPP_APP_ID}/uploads",
        params={"file_length": len(data), "file_type": content_type},
        headers=_headers(),
        timeout=settings.WHATSAPP_TIMEOUT_SECONDS,
    )
    if start.status_code != 200 or not (start.json() or {}).get("id"):
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"Meta رفضت رفع الصورة: {_error_text(start)}")
    session = start.json()["id"]
    upload = requests.post(
        f"{_base()}/{session}",
        data=data,
        headers={"Authorization": f"OAuth {settings.WHATSAPP_ACCESS_TOKEN}", "file_offset": "0"},
        timeout=max(settings.WHATSAPP_TIMEOUT_SECONDS, 30),
    )
    handle = (upload.json() or {}).get("h") if upload.status_code == 200 else None
    if not handle:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"Meta رفضت رفع الصورة: {_error_text(upload)}")
    return handle


def create_template(*, name: str, language: str, body: str, footer: str = "", image: tuple[bytes, str] | None = None) -> dict:
    """Submit a MARKETING template for review. `image` is (bytes, content type) for a picture header."""
    _require()
    components = []
    if image is not None:
        handle = upload_header_image(*image)
        components.append({"type": "HEADER", "format": "IMAGE", "example": {"header_handle": [handle]}})
    body_component = {"type": "BODY", "text": body}
    variables = count_variables(body)
    if variables:
        # Meta reviews a template with sample values for its variables.
        samples = ["أحمد"] + [f"مثال {i}" for i in range(2, variables + 1)]
        body_component["example"] = {"body_text": [samples]}
    components.append(body_component)
    if footer:
        components.append({"type": "FOOTER", "text": footer})
    response = requests.post(
        f"{_base()}/{settings.WHATSAPP_BUSINESS_ACCOUNT_ID}/message_templates",
        json={"name": name, "language": language, "category": "MARKETING", "components": components},
        headers=_headers(),
        timeout=settings.WHATSAPP_TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        raise ApplicationError(ErrorCodes.VALIDATION_ERROR, f"Meta رفضت القالب: {_error_text(response)}")
    data = response.json() or {}
    return {"meta_id": str(data.get("id") or ""), "status": (data.get("status") or "PENDING").upper(), "category": (data.get("category") or "MARKETING").upper()}


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------
def build_message(*, to: str, template_name: str, language: str, body: list[str], image_url: str = "") -> dict:
    components = []
    if image_url:
        components.append({"type": "header", "parameters": [{"type": "image", "image": {"link": image_url}}]})
    if body:
        components.append({"type": "body", "parameters": [{"type": "text", "text": clean_param(v)} for v in body]})
    template = {"name": template_name, "language": {"code": language}}
    if components:
        template["components"] = components
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": str(to).lstrip("+"),
        "type": "template",
        "template": template,
    }


def send(payload: dict) -> dict:
    """{"success", "provider_message_id", "error", "retryable"} — never raises for a Meta refusal."""
    url = f"{_base()}/{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    try:
        response = requests.post(url, json=payload, headers=_headers(), timeout=settings.WHATSAPP_TIMEOUT_SECONDS)
    except (requests.ConnectionError, requests.exceptions.ConnectTimeout) as exc:
        return {"success": False, "provider_message_id": "", "error": f"مش قادرين نوصل لواتساب ({exc.__class__.__name__})", "retryable": True}
    except requests.RequestException as exc:
        # Meta may have taken it before we stopped waiting: never send twice.
        return {"success": False, "provider_message_id": "", "error": f"واتساب ما ردّش ({exc.__class__.__name__})", "retryable": False}
    try:
        data = response.json() or {}
    except ValueError:
        data = {}
    if response.status_code == 200 and data.get("messages"):
        return {"success": True, "provider_message_id": (data["messages"][0] or {}).get("id", ""), "error": "", "retryable": False}
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = error.get("code")
    retryable = response.status_code == 429 or response.status_code >= 500 or code in RETRYABLE_ERROR_CODES
    message = _error_text(response)
    logger.warning("Campaign send failed: code %s: %s", code, message)
    return {"success": False, "provider_message_id": "", "error": f"{code}: {message}"[:500], "retryable": retryable}
