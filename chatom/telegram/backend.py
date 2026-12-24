"""Telegram backend implementation for chatom."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import datetime
from logging import getLogger
from typing import Any, ClassVar, cast

from pydantic import Field

from ..backend import AttachmentDownloadLimitError, BackendBase
from ..base import (
    TELEGRAM_CAPABILITIES,
    BackendCapabilities,
    Channel,
    Emoji,
    Interaction,
    InteractionType,
    Message,
    MessageType,
    Presence,
    ReactionEvent,
    ReactionEventType,
    User,
)
from ..format.telegram import sanitize_telegram_html
from ..format.variant import Format
from .channel import TelegramChannel
from .config import TelegramConfig
from .mention import mention_channel as _mention_channel, mention_user as _mention_user
from .message import TelegramMessage
from .presence import TelegramPresence
from .user import TelegramUser

__all__ = ("TelegramBackend",)

_log = getLogger(__name__)


def _telegram_emoji(reaction: Any) -> Emoji:
    """Convert a python-telegram-bot ``ReactionType``."""
    if getattr(reaction, "emoji", None):
        return Emoji(name=reaction.emoji, unicode=reaction.emoji)
    if getattr(reaction, "custom_emoji_id", None):
        return Emoji(id=reaction.custom_emoji_id, is_custom=True)
    return Emoji(name=str(reaction.type))


def _telegram_keyboard(rows: list[dict[str, Any]]) -> Any:
    """Build an inline keyboard from action rows in chatom's generic form.

    Telegram has buttons only, so a menu in a row is left out.
    """
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    keyboard = [
        [
            InlineKeyboardButton(component["label"], url=component["url"])
            if component.get("url")
            else InlineKeyboardButton(component["label"], callback_data=component["action_id"])
            for component in row.get("components", [])
            if component.get("type") == "button"
        ]
        for row in rows
    ]
    return InlineKeyboardMarkup([row for row in keyboard if row])


def _telegram_reaction_events(update: Any) -> list[ReactionEvent]:
    """Turn a ``MessageReactionUpdated`` into one event per emoji added or removed."""
    old, new = set(update.old_reaction), set(update.new_reaction)
    message = TelegramMessage(
        id=str(update.message_id),
        message_id=update.message_id,
        chat_id=str(update.chat.id),
        channel=TelegramChannel.from_telegram_chat(update.chat),
        backend="telegram",
    )
    user = TelegramUser.from_telegram_user(update.user) if update.user else None
    changes = [(r, ReactionEventType.ADDED) for r in update.new_reaction if r not in old]
    changes += [(r, ReactionEventType.REMOVED) for r in update.old_reaction if r not in new]
    return [
        ReactionEvent(message=message, user=user, emoji=_telegram_emoji(r), event_type=event_type, timestamp=update.date, backend="telegram")
        for r, event_type in changes
    ]


class TelegramBackend(BackendBase):
    """Telegram backend implementation using python-telegram-bot.

    Uses the Telegram Bot API via python-telegram-bot library for
    all API interactions. Supports sending/receiving messages,
    reactions, file uploads, and real-time message streaming via polling.

    Attributes:
        name: The backend identifier ('telegram').
        display_name: Human-readable name.
        format: Telegram uses the Bot API HTML subset for rich text.
        capabilities: Telegram-specific capabilities.
        config: Telegram-specific configuration.

    Example:
        >>> config = TelegramConfig(bot_token="123456:ABC-DEF...")
        >>> backend = TelegramBackend(config=config)
        >>> await backend.connect()
        >>> msg = await backend.send_message("-100123456789", "Hello!")
    """

    name: ClassVar[str] = "telegram"
    display_name: ClassVar[str] = "Telegram"
    format: ClassVar[Format] = Format.TELEGRAM_HTML
    looks_up_any_user: ClassVar[bool] = False

    # Type classes for this backend (used by conversion module)
    user_class: ClassVar[type] = TelegramUser
    channel_class: ClassVar[type] = TelegramChannel
    presence_class: ClassVar[type] = TelegramPresence

    capabilities: BackendCapabilities | None = TELEGRAM_CAPABILITIES
    config: TelegramConfig = Field(default_factory=TelegramConfig)

    # Internal bot instance (set during connect)
    _bot: Any = None

    # The one poller of the bot's updates, which the event and interaction streams share
    _update_task: Any = None
    _update_queues: Any = None

    # Cached bot info
    _bot_user_id: str | None = None
    _bot_user_name: str | None = None

    @property
    def bot_user_id(self) -> str | None:
        """Get the bot's user ID."""
        return self._bot_user_id

    @property
    def bot_user_name(self) -> str | None:
        """Get the bot's username."""
        return self._bot_user_name

    model_config = {"arbitrary_types_allowed": True}  # noqa: RUF012

    async def connect(self) -> None:
        """Connect to Telegram by initializing the Bot and verifying credentials.

        Raises:
            ImportError: If python-telegram-bot is not installed.
            RuntimeError: If the token is missing or invalid.
        """
        try:
            from telegram import Bot
            from telegram.request import HTTPXRequest
        except ImportError:
            raise ImportError("python-telegram-bot is required for Telegram backend. Install with: pip install python-telegram-bot")

        token = self.config.bot_token_str
        if not token:
            raise ValueError("bot_token is required in TelegramConfig")

        request = HTTPXRequest(
            connect_timeout=self.config.connect_timeout,
            read_timeout=self.config.read_timeout,
            write_timeout=self.config.write_timeout,
            pool_timeout=self.config.pool_timeout,
        )
        api_url = self.config.api_url.rstrip("/")
        if api_url:
            self._bot = Bot(token=token, request=request, base_url=f"{api_url}/bot", base_file_url=f"{api_url}/file/bot")
        else:
            self._bot = Bot(token=token, request=request)
        await self._bot.initialize()

        # Verify credentials with getMe
        me = await self._bot.get_me()
        self._bot_user_id = str(me.id)
        self._bot_user_name = me.username
        self.connected = True

    async def disconnect(self) -> None:
        """Disconnect from Telegram."""
        if self._bot is not None:
            await self._bot.shutdown()
            self._bot = None
        self._bot_user_id = None
        self._bot_user_name = None
        self.connected = False

    async def is_channel_member(self, channel: str | Channel, user: str | User) -> bool:
        """Return whether a user is in a chat, using getChatMember.

        Telegram bots cannot list chat members, so this checks the one user.
        """
        from telegram.error import BadRequest

        self._ensure_connected()
        chat_id = await self._resolve_channel_id(channel)
        user_id = user.id if isinstance(user, User) else user
        if chat_id == user_id:
            # A private chat's ID is the other user's ID.
            return True
        try:
            member = await self._bot.get_chat_member(chat_id=int(chat_id), user_id=int(user_id))
        except BadRequest:
            return False
        return member.status not in ("left", "kicked") and getattr(member, "is_member", True)

    def _ensure_connected(self) -> None:
        """Ensure the bot is connected."""
        if not self.connected or self._bot is None:
            raise ConnectionError("Not connected to Telegram. Call connect() first.")

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> User | None:
        """Fetch a user from Telegram.

        Note: Telegram Bot API does not support arbitrary user lookup.
        Users can only be fetched if the bot has interacted with them
        via getChatMember in a known chat. ID-based lookup checks the
        cache first. name/handle lookup is cache-only.

        Args:
            identifier: A TelegramUser object or user ID string.
            id: User ID.
            name: Display name to search for (cache only).
            email: Email (not supported by Telegram).
            handle: Username to search for (cache only).

        Returns:
            The user if found, None otherwise.
        """
        self._ensure_connected()

        # Handle User object input
        if isinstance(identifier, TelegramUser):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier) if isinstance(identifier, str) else str(identifier.id)

        # Check cache first
        if id:
            cached = self.users.get_by_id(id)
            if cached:
                return cached

        # Search by name or handle in cache
        if name or handle:
            for cached_user in self.users.all():
                if isinstance(cached_user, TelegramUser):
                    if name and cached_user.name.lower() == name.lower():
                        return cached_user
                    if handle and (cached_user.handle.lower() == handle.lower() or cached_user.username.lower() == handle.lower()):
                        return cached_user

        return None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Channel | None:
        """Fetch a channel (chat) from Telegram.

        Uses the getChat API to fetch chat information by ID.
        Name-based lookup checks cache only.

        Args:
            identifier: A TelegramChannel object or chat ID string.
            id: Chat ID.
            name: Chat name to search for (cache only).

        Returns:
            The channel if found, None otherwise.
        """
        self._ensure_connected()

        # Handle Channel object input
        if isinstance(identifier, TelegramChannel):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier) if isinstance(identifier, str) else str(identifier.id)

        # Check cache first
        if id:
            cached = self.channels.get_by_id(id)
            if cached:
                return cached

        # Fetch by ID from API
        if id:
            return await self._fetch_channel_by_id(id)

        # Search by name in cache (match on title or username)
        if name:
            name_lower = name.lower()
            name_stripped = name.lstrip("@").lower()
            for cached_channel in self.channels.all():
                if isinstance(cached_channel, TelegramChannel):
                    if cached_channel.name.lower() == name_lower:
                        return cached_channel
                    if cached_channel.username and cached_channel.username.lower() == name_stripped:
                        return cached_channel

            # Try @username lookup via getChat (works for public groups/channels)
            try:
                chat = await self._bot.get_chat(chat_id=f"@{name_stripped}")
                if chat:
                    channel = TelegramChannel.from_telegram_chat(chat)
                    self.channels.add(channel)
                    return channel
            except Exception as e:  # noqa: BLE001
                _log.debug("getChat(@%s) failed: %s", name_stripped, e)

        return None

    async def _fetch_channel_by_id(self, chat_id: str) -> TelegramChannel | None:
        """Fetch a chat by ID from the Telegram API."""
        try:
            chat = await self._bot.get_chat(chat_id=int(chat_id))
            if chat:
                channel = TelegramChannel.from_telegram_chat(chat)
                self.channels.add(channel)
                return channel
        except Exception as e:  # noqa: BLE001
            _log.warning("Error fetching chat %s: %s", chat_id, e)
        return None

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch messages from a Telegram chat.

        Note: The Telegram Bot API does not support fetching message history.
        Bots can only receive messages in real-time via updates/webhooks.
        This method returns an empty list as message history is not available.

        Args:
            channel: The channel to fetch messages from.
            limit: Maximum number of messages.
            before: Fetch messages before this message.
            after: Fetch messages after this message.

        Returns:
            Empty list (Telegram Bot API limitation).
        """
        self._ensure_connected()
        # Telegram Bot API does not provide a message history endpoint
        return []

    async def _send_message(
        self,
        channel: str | Channel,
        content: str,
        **kwargs: Any,
    ) -> TelegramMessage:
        """Send a message to a Telegram chat.

        Uses the sendMessage API. Supports HTML parse mode by default.

        Args:
            channel: The chat to send to (ID string or Channel object).
            content: The message content (HTML formatted).
                        kwargs: Telegram thread, reply, parse mode, notification, and content-protection options.

        Returns:
            The sent message.
        """
        self._ensure_connected()

        chat_id = await self._resolve_channel_id(channel)

        # Default to HTML parse mode
        parse_mode = kwargs.pop("parse_mode", "HTML")
        if parse_mode and str(parse_mode).upper() == "HTML":
            content = sanitize_telegram_html(content)

        # Build send kwargs
        send_kwargs: dict[str, Any] = {
            "chat_id": int(chat_id),
            "text": content,
            "parse_mode": parse_mode,
        }

        # Handle thread (standardized) / thread_id (legacy) for forum topics
        thread_val = self._extract_thread_id(kwargs.pop("thread", None))
        if thread_val is None and "thread_id" in kwargs:
            thread_val = kwargs.pop("thread_id")
        if thread_val is not None:
            send_kwargs["message_thread_id"] = int(thread_val)

        # Handle reply_to
        reply_to_id = self._extract_reply_to_id(kwargs.pop("reply_to", None))
        if reply_to_id is not None:
            send_kwargs["reply_to_message_id"] = int(reply_to_id)

        if kwargs.get("components"):
            send_kwargs["reply_markup"] = _telegram_keyboard(kwargs["components"])

        # Pass through supported kwargs
        for key in ("disable_notification", "protect_content"):
            if key in kwargs:
                send_kwargs[key] = kwargs.pop(key)

        msg = await self._bot.send_message(**send_kwargs)
        result = TelegramMessage.from_telegram_message(msg)

        return result

    async def upload_file(
        self,
        channel: str | Channel,
        data: bytes,
        filename: str = "file",
        content_type: str = "",
        title: str = "",
        content: str = "",
        **kwargs: Any,
    ) -> Message:
        """Upload a file to a Telegram chat.

        Uses ``send_photo`` for image MIME types and ``send_document``
        for everything else.
        """
        import io

        self._ensure_connected()

        chat_id = await self._resolve_channel_id(channel)
        buf = io.BytesIO(data)
        buf.name = filename  # python-telegram-bot reads .name for the filename

        send_kwargs: dict[str, Any] = {"chat_id": int(chat_id)}
        if content:
            send_kwargs["caption"] = content
            send_kwargs["parse_mode"] = "HTML"

        if content_type.startswith("image/"):
            msg = await self._bot.send_photo(photo=buf, **send_kwargs)
        else:
            msg = await self._bot.send_document(document=buf, **send_kwargs)

        return TelegramMessage.from_telegram_message(msg)

    async def download_attachment(
        self,
        attachment: Any,
        *,
        message: Message | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        """Download an attachment's bytes from Telegram.

        Telegram media is referenced by ``file_id`` (stored as the
        attachment ``id``), which is resolved to a temporary download via
        ``getFile``.
        """
        if max_bytes is not None and max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")

        if attachment.data is not None:
            return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

        file_id = (getattr(attachment, "id", "") or "").strip()
        if file_id:
            self._ensure_connected()
            tg_file = await self._bot.get_file(file_id)
            if max_bytes is not None:
                file_size = getattr(tg_file, "file_size", None)
                if file_size is not None and file_size > max_bytes:
                    raise AttachmentDownloadLimitError(max_bytes, file_size)
                file_path = (getattr(tg_file, "file_path", None) or "").strip()
                if not file_path.startswith(("http://", "https://")):
                    raise AttachmentDownloadLimitError(max_bytes)
                return await self._download_url(file_path, max_bytes=max_bytes)
            data = await tg_file.download_as_bytearray()
            return bytes(data)

        return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> TelegramMessage:
        """Edit a Telegram message.

        Uses the editMessageText API.

        Args:
            message: The message to edit (ID string or TelegramMessage).
            content: The new content.
            channel: The chat containing the message (required if message is str).
            **kwargs: Additional options.

        Returns:
            The edited message.
        """
        self._ensure_connected()

        chat_id, message_id = await self._resolve_message_id(message, channel)

        edit_kwargs: dict[str, Any] = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "text": content,
            "parse_mode": kwargs.pop("parse_mode", "HTML"),
        }

        result = await self._bot.edit_message_text(**edit_kwargs)
        return TelegramMessage.from_telegram_message(result)

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        """Delete a Telegram message.

        Uses the deleteMessage API.

        Args:
            message: The message to delete (ID string or TelegramMessage).
            channel: The chat containing the message (required if message is str).
        """
        self._ensure_connected()

        chat_id, message_id = await self._resolve_message_id(message, channel)
        await self._bot.delete_message(chat_id=int(chat_id), message_id=int(message_id))

    async def forward_message(
        self,
        message: str | Message,
        to_channel: str | Channel,
        *,
        include_attribution: bool = True,
        prefix: str | None = None,
        **kwargs: Any,
    ) -> TelegramMessage:
        """Forward a message to another Telegram chat.

        Telegram has native forward support via the forwardMessage API.
        If include_attribution is False and source info is available,
        uses native forwarding. Otherwise sends a new message with attribution.

        Args:
            message: The message to forward (TelegramMessage object).
            to_channel: The destination chat.
            include_attribution: If True, include info about original source.
            prefix: Optional text to prepend.
            **kwargs: Additional options.

        Returns:
            The forwarded message.
        """
        self._ensure_connected()

        if isinstance(message, str):
            raise ValueError("forward_message requires a Message object, not just a message ID. Use fetch_messages() to get the full message first.")  # noqa: TRY004

        dest_chat_id = await self._resolve_channel_id(to_channel)

        # Try native Telegram forwarding if we have the source chat info
        if not prefix and isinstance(message, TelegramMessage) and message.chat_id:
            try:
                msg = await self._bot.forward_message(
                    chat_id=int(dest_chat_id),
                    from_chat_id=int(message.chat_id),
                    message_id=int(message.id),
                )
                result = TelegramMessage.from_telegram_message(msg)
                result.message_type = MessageType.FORWARD
                result.forwarded_from = message
                return result
            except Exception:  # noqa: BLE001, S110
                pass  # Fall back to manual forwarding

        # Manual forwarding with attribution
        content_parts = []
        if prefix:
            content_parts.append(prefix)
        if include_attribution:
            author_name = message.author.name if message.author else "Unknown"
            channel_name = message.channel.name if message.channel else "unknown chat"
            content_parts.append(f"<i>Forwarded from {channel_name} by {author_name}</i>\n")
        content_parts.append(message.content)

        forwarded_content = "".join(content_parts)
        result = cast(TelegramMessage, await self.send_message(dest_chat_id, forwarded_content))
        result.message_type = MessageType.FORWARD
        result.forwarded_from = message
        return result

    async def add_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Add a reaction to a message.

        Uses the setMessageReaction API (Telegram Bot API 7.0+).

        Args:
            message: The message to react to.
            emoji: The emoji to react with (Unicode emoji).
            channel: The chat containing the message.
        """
        self._ensure_connected()

        chat_id, message_id = await self._resolve_message_id(message, channel)

        from telegram import ReactionTypeEmoji

        await self._bot.set_message_reaction(
            chat_id=int(chat_id),
            message_id=int(message_id),
            reaction=[ReactionTypeEmoji(emoji=emoji)],
        )

    async def remove_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Remove a reaction from a message.

        Telegram's API sets the full reaction list, so removing means
        setting an empty list.

        Args:
            message: The message to remove reaction from.
            emoji: The emoji to remove (unused - clears all bot reactions).
            channel: The chat containing the message.
        """
        self._ensure_connected()

        chat_id, message_id = await self._resolve_message_id(message, channel)

        await self._bot.set_message_reaction(
            chat_id=int(chat_id),
            message_id=int(message_id),
            reaction=[],
        )

    def mention_user(self, user: User) -> str:
        """Format a user mention for Telegram.

        Args:
            user: The user to mention.

        Returns:
            Telegram user mention string.
        """
        if isinstance(user, TelegramUser):
            return _mention_user(user)
        if hasattr(user, "handle") and user.handle:
            return f"@{user.handle}"
        return f'<a href="tg://user?id={user.id}">{user.display_name}</a>'

    def mention_channel(self, channel: Channel) -> str:
        """Format a channel mention for Telegram.

        Args:
            channel: The channel to mention.

        Returns:
            Telegram channel mention string.
        """
        if isinstance(channel, TelegramChannel):
            return _mention_channel(channel)
        return f"#{channel.name}" if channel.name else f"#{channel.id}"

    async def get_bot_info(self) -> User | None:
        """Get information about the connected bot.

        Returns:
            The bot's User object.
        """
        self._ensure_connected()

        try:
            me = await self._bot.get_me()
            user = TelegramUser.from_telegram_user(me)
            self._bot_user_id = user.id
            self._bot_user_name = user.username or user.handle
            return user
        except Exception:  # noqa: BLE001, S110
            pass
        return None

    async def set_presence(
        self,
        status: str,
        status_text: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set bot presence.

        Note: Telegram bots don't have traditional presence/status.
        This is a no-op for API compatibility.

        Args:
            status: Status string (ignored).
            status_text: Status text (ignored).
        """
        # Telegram bots don't support presence changes

    async def get_presence(self, user: str | User) -> Presence | None:
        """Get a user's presence.

        Note: Telegram bots have very limited access to user presence.
        Returns None as presence is not reliably available.

        Args:
            user: The user to check.

        Returns:
            None (Telegram limitation).
        """
        return None

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Create a DM with a user.

        In Telegram, DMs are just private chats identified by the user's ID.
        The bot must have been contacted by the user first.

        Args:
            users: List of users (only first is used for 1:1 DM).

        Returns:
            The chat ID (same as user ID for private chats).
        """
        if not users:
            return None

        user = users[0]
        user_id = str(user.id) if isinstance(user, User) else str(user)
        return user_id

    async def discover_chats(
        self,
        timeout: float = 5.0,
    ) -> list[TelegramChannel]:
        """Discover chats by consuming recent getUpdates.

        Useful for finding chat IDs / usernames when you know the bot
        has received messages in specific groups or channels.

        Args:
            timeout: Seconds to wait for updates (default 5).

        Returns:
            List of unique TelegramChannel objects found.
        """
        self._ensure_connected()

        seen: dict[str, TelegramChannel] = {}
        try:
            updates = await self._bot.get_updates(offset=0, timeout=int(timeout))
            for update in updates:
                chat = None
                if update.message:
                    chat = update.message.chat
                elif update.channel_post:
                    chat = update.channel_post.chat
                elif getattr(update, "my_chat_member", None):
                    chat = update.my_chat_member.chat
                if chat and str(chat.id) not in seen:
                    channel = TelegramChannel.from_telegram_chat(chat)
                    self.channels.add(channel)
                    seen[str(chat.id)] = channel
        except Exception as e:  # noqa: BLE001
            _log.warning("Error discovering chats: %s", e)

        return list(seen.values())

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncIterator[TelegramMessage]:
        """Stream incoming messages in real-time using polling.

        Uses Telegram's getUpdates long-polling to receive messages.

        Args:
            channel: Optional chat to filter messages by.
            skip_own: If True, skip messages sent by the bot itself.
            skip_history: If True, skip old messages.

        Yields:
            TelegramMessage: Each message as it arrives.
        """
        async with aclosing(self.stream_events(channel=channel, skip_own=skip_own, skip_history=skip_history)) as events:
            async for event in events:
                if isinstance(event, TelegramMessage):
                    yield event

    async def stream_events(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncGenerator[TelegramMessage | ReactionEvent, None]:
        """Stream messages and reactions in real-time using polling.

        Telegram sends reaction updates in group chats only when the bot is an
        administrator. Anonymous reactions, made on behalf of a chat, have no user.

        Args:
            channel: Optional chat to filter events by.
            skip_own: If True, skip messages and reactions from the bot itself.
            skip_history: If True, skip old updates.

        Yields:
            TelegramMessage | ReactionEvent: Each event as it arrives.
        """
        self._ensure_connected()

        channel_id: str | None = None
        if channel is not None:
            channel_id = await self._resolve_channel_id(channel)

        async with self._updates(skip_history) as updates:
            while (update := await updates.get()) is not None:
                try:
                    events = self._update_events(update, channel_id, self._bot_user_id if skip_own else None)
                except Exception as e:  # noqa: BLE001
                    _log.warning("Error handling a Telegram update: %s", e)
                    continue
                for event in events:
                    yield event

    def _update_events(self, update: Any, channel_id: str | None, skip_user_id: str | None) -> list[TelegramMessage | ReactionEvent]:
        """Return the message or the reactions in an update, unless the filters leave them out."""
        if update.message_reaction is not None:
            reacted = update.message_reaction
            if skip_user_id and reacted.user and str(reacted.user.id) == skip_user_id:
                return []
            if channel_id and str(reacted.chat.id) != channel_id:
                return []
            return [*_telegram_reaction_events(reacted)]

        msg = update.message
        if msg is None:
            return []
        if skip_user_id and msg.from_user and str(msg.from_user.id) == skip_user_id:
            return []
        if channel_id and str(msg.chat.id) != channel_id:
            return []

        message = TelegramMessage.from_telegram_message(msg)
        # The Bot API cannot look up users by username, so remember the
        # authors seen and resolve @username mentions against them.
        if message.author is not None:
            self.users.add(message.author)
        message.resolve_username_mentions(lambda handle: self.users.get_by_handle(handle))
        return [message]

    @asynccontextmanager
    async def _updates(self, skip_history: bool) -> AsyncGenerator["asyncio.Queue[Any]"]:
        """Give a queue of the bot's updates for the length of the block; None on it means the updates have ended.

        Telegram gives a bot's updates to one caller at a time, so the event
        and interaction streams share one poller: the first one starts it and
        the last one to leave stops it. ``skip_history`` applies when the
        poller starts.
        """
        queue: asyncio.Queue[Any] = asyncio.Queue()
        if self._update_queues is None:
            self._update_queues = []
        self._update_queues.append(queue)
        if self._update_task is None:
            self._update_task = asyncio.create_task(self._poll_updates(skip_history))
        try:
            yield queue
        finally:
            self._update_queues.remove(queue)
            if not self._update_queues and self._update_task is not None:
                task, self._update_task = self._update_task, None
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _poll_updates(self, skip_history: bool) -> None:
        """Poll Telegram for updates and put each on the queue of each stream."""
        offset = 0
        # First call with offset=-1 to skip old updates if skip_history
        if skip_history:
            try:
                updates = await self._bot.get_updates(offset=-1, timeout=0)
                if updates:
                    offset = updates[-1].update_id + 1
            except Exception:  # noqa: BLE001, S110
                pass
        try:
            while True:
                try:
                    updates = await self._bot.get_updates(
                        offset=offset,
                        timeout=30,
                        allowed_updates=["message", "message_reaction", "callback_query"],
                    )
                except Exception as e:  # noqa: BLE001
                    _log.warning("Error polling Telegram updates: %s", e)
                    await asyncio.sleep(1)
                    continue
                for update in updates:
                    offset = update.update_id + 1
                    for queue in self._update_queues:
                        queue.put_nowait(update)
        finally:
            self._update_task = None
            for queue in self._update_queues:
                queue.put_nowait(None)

    async def stream_interactions(
        self,
        channel: str | Channel | None = None,
    ) -> AsyncIterator[Interaction]:
        """Stream presses of inline keyboard buttons in real-time using polling.

        Each is an :class:`~chatom.base.Interaction` whose ``action_id`` is the
        button's callback data. Telegram shows a progress bar on a pressed
        button until its press is answered, so each one is answered here.

        Args:
            channel: Optional chat to filter interactions by.

        Yields:
            Interaction: Each interaction as it arrives.
        """
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel) if channel is not None else None

        async with self._updates(skip_history=True) as updates:
            while (update := await updates.get()) is not None:
                pressed = update.callback_query
                if pressed is None:
                    continue
                try:
                    await self._bot.answer_callback_query(pressed.id)
                except Exception as e:  # noqa: BLE001
                    _log.warning("Could not answer a Telegram button press: %s", e)
                chat_id = str(pressed.message.chat.id) if pressed.message else ""
                if channel_id and chat_id != channel_id:
                    continue
                yield Interaction(
                    id=str(pressed.id),
                    type=InteractionType.BUTTON,
                    action_id=pressed.data or "",
                    user=TelegramUser(id=str(pressed.from_user.id), name=pressed.from_user.full_name or ""),
                    channel=TelegramChannel(id=chat_id, name=pressed.message.chat.title or "") if chat_id else None,
                    message_id=str(pressed.message.message_id) if pressed.message else "",
                    backend="telegram",
                )
