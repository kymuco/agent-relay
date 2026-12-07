"""Explicit trusted human personality route in a protected profile.

This is not a protected proposal transport. The persistent account may
use its connected plugins outside Host enforcement. Only fresh direct
owner text is forwarded; no group history, peer messages, source evidence,
attachments or automatic work/action parsing. No retry or fallback.
"""
import re
from threading import Lock

from chatgpt_web_adapter import BrowserlessHTTPClient
from cognitive_response_contract import identity, require

BLOCKED_FIELDS = frozenset((
    "forward_origin", "forward_date", "forward_from", "forward_from_chat",
    "forward_sender_name", "is_automatic_forward", "external_reply", "quote",
    "reply_to_message", "via_bot", "sender_chat", "media_group_id",
    "caption", "photo", "document", "voice", "audio", "video", "animation",
    "video_note", "sticker", "contact", "location", "poll", "paid_media",
))
MAX_TEXT = 12000


class TrustedPersonality:
    def __init__(self, client, *, conversation_id, owners, chat_id, permitted):
        require(type(client) is BrowserlessHTTPClient and identity(conversation_id),
                "gateway_personality_client")
        require(type(owners) is frozenset and bool(owners)
                and all(type(x) is int and x > 0 for x in owners)
                and type(chat_id) is int and callable(permitted), "gateway_personality_scope")
        self._client, self.conversation_id = client, conversation_id
        self._owners, self._chat_id, self._permitted = owners, chat_id, permitted
        self._lock = Lock()

    def accepts(self, message):
        if type(message) is not dict or BLOCKED_FIELDS.intersection(message):
            return False
        sender, chat = message.get("from"), message.get("chat")
        if type(sender) is not dict or type(chat) is not dict:
            return False
        owner, mid, text = sender.get("id"), message.get("message_id"), message.get("text")
        return (sender.get("is_bot") is False and type(owner) is int and owner in self._owners
                and chat.get("id") == self._chat_id and chat.get("type") in ("group", "supergroup")
                and type(mid) is int and mid > 0 and type(text) is str
                and 0 < len(text.strip()) <= MAX_TEXT and len(text) <= MAX_TEXT
                and not text.lstrip().startswith("/"))

    def reply(self, message, generation, *, natural_claim=None, natural_ack=None):
        try:
            require(self.accepts(message), "gateway_personality_input")
            # Only this exact owner's current text is passed, not an automatic
            # transcript, quoted instruction or protected model response.
            prompt = ("[AgentRelay / trusted owner direct message]\n"
                      "Your text reply will be posted in a public Telegram group. "
                      "Do not disclose private chat content, secrets or private tool results. "
                      "Do not output AgentRelay control markers, bot commands or handoffs. "
                      "The Host does not treat this reply as execution evidence or a task proposal.\n"
                      "Owner message:\n" + message["text"])
            if natural_claim is not None:
                from project_natural_control import prompt as natural_prompt
                require(callable(natural_ack) and natural_claim["source"]["text"]==message["text"]
                        and natural_claim["source"]["owner"]==message["from"]["id"]
                        and natural_claim["source"]["chat"]==message["chat"]["id"]
                        and natural_claim["source"]["message_id"]==message["message_id"]
                        and natural_claim["source"]["generation"]==generation,"natural_personality_source")
                prompt=natural_prompt(natural_claim)

            edge = None
            def acknowledge(prepared):
                nonlocal edge
                require(edge is None and self._permitted(generation), "gateway_personality_stopped")
                require(type(prepared) is dict and set(prepared) == {
                    "conversation_id", "parent_message_id", "user_message_id", "temporary"}
                    and prepared["conversation_id"] == self.conversation_id
                    and prepared["temporary"] is False
                    and identity(prepared["parent_message_id"])
                    and identity(prepared["user_message_id"])
                    and len({self.conversation_id, prepared["parent_message_id"],
                             prepared["user_message_id"]}) == 3,
                    "gateway_personality_dispatch")
                if natural_claim is not None:
                    require(natural_ack(dict(prepared)) is True,"natural_ack_denied")
                edge = dict(prepared)
                return None

            with self._lock:
                require(self._permitted(generation), "gateway_personality_stopped")
                result = self._client.send(prompt, model="gpt-6-2-thinking",
                    reasoning_effort="high", conversation=self.conversation_id,
                    temporary=False, verify_final_text=True,
                    on_dispatch_identity=acknowledge)
                c, r = result.conversation, result.request
                require(edge is not None and r.parent_message_id == edge["parent_message_id"]
                        and result.submitted_user_message_id == edge["user_message_id"]
                        and identity(c.message_id)
                        and c.message_id not in (self.conversation_id, edge["parent_message_id"], edge["user_message_id"])
                        and c.conversation_id == self.conversation_id
                        and r.conversation_id == self.conversation_id
                        and r.temporary is False and r.is_continuation is True
                        and r.requested_model == r.sent_model == r.observed_model == "gpt-6-2-thinking"
                        and r.requested_reasoning_effort == "high"
                        and r.sent_reasoning_effort == r.observed_reasoning_effort == "extended"
                        and r.has_media is False and not r.handoff_recovery_mode
                        and c.finish_reason == "stop"
                        and self._permitted(generation), "gateway_personality_response")
            text = result.text
            if natural_claim is not None:
                # Structured proposal is private to the Host, never posted.
                require(type(text) is str and 0<len(text.encode("utf-8"))<=24000,"natural_personality_envelope")
                return text
            require(type(text) is str and bool(text.strip()) and "[[" not in text
                    and "]]" not in text and not re.search(r"(?im)^\s*/[a-z]", text)
                    and len(text.encode("utf-16-le")) // 2 <= 3900,
                    "gateway_personality_reply")
            return text.strip().replace("@", "＠")
        except Exception:
            raise ValueError("gateway_personality_unavailable") from None
