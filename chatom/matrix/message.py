"""Matrix-specific message model."""

from typing import Any

from chatom.base import Field, Message

__all__ = ("MatrixMessage",)


class MatrixMessage(Message):
    """A Matrix room message event."""

    msgtype: str = Field(default="m.text", description="Matrix message type.")
    event_type: str = Field(default="m.room.message", description="Matrix event type.")
    transaction_id: str = Field(default="", description="Client transaction ID when available.")
    relates_to: dict[str, Any] = Field(default_factory=dict, description="Matrix relation data.")
    replacement_event_id: str = Field(default="", description="Event ID of the m.replace event when this message has been edited.")

    @property
    def event_id(self) -> str:
        """Return Matrix event ID."""
        return self.id

    @property
    def room_id(self) -> str:
        """Return containing room ID."""
        return self.channel.id if self.channel else ""

    def split_reply_quote(self, text: str) -> tuple[str, str]:
        """Separate a reply's text from the fallback quote some clients put before it.

        The fallback is the run of ``>`` lines that opens a reply's ``body``,
        followed by a blank line. Only a reply, one with a :attr:`reference`, is split.
        """
        lines = text.split("\n")
        quoted = 0
        while self.reference is not None and quoted < len(lines) and lines[quoted].startswith(">"):
            quoted += 1
        if not quoted or (quoted < len(lines) and lines[quoted].strip()):
            return text, ""
        return "\n".join(lines[quoted:]).strip(), "\n".join(lines[:quoted])
