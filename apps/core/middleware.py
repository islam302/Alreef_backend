import uuid
from urllib.parse import unquote

from django.http import JsonResponse

from django.utils.deprecation import MiddlewareMixin

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIDMiddleware(MiddlewareMixin):
    """Attaches a unique request id to every request/response for log correlation."""

    def process_request(self, request):
        request.request_id = request.headers.get(REQUEST_ID_HEADER) or str(uuid.uuid4())

    def process_response(self, request, response):
        request_id = getattr(request, "request_id", None)
        if request_id:
            response[REQUEST_ID_HEADER] = request_id
        return response


class NulByteGuardMiddleware:
    """
    A NUL byte in the path or query string is refused with a 400 here.

    Serializer fields already reject it, but raw query and path values went
    straight to Postgres, which cannot store NUL and raised — an anonymous,
    cheap 500 (`/search/?q=a%00b`, `/coupons/AB%00CD/`) that filled the error
    logs. No legitimate request carries one.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw = request.META.get("QUERY_STRING", "")
        if "\x00" in request.path or "\x00" in unquote(raw):
            return JsonResponse(
                {
                    "success": False,
                    "message": "The request contains an invalid character.",
                    "data": None,
                    "errors": {"code": "VALIDATION_ERROR", "fields": {}},
                },
                status=400,
            )
        return self.get_response(request)
