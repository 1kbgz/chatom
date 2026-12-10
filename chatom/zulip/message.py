"""Zulip-specific message model."""

import re
from typing import Any

from ..base import Field, Message

__all__ = ("ZulipMessage",)

# Zulip's "Quote and reply" starts the reply with a silent mention of the quoted
# author, a link to the message ending /near/<id>, and a fenced quote block. The
# link text is translated, so only the structure is matched.
QUOTE_AND_REPLY = re.compile(
    r"@_\*\*(?P<name>[^*|\n]+)(?:\|(?P<user_id>\d+))?\*\* \[[^\]\n]*\]\((?P<link>[^)\s]*)\):\n"
    r"(?P<fence>`{3,}|~{3,})quote\n(?P<quote>.*?)\n(?P=fence)[ \t]*(?:\n|$)",
    re.DOTALL,
)


class ZulipMessage(Message):
    """Message fields specific to Zulip's topic-oriented API."""

    topic: str = Field(default="", description="Topic for a channel message.")
    recipient_id: int | None = Field(default=None, description="Zulip recipient ID.")
    sender_email: str = Field(default="", description="Sender's Zulip API email.")
    client: str = Field(default="", description="Client that sent the message.")
    flags: list[str] = Field(default_factory=list, description="Per-user Zulip message flags.")
    zulip_reactions: list[dict[str, Any]] = Field(default_factory=list, description="Raw Zulip reaction objects.")

    @property
    def subject(self) -> str:
        """Legacy Zulip name for topic."""
        return self.topic

    def split_reply_quote(self, text: str) -> tuple[str, str]:
        """Separate a "Quote and reply" message's text from its leading quote block."""
        match = QUOTE_AND_REPLY.match(text)
        if match is None:
            return text, ""
        return text[match.end() :].strip(), match.group(0).strip()
