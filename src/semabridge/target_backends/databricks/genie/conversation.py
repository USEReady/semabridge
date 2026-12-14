"""A Genie conversation: start, follow up, poll. Talks to Genie only through
``GenieClient``; turns messages into answers only through ``mapper``.

Starting or continuing a conversation returns at once (usually ``Pending``);
the caller polls. A query result is fetched only once the message is
COMPLETED and has a query attachment.
"""

from __future__ import annotations

from typing import Any

from semabridge.ai.analyst.base import AnalystAnswer, ConversationHandle
from semabridge.target_backends.databricks.genie import mapper
from semabridge.target_backends.databricks.genie.client import GenieClient


class GenieConversation:
    def __init__(self, client: GenieClient) -> None:
        self.client = client

    def start(self, space_id: str, question: str) -> AnalystAnswer:
        payload = self.client.start_conversation(space_id, question)
        return self._answer(space_id, payload)

    def follow_up(self, handle: ConversationHandle, question: str) -> AnalystAnswer:
        space_id, conversation_id = handle.get("space_id"), handle.get("conversation_id")
        payload = self.client.send_message(space_id, conversation_id, question)
        return self._answer(space_id, payload, conversation_id=conversation_id)

    def poll(self, handle: ConversationHandle) -> AnalystAnswer:
        space_id, conversation_id, message_id = (handle.get("space_id"), handle.get("conversation_id"),
                                                 handle.get("message_id"))
        message = self.client.get_message(space_id, conversation_id, message_id)
        return self._finish(handle, message)

    # --- internals -------------------------------------------------------------------------------

    def _answer(self, space_id: str, payload: Any, *, conversation_id: str = "") -> AnalystAnswer:
        conv, mid = mapper.message_ids(payload)
        handle = mapper.handle_for(space_id, conv or conversation_id, mid)
        return self._finish(handle, mapper.message_of(payload))

    def _finish(self, handle: ConversationHandle, message: Any) -> AnalystAnswer:
        result = None
        if mapper.message_state(message) == mapper.COMPLETED:
            attachment = mapper.query_attachment(message)
            if attachment and attachment.get("attachment_id"):
                result = self.client.get_query_result(handle.get("space_id"), handle.get("conversation_id"),
                                                      handle.get("message_id"), str(attachment["attachment_id"]))
        return mapper.to_answer(message, handle, result)
