"""Telegram-specific Message model.

This module provides the Telegram-specific Message class.
"""

from collections.abc import Callable
from datetime import UTC
from typing import TYPE_CHECKING, Any

from chatom.base import Attachment, AttachmentType, ChannelType, Field, Image, Message, User
from chatom.telegram.channel import CHANNEL_TYPES, TelegramChannel
from chatom.telegram.user import TelegramUser

if TYPE_CHECKING:
    from chatom.format import FormattedMessage

__all__ = ("TelegramMessage",)


def _entity_text(text: str, offset: int, length: int) -> str:
    """Return the text an entity covers. Telegram counts offsets in UTF-16 code units."""
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode("utf-16-le")


def _telegram_attachments(msg: Any) -> list[Attachment]:
    """Extract chatom attachments from a python-telegram-bot Message.

    Telegram does not expose download URLs directly — each media object
    carries a ``file_id`` that must be resolved via ``getFile``.  The
    ``file_id`` is stored as the attachment ``id`` so
    :meth:`TelegramBackend.download_attachment` can fetch the bytes.
    """
    attachments: list[Attachment] = []

    photos = getattr(msg, "photo", None)
    if photos:
        largest = photos[-1]  # Telegram orders photo sizes smallest-to-largest
        attachments.append(
            Image(
                id=largest.file_id,
                filename="photo.jpg",
                content_type="image/jpeg",
                size=getattr(largest, "file_size", None),
                width=getattr(largest, "width", None),
                height=getattr(largest, "height", None),
            )
        )

    document = getattr(msg, "document", None)
    if document is not None:
        content_type = getattr(document, "mime_type", "") or ""
        attachments.append(
            Attachment(
                id=document.file_id,
                filename=getattr(document, "file_name", "") or "file",
                content_type=content_type,
                size=getattr(document, "file_size", None),
                attachment_type=(Attachment.from_content_type(content_type) if content_type else AttachmentType.FILE),
            )
        )

    video = getattr(msg, "video", None)
    if video is not None:
        content_type = getattr(video, "mime_type", "") or "video/mp4"
        attachments.append(
            Attachment(
                id=video.file_id,
                filename=getattr(video, "file_name", "") or "video.mp4",
                content_type=content_type,
                size=getattr(video, "file_size", None),
                attachment_type=AttachmentType.VIDEO,
            )
        )

    audio = getattr(msg, "audio", None)
    if audio is not None:
        content_type = getattr(audio, "mime_type", "") or "audio/mpeg"
        attachments.append(
            Attachment(
                id=audio.file_id,
                filename=getattr(audio, "file_name", "") or "audio",
                content_type=content_type,
                size=getattr(audio, "file_size", None),
                attachment_type=AttachmentType.AUDIO,
            )
        )

    voice = getattr(msg, "voice", None)
    if voice is not None:
        content_type = getattr(voice, "mime_type", "") or "audio/ogg"
        attachments.append(
            Attachment(
                id=voice.file_id,
                filename="voice.ogg",
                content_type=content_type,
                size=getattr(voice, "file_size", None),
                attachment_type=AttachmentType.AUDIO,
            )
        )

    return attachments


