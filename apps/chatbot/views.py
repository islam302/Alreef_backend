from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.views import APIView

from apps.chatbot import services
from apps.chatbot.serializers import ChatReplySerializer, ChatRequestSerializer
from apps.core.error_codes import ApplicationError, ErrorCodes
from apps.core.response import success_response
from apps.orders.guest import client_id

MAX_BODY_BYTES = 24 * 1024
from apps.core.schema import envelope


@extend_schema(tags=["Chat"], request=ChatRequestSerializer, responses=envelope(ChatReplySerializer, name="ChatReply"))
class ChatView(APIView):
    """
    POST /api/v1/chat/

    Anonymous and throttled (`chat` scope). Proxies the storefront's chat
    widget to the assistant so the provider's key stays on the server.
    """

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "chat"

    def post(self, request):
        # A real request is a few KB; refuse a huge body before parsing it.
        try:
            size = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            size = 0
        if size > MAX_BODY_BYTES:
            raise ApplicationError(ErrorCodes.VALIDATION_ERROR, "The message is too long.")
        serializer = ChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        answer = services.ask(data["question"], data["history"], client=client_id(request))
        return success_response({"answer": answer})
