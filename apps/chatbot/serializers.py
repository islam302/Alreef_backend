from rest_framework import serializers

# The storefront keeps the conversation and sends its last three exchanges.
# Anything longer is cut here too, so a hand-written request cannot make the
# upstream model read (and the shop pay for) an arbitrarily long transcript.
MAX_HISTORY = 6
# Longer than any real question, far shorter than what a script would send to
# run up the bill. A history list longer than this is refused outright rather
# than validated turn by turn and then cut.
MAX_QUESTION = 1000
MAX_TURN = 1500
MAX_HISTORY_SENT = 12


class ChatTurnSerializer(serializers.Serializer):
    # No "system" role: that would let a visitor rewrite the assistant's brief.
    role = serializers.ChoiceField(choices=["user", "assistant"])
    # An assistant answer may run long: kept, but cut to MAX_TURN before it is
    # forwarded (validate_history). A visitor's own turn is capped the same way.
    content = serializers.CharField(max_length=4000, trim_whitespace=True)


class ChatRequestSerializer(serializers.Serializer):
    question = serializers.CharField(max_length=MAX_QUESTION, trim_whitespace=True)
    history = ChatTurnSerializer(many=True, required=False, default=list, max_length=MAX_HISTORY_SENT)
    # No language field: the assistant answers in the language of the question.

    def validate_history(self, value):
        return [{**turn, "content": turn["content"][:MAX_TURN]} for turn in value[-MAX_HISTORY:]]


class ChatReplySerializer(serializers.Serializer):
    answer = serializers.CharField()