class TelegramMessage(Message):
    """Telegram-specific message with additional Telegram fields.

    Attributes:
        message_id: Telegram's integer message ID within the chat.
        chat_id: The chat ID this message belongs to.
        message_thread_id: Thread (topic) ID in a forum supergroup.
        reply_to_message_id: ID of the message being replied to.
        forward_origin: Information about the original forwarded message.
        entities: List of special entities (mentions, URLs, etc.) from the API.
        has_protected_content: Whether the message is protected from forwarding.
    """

    message_id: int = Field(
        default=0,
        description="Telegram's integer message ID within the chat.",
    )
    chat_id: str = Field(
        default="",
        description="The chat ID this message belongs to.",
    )
    message_thread_id: int | None = Field(
        default=None,
        description="Thread (topic) ID in a forum supergroup.",
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="ID of the message being replied to.",
    )
    forward_origin: dict[str, Any] | None = Field(
        default=None,
        description="Information about the original forwarded message.",
    )
    entities: list[dict[str, Any]] = Field(
        default_factory=list,
        description="List of message entities from the API.",
    )
    has_protected_content: bool = Field(
        default=False,
        description="Whether the message is protected from forwarding.",
    )

    def to_formatted(self) -> "FormattedMessage":
        """Convert this Telegram message to a FormattedMessage.

        Returns:
            FormattedMessage: The formatted message representation.
        """
        from chatom.format import FormattedAttachment, FormattedMessage

        fm = FormattedMessage()

        if self.content:
            fm.add_text(self.content)

        for att in self.attachments:
            fm.attachments.append(
                FormattedAttachment(
                    filename=att.filename,
                    url=att.url,
                    content_type=att.content_type,
                    size=att.size,
                )
            )

        fm.metadata["source_backend"] = "telegram"
        fm.metadata["message_id"] = self.id
        if self.chat_id:
            fm.metadata["chat_id"] = self.chat_id

        return fm

    @classmethod
    def from_formatted(
        cls,
        formatted: "FormattedMessage",
        backend: str = "",
        **kwargs: Any,
    ) -> "TelegramMessage":
        """Create a TelegramMessage from a FormattedMessage.

        Args:
            formatted: The FormattedMessage to convert.
            backend: Target backend (ignored, always uses HTML format).
            **kwargs: Additional message attributes.

        Returns:
            TelegramMessage: A new TelegramMessage instance.
        """
        from chatom.format import Format

        content = formatted.render(Format.TELEGRAM_HTML)

        return cls(
            content=content,
            backend="telegram",
            metadata=dict(formatted.metadata),
            **kwargs,
        )

    @classmethod
    def from_api_response(cls, data: dict[str, Any]) -> "TelegramMessage":
        """Create a TelegramMessage from a Telegram API response dict.

        Args:
            data: The API response data (message dict).

        Returns:
            A TelegramMessage instance.
        """
        from datetime import datetime

        from_data = data.get("from", {})
        author = (
            TelegramUser(
                id=str(from_data.get("id", "")),
                name=from_data.get("first_name", ""),
                handle=from_data.get("username", ""),
                first_name=from_data.get("first_name", ""),
                last_name=from_data.get("last_name", ""),
                username=from_data.get("username", ""),
                is_bot=from_data.get("is_bot", False),
            )
            if from_data
            else None
        )

        chat_data = data.get("chat", {})
        chat_id = str(chat_data.get("id", ""))
        channel = (
            TelegramChannel(
                id=chat_id,
                name=chat_data.get("title", "") or chat_data.get("first_name", "") or "",
                channel_type=CHANNEL_TYPES.get(chat_data.get("type", ""), ChannelType.UNKNOWN),
            )
            if chat_data
            else None
        )

        msg_id = data.get("message_id", 0)
        date = data.get("date")
        created_at = datetime.fromtimestamp(date, tz=UTC) if isinstance(date, (int, float)) else None

        content = data.get("text", "") or data.get("caption", "") or ""
        # Extract mention entities
        mention_users: list[User] = []
        mention_texts: dict[str, str] = {}
        for entity in data.get("entities", []):
            if entity.get("type") == "text_mention" and entity.get("user"):
                u = entity["user"]
                user = TelegramUser(id=str(u.get("id", "")), name=u.get("first_name", ""), handle=u.get("username", ""))
                mention_users.append(user)
                mention_texts[user.id] = _entity_text(content, entity.get("offset", 0), entity.get("length", 0))

        return cls(
            id=str(msg_id),
            content=content,
            message_id=msg_id,
            chat_id=chat_id,
            channel=channel,
            author=author,
            is_bot=author.is_bot if author else False,
            created_at=created_at,
            is_edited=data.get("edit_date") is not None,
            message_thread_id=data.get("message_thread_id"),
            reply_to_message_id=data.get("reply_to_message", {}).get("message_id") if data.get("reply_to_message") else None,
            reply_to=cls.from_api_response(data["reply_to_message"]) if data.get("reply_to_message") else None,
            entities=data.get("entities", []),
            has_protected_content=data.get("has_protected_content", False),
            mentions=mention_users,
            mention_texts=mention_texts,
            raw=data,
            backend="telegram",
        )

    @classmethod
    def from_telegram_message(cls, msg: Any) -> "TelegramMessage":
        """Create a TelegramMessage from a python-telegram-bot Message object.

        Args:
            msg: A telegram.Message object.

        Returns:
            A TelegramMessage instance.
        """

        author = TelegramUser.from_telegram_user(msg.from_user) if msg.from_user else None
        channel = TelegramChannel.from_telegram_chat(msg.chat) if msg.chat else None

        content = msg.text or msg.caption or ""
        # Extract mention entities
        mention_users: list[User] = []
        mention_texts: dict[str, str] = {}
        for entity in msg.entities or ():
            if entity.type == "text_mention" and entity.user:
                user = TelegramUser.from_telegram_user(entity.user)
                mention_users.append(user)
                mention_texts[user.id] = _entity_text(content, entity.offset, entity.length)

        return cls(
            id=str(msg.message_id),
            content=content,
            message_id=msg.message_id,
            chat_id=str(msg.chat.id) if msg.chat else "",
            channel=channel,
            author=author,
            is_bot=author.is_bot if author else False,
            created_at=msg.date.replace(tzinfo=UTC) if msg.date and msg.date.tzinfo is None else msg.date,
            is_edited=msg.edit_date is not None,
            message_thread_id=msg.message_thread_id,
            reply_to_message_id=msg.reply_to_message.message_id if msg.reply_to_message else None,
            reply_to=cls.from_telegram_message(msg.reply_to_message) if msg.reply_to_message else None,
            entities=[{"type": e.type, "offset": e.offset, "length": e.length} for e in (msg.entities or [])],
            has_protected_content=getattr(msg, "has_protected_content", False) or False,
            mentions=mention_users,
            mention_texts=mention_texts,
            attachments=_telegram_attachments(msg),
            backend="telegram",
        )

    def resolve_username_mentions(self, lookup: Callable[[str], User | None]) -> None:
        """Add the @username mentions that ``lookup`` can resolve.

        Telegram reports an @username mention as text without a user ID, and
        the Bot API cannot look up a user by username, so ``lookup`` is given
        the username without its @ and returns a known user or None.
        """
        for entity in self.entities:
            if entity.get("type") != "mention":
                continue
            text = _entity_text(self.content, entity.get("offset", 0), entity.get("length", 0))
            user = lookup(text.removeprefix("@"))
            if user is not None and user.id not in self.mention_texts:
                self.mentions.append(user)
                self.mention_texts[user.id] = text

    def mentions_user(self, user: User) -> bool:
        """Check if this message mentions a specific user.

        Args:
            user: The User to check for.

        Returns:
            True if the message mentions the user.
        """
        user_id = str(user.id)
        for m in self.mentions:
            if str(m.id) == user_id:
                return True
        return False
