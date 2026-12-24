"""Discord backend implementation for chatom.

This module provides the Discord backend using the discord.py library.
"""

import asyncio
import importlib
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import UTC, datetime
from logging import getLogger
from typing import Any, ClassVar

from pydantic import Field

from ..backend import BackendBase
from ..base import (
    DISCORD_CAPABILITIES,
    Attachment,
    AttachmentType,
    Avatar,
    BackendCapabilities,
    Channel,
    ChannelType,
    Embed,
    Emoji,
    Image,
    Interaction,
    InteractionType,
    Message,
    MessageReference,
    MessageType,
    Organization,
    Presence,
    PresenceStatus,
    ReactionEvent,
    ReactionEventType,
    User,
)
from ..format.embed import FormattedEmbed
from ..format.variant import Format
from .channel import DiscordChannel, DiscordChannelType
from .config import DiscordConfig
from .guild import DiscordGuild
from .mention import mention_channel as _mention_channel, mention_user as _mention_user
from .message import DiscordMessage, mention_texts_in
from .presence import DiscordPresence
from .user import DiscordUser

__all__ = ("DiscordBackend",)

_log = getLogger(__name__)


def _discord_reply(msg: Any, channel: DiscordChannel) -> tuple[MessageReference | None, DiscordMessage | None]:
    """Return a message's reply reference and, when Discord resolved it, the replied-to message."""
    ref = msg.reference
    if ref is None or not ref.message_id:
        return None, None
    replied = ref.resolved
    reply_to = None
    if _discord is not None and isinstance(replied, _discord.Message):
        reply_to = DiscordMessage(id=str(replied.id), content=replied.content, author=DiscordUser(id=str(replied.author.id)), channel=channel)
    return MessageReference(message_id=str(ref.message_id), channel_id=str(ref.channel_id)), reply_to


def _discord_reaction_event(payload: Any) -> ReactionEvent:
    """Convert a discord.py ``RawReactionActionEvent`` into a ReactionEvent."""
    emoji = payload.emoji
    custom = emoji.id is not None
    author_id = getattr(payload, "message_author_id", None)
    return ReactionEvent(
        message=DiscordMessage(
            id=str(payload.message_id),
            channel=DiscordChannel(id=str(payload.channel_id)),
            author=DiscordUser(id=str(author_id)) if author_id else None,
            guild=Organization(id=str(payload.guild_id)) if payload.guild_id else None,
        ),
        user=DiscordUser(id=str(payload.user_id)),
        emoji=Emoji(
            name=emoji.name or "",
            id=str(emoji.id) if custom else "",
            unicode="" if custom else emoji.name or "",
            is_custom=custom,
            url=str(emoji.url) if custom else "",
        ),
        event_type=ReactionEventType.ADDED if payload.event_type == "REACTION_ADD" else ReactionEventType.REMOVED,
        timestamp=datetime.now(UTC),
        backend="discord",
    )


def _discord_attachments(msg: Any) -> list[Attachment]:
    """Extract chatom attachments from a discord.py Message.

    Discord attachment URLs are publicly downloadable (signed CDN links),
    so the base :meth:`BackendBase.download_attachment` works without an
    override.
    """
    attachments: list[Attachment] = []
    for att in getattr(msg, "attachments", None) or []:
        content_type = getattr(att, "content_type", "") or ""
        att_type = Attachment.from_content_type(content_type) if content_type else AttachmentType.FILE
        if att_type == AttachmentType.IMAGE or content_type.startswith("image/"):
            attachments.append(
                Image(
                    id=str(att.id),
                    filename=getattr(att, "filename", "") or "",
                    url=getattr(att, "url", "") or "",
                    content_type=content_type,
                    size=getattr(att, "size", None),
                    width=getattr(att, "width", None),
                    height=getattr(att, "height", None),
                    alt_text=getattr(att, "description", "") or "",
                )
            )
        else:
            attachments.append(
                Attachment(
                    id=str(att.id),
                    filename=getattr(att, "filename", "") or "",
                    url=getattr(att, "url", "") or "",
                    content_type=content_type,
                    size=getattr(att, "size", None),
                    attachment_type=att_type,
                )
            )
    return attachments


def _discord_user(user: Any) -> DiscordUser:
    """Return a chatom user for a discord.py User or Member."""
    return DiscordUser(
        id=str(user.id),
        name=user.display_name,
        handle=user.name,
        avatar=Avatar(url=str(user.display_avatar.url)) if user.display_avatar else None,
        discriminator=user.discriminator or "0",
        global_name=user.global_name,
        is_bot=user.bot,
        is_system=user.system,
    )


def _mention_users(msg: Any) -> list[User]:
    """Return the users a discord.py message mentions."""
    return [
        DiscordUser(
            id=str(u.id),
            name=u.name,
            handle=str(u),
            is_bot=u.bot if hasattr(u, "bot") else False,
            discriminator=u.discriminator if hasattr(u, "discriminator") else "0",
        )
        for u in msg.mentions
    ]


# Try to import discord.py
try:
    _discord = importlib.import_module("discord")
    _discord_activity = importlib.import_module("discord.activity")

    HAS_DISCORD = True
except ImportError:
    HAS_DISCORD = False
    _discord = None
    _discord_activity = None

discord: Any = _discord

# Discord's component types for a button and for a menu of fixed choices
_DISCORD_INTERACTION_TYPES = {2: InteractionType.BUTTON, 3: InteractionType.SELECT}


def _discord_view(rows: list[dict[str, Any]]) -> Any:
    """Build the view discord.py sends from action rows as Discord's API takes them."""
    view = discord.ui.View(timeout=None)
    for index, row in enumerate(rows):
        for component in row.get("components", []):
            emoji = (component.get("emoji") or {}).get("name")
            if component["type"] == 2:
                item = discord.ui.Button(
                    style=discord.ButtonStyle(component.get("style", 1)),
                    label=component.get("label"),
                    disabled=component.get("disabled", False),
                    custom_id=component.get("custom_id"),
                    url=component.get("url"),
                    emoji=emoji,
                    row=index,
                )
            else:
                options = [
                    discord.SelectOption(
                        label=option["label"],
                        value=option["value"],
                        description=option.get("description"),
                        emoji=(option.get("emoji") or {}).get("name"),
                        default=option.get("default", False),
                    )
                    for option in component.get("options", [])
                ]
                item = discord.ui.Select(
                    custom_id=component["custom_id"],
                    placeholder=component.get("placeholder"),
                    min_values=component.get("min_values", 1),
                    max_values=component.get("max_values", 1),
                    disabled=component.get("disabled", False),
                    options=options,
                    row=index,
                )
            view.add_item(item)
    return view


DiscordStatus: Any = getattr(_discord, "Status", None)
Game: Any = getattr(_discord_activity, "Game", None)
Activity: Any = getattr(_discord_activity, "Activity", None)
ActivityType: Any = getattr(_discord_activity, "ActivityType", None)


def _status_to_discord(status: str) -> Any:
    """Convert status string to Discord Status enum."""
    if not HAS_DISCORD:
        return None
    status_map = {
        "online": DiscordStatus.online,
        "idle": DiscordStatus.idle,
        "dnd": DiscordStatus.dnd,
        "do_not_disturb": DiscordStatus.dnd,
        "invisible": DiscordStatus.invisible,
        "offline": DiscordStatus.offline,
    }
    return status_map.get(status.lower(), DiscordStatus.online)


def _discord_status_to_presence(status: Any) -> PresenceStatus:
    """Convert Discord Status to PresenceStatus."""
    if not HAS_DISCORD or status is None:
        return PresenceStatus.UNKNOWN
    status_map = {
        DiscordStatus.online: PresenceStatus.ONLINE,
        DiscordStatus.idle: PresenceStatus.IDLE,
        DiscordStatus.dnd: PresenceStatus.DND,
        DiscordStatus.invisible: PresenceStatus.INVISIBLE,
        DiscordStatus.offline: PresenceStatus.OFFLINE,
    }
    return status_map.get(status, PresenceStatus.UNKNOWN)


def _discord_channel_type_to_enum(channel_type: int) -> DiscordChannelType:
    """Convert Discord channel type int to DiscordChannelType enum."""
    type_map = {
        0: DiscordChannelType.GUILD_TEXT,
        1: DiscordChannelType.DM,
        2: DiscordChannelType.GUILD_VOICE,
        3: DiscordChannelType.GROUP_DM,
        4: DiscordChannelType.GUILD_CATEGORY,
        5: DiscordChannelType.GUILD_ANNOUNCEMENT,
        10: DiscordChannelType.ANNOUNCEMENT_THREAD,
        11: DiscordChannelType.PUBLIC_THREAD,
        12: DiscordChannelType.PRIVATE_THREAD,
        13: DiscordChannelType.GUILD_STAGE_VOICE,
        14: DiscordChannelType.GUILD_DIRECTORY,
        15: DiscordChannelType.GUILD_FORUM,
        16: DiscordChannelType.GUILD_MEDIA,
    }
    return type_map.get(channel_type, DiscordChannelType.GUILD_TEXT)


def _discord_channel_type_to_base(channel_type: DiscordChannelType) -> ChannelType:
    """Convert Discord channel type to generic ChannelType."""
    if channel_type == DiscordChannelType.DM:
        return ChannelType.DIRECT
    if channel_type == DiscordChannelType.GROUP_DM:
        return ChannelType.GROUP
    if channel_type in (
        DiscordChannelType.ANNOUNCEMENT_THREAD,
        DiscordChannelType.PUBLIC_THREAD,
        DiscordChannelType.PRIVATE_THREAD,
    ):
        return ChannelType.THREAD
    if channel_type == DiscordChannelType.GUILD_FORUM:
        return ChannelType.FORUM
    if channel_type == DiscordChannelType.GUILD_ANNOUNCEMENT:
        return ChannelType.ANNOUNCEMENT
    if channel_type == DiscordChannelType.GUILD_TEXT:
        return ChannelType.PUBLIC
    return ChannelType.UNKNOWN


def _discord_channel_from_api(channel: Any, guild: Any = None) -> DiscordChannel:
    """Create a DiscordChannel from a discord.py channel object."""
    discord_type = _discord_channel_type_to_enum(channel.type.value)
    channel_guild = guild or getattr(channel, "guild", None)
    return DiscordChannel(
        id=str(channel.id),
        name=getattr(channel, "name", "") or "DM",
        channel_type=_discord_channel_type_to_base(discord_type),
        guild=Organization(id=str(channel_guild.id)) if channel_guild else None,
        position=getattr(channel, "position", 0),
        nsfw=getattr(channel, "nsfw", False),
        slowmode_delay=getattr(channel, "slowmode_delay", 0),
        discord_type=discord_type,
    )


class DiscordBackend(BackendBase):
    """Discord backend implementation using discord.py.

    This provides the backend interface for Discord using the discord.py library.
    It supports all standard backend operations including messaging, presence,
    and reactions.

    Attributes:
        name: The backend identifier ('discord').
        display_name: Human-readable name.
        format: Discord uses its own markdown flavor.
        capabilities: Discord-specific capabilities.
        config: Discord-specific configuration.

    Example:
        >>> from chatom.discord import DiscordBackend, DiscordConfig
        >>> config = DiscordConfig(token="your-token")
        >>> backend = DiscordBackend(config=config)
        >>> await backend.connect()
        >>> user = await backend.fetch_user("123456789")
    """

    name: ClassVar[str] = "discord"
    display_name: ClassVar[str] = "Discord"
    format: ClassVar[Format] = Format.DISCORD_MARKDOWN
    mention_pattern: ClassVar[re.Pattern | None] = re.compile(r"<@!?(\d+)>")

    # Type classes for this backend (used by conversion module)
    user_class: ClassVar[type] = DiscordUser
    channel_class: ClassVar[type] = DiscordChannel
    presence_class: ClassVar[type] = DiscordPresence
    guild_class: ClassVar[type] = DiscordGuild

    capabilities: BackendCapabilities | None = DISCORD_CAPABILITIES
    config: DiscordConfig = Field(default_factory=DiscordConfig)

    # Discord.py client instance
    _client: Any = None
    # The gateway connection, which the event and interaction streams share
    _gateway_task: Any = None
    _gateway_users: int = 0

    # Cached bot info (set during connect or on first get_bot_info call)
    _bot_user_id: str | None = None
    _bot_user_name: str | None = None

    @property
    def bot_user_id(self) -> str | None:
        """Get the bot's user ID (cached from connect/get_bot_info)."""
        return self._bot_user_id

    @property
    def bot_user_name(self) -> str | None:
        """Get the bot's username (cached from connect/get_bot_info)."""
        return self._bot_user_name

    class Config:
        """Pydantic config."""

        arbitrary_types_allowed = True

    def _get_intents(self) -> Any:
        """Build Discord Intents from config."""
        if not HAS_DISCORD:
            return None

        intents = discord.Intents.default()
        for intent_name in self.config.intents:
            if hasattr(intents, intent_name):
                setattr(intents, intent_name, True)
        return intents

    async def connect(self) -> None:
        """Connect to Discord using the configured bot token.

        This creates a Discord client and logs in using the bot token.
        Note that for full event handling, you may need to run the client
        with client.start() instead.

        Raises:
            RuntimeError: If discord.py is not installed or token is missing.
        """
        if not HAS_DISCORD:
            raise RuntimeError("discord.py is not installed. Install with: pip install discord.py")

        if not self.config.has_token:
            raise RuntimeError("Discord bot token is required")

        # Create client with configured intents
        intents = self._get_intents()
        self._client = discord.Client(intents=intents)

        # Login to Discord (this validates the token)
        await self._client.login(self.config.bot_token_str)
        self.connected = True

    async def disconnect(self) -> None:
        """Disconnect from Discord."""
        if self._client is not None:
            await self._client.close()
            self._client = None
        self.connected = False

    async def is_channel_member(self, channel: str | Channel, user: str | User) -> bool:
        """Return whether a user can view a channel.

        Fetches the one member and checks their view permission, so it does not
        need the privileged server members intent.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")
        channel_id = int(await self._resolve_channel_id(channel))
        user_id = int(user.id if isinstance(user, User) else user)
        native = await self._client.fetch_channel(channel_id)
        guild_id = getattr(getattr(native, "guild", None), "id", None)
        if guild_id is None:
            recipients = getattr(native, "recipients", None) or [getattr(native, "recipient", None)]
            return any(recipient is not None and recipient.id == user_id for recipient in recipients)
        guild = self._client.get_guild(guild_id) or await self._client.fetch_guild(guild_id)
        native = guild.get_channel(channel_id) or await guild.fetch_channel(channel_id)
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return False
        return native.permissions_for(member).view_channel

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        """Fetch the members who can view a channel, or a DM's recipients and the bot.

        Pages through the server's members over REST, which needs the Server
        Members intent switched on for the application but not requested on
        the gateway; discord.py's own fetch_members requires the latter.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")
        channel = await self.fetch_channel(identifier, id=id, name=name)
        if channel is None:
            return []
        channel_id = int(channel.id)
        native = await self._client.fetch_channel(channel_id)
        guild_id = getattr(getattr(native, "guild", None), "id", None)
        if guild_id is None:
            recipients = getattr(native, "recipients", None) or [getattr(native, "recipient", None)]
            return [_discord_user(user) for user in [*recipients, self._client.user] if user is not None]
        guild = self._client.get_guild(guild_id) or await self._client.fetch_guild(guild_id)
        native = guild.get_channel(channel_id) or await guild.fetch_channel(channel_id)
        members: list[User] = []
        after = None
        while True:
            page = await self._client.http.get_members(guild_id, 1000, after)
            for data in page:
                member = discord.Member(data=data, guild=guild, state=guild._state)
                if native.permissions_for(member).view_channel:
                    members.append(_discord_user(member))
            if len(page) < 1000:
                return members
            after = int(page[-1]["user"]["id"])

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> User | None:
        """Fetch a user from Discord.

        Accepts flexible inputs:
        - User ID as positional arg or id=
        - User object (returns as-is or refreshes)
        - name= to search by display name (limited)
        - handle= to search by username (limited)

        Note: Discord API has limited user search capabilities.
        ID-based lookup is most reliable.

        Args:
            identifier: A User object or user ID string.
            id: User ID.
            name: Display name to search for.
            email: Email (not supported by Discord).
            handle: Username to search for.

        Returns:
            The user if found, None otherwise.
        """
        # Handle User object input
        if isinstance(identifier, DiscordUser):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier)

        # Check cache first for ID lookup
        if id:
            cached = self.users.get_by_id(id)
            if cached:
                return cached

        if self._client is None:
            return None

        # ID-based lookup
        if id:
            try:
                user_id = int(id)
                discord_user = await self._client.fetch_user(user_id)
                if discord_user:
                    user = _discord_user(discord_user)
                    self.users.add(user)
                    return user
            except (discord.NotFound, discord.HTTPException, ValueError):
                pass

        # Name/handle search: the cache, then the members of each guild the bot is in
        if name or handle:
            for cached_user in self.users.all():
                if isinstance(cached_user, DiscordUser):
                    if name and cached_user.name.lower() == name.lower():
                        return cached_user
                    if handle and cached_user.handle.lower() == handle.lower():
                        return cached_user
            return await self._search_members(name=name, handle=handle)

        return None

    async def _search_members(self, *, name: str | None, handle: str | None) -> DiscordUser | None:
        """Find a guild member whose username is `handle` or whose display or global name is `name`, ignoring case.

        Discord searches members by username or nickname prefix, so only an exact match counts.
        """
        query = handle or name or ""
        for guild in self._client.guilds:
            try:
                members = await guild.query_members(query=query, limit=100)
            except (TimeoutError, discord.HTTPException, discord.ClientException):
                _log.debug("Searching members of %s failed", guild, exc_info=True)
                continue
            for member in members:
                names = {member.display_name.lower(), (member.global_name or "").lower()}
                if (handle and member.name.lower() == handle.lower()) or (name and name.lower() in names):
                    user = _discord_user(member)
                    self.users.add(user)
                    return user
        return None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Channel | None:
        """Fetch a channel from Discord.

        Accepts flexible inputs:
        - Channel ID as positional arg or id=
        - Channel object (returns as-is or refreshes)
        - name= to search by channel name (requires guild context)

        Note: Discord requires channel ID for direct lookup. A name lookup
        searches the channels of ``config.guild_id``.

        Args:
            identifier: A Channel object or channel ID string.
            id: Channel ID.
            name: Channel name to search for in the configured guild.

        Returns:
            The channel if found, None otherwise.
        """
        # Handle Channel object input
        if isinstance(identifier, DiscordChannel):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier)

        # Check cache first for ID lookup
        if id:
            cached = self.channels.get_by_id(id)
            if cached:
                return cached

        if self._client is None:
            return None

        # ID-based lookup
        if id:
            try:
                channel_id = int(id)
                discord_channel = await self._client.fetch_channel(channel_id)
                if discord_channel:
                    channel = DiscordChannel(
                        id=str(discord_channel.id),
                        name=getattr(discord_channel, "name", "DM"),
                        topic=getattr(discord_channel, "topic", "") or "",
                        guild=Organization(id=str(discord_channel.guild.id)) if hasattr(discord_channel, "guild") and discord_channel.guild else None,
                        position=getattr(discord_channel, "position", 0),
                        nsfw=getattr(discord_channel, "nsfw", False),
                        slowmode_delay=getattr(discord_channel, "slowmode_delay", 0),
                        discord_type=_discord_channel_type_to_enum(discord_channel.type.value),
                    )
                    self.channels.add(channel)
                    return channel
            except (discord.NotFound, discord.HTTPException, ValueError):
                pass

        if name:
            return await self.fetch_channel_by_name(name)

        return None

    async def list_channels(self) -> list[Channel]:
        """List the text channels the bot can view in its servers. Discord does not list DMs."""
        if self._client is None:
            raise ConnectionError("Not connected to Discord. Call connect() first.")
        channels = []
        for guild in self._client.guilds:
            for native in guild.text_channels:
                if native.permissions_for(guild.me).view_channel:
                    channel = _discord_channel_from_api(native, guild)
                    self.channels.add(channel)
                    channels.append(channel)
        return channels

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch messages from a Discord channel, newest-first.

        Args:
            channel: The channel to fetch messages from (ID string or Channel object).
            limit: Maximum number of messages to return.
            before: Upper bound — message id, Message, or datetime.
            after: Lower bound — message id, Message, or datetime.

        Returns:
            List of messages, ordered newest-to-oldest.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve channel ID
        channel_id = await self._resolve_channel_id(channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                return []

            # discord.py history() accepts datetimes directly, and snowflake
            # objects for message-id bounds. oldest_first=False keeps the
            # newest-to-oldest ordering even when an `after` bound is set.
            kwargs: dict[str, Any] = {"limit": limit, "oldest_first": False}
            before_bound = self._discord_bound(before)
            after_bound = self._discord_bound(after)
            if before_bound is not None:
                kwargs["before"] = before_bound
            if after_bound is not None:
                kwargs["after"] = after_bound

            messages: list[Message] = []
            async for msg in discord_channel.history(**kwargs):
                mention_users = _mention_users(msg)
                message = DiscordMessage(
                    id=str(msg.id),
                    content=msg.content,
                    created_at=msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC),
                    author=DiscordUser(id=str(msg.author.id)),
                    channel=DiscordChannel(id=str(msg.channel.id)),
                    guild=Organization(id=str(msg.guild.id)) if msg.guild else None,
                    mentions=mention_users,
                    mention_texts=mention_texts_in(msg.content, mention_users),
                    is_edited=msg.edited_at is not None,
                    attachments=_discord_attachments(msg),
                )
                messages.append(message)

            messages.sort(key=lambda m: m.created_at or datetime.min.replace(tzinfo=UTC), reverse=True)
            return messages[:limit]
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to fetch messages: {e}") from e

    @staticmethod
    def _discord_bound(value: str | Message | datetime | None) -> Any:
        """Coerce a range bound to a value ``history()`` accepts, or None."""
        if value is None:
            return None
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=UTC)
        message_id = value.id if isinstance(value, Message) else value
        return discord.Object(id=int(message_id))

    async def search_messages(
        self,
        query: str,
        channel: str | Channel | None = None,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[Message]:
        """Search for messages matching a query.

        Note: Discord's API doesn't have a direct message search endpoint for bots.
        This implementation fetches recent messages and filters locally.
        For production use with large channels, consider using Discord's
        user account search or a database-backed solution.

        Args:
            query: The search query string (case-insensitive substring match).
            channel: Channel to search in (required for Discord).
            limit: Maximum number of results.
            **kwargs: Additional options:
                      - from_user: Filter by author ID

        Returns:
            List of messages containing the query.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        if channel is None:
            raise ValueError("Discord search requires a channel parameter")

        # Resolve channel ID
        channel_id = await self._resolve_channel_id(channel)
        from_user = kwargs.get("from_user")
        query_lower = query.lower()

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                return []

            messages: list[Message] = []
            # Fetch more messages than limit to account for filtering
            fetch_limit = min(limit * 5, 500)

            async for msg in discord_channel.history(limit=fetch_limit):
                # Check if message matches query
                if query_lower not in msg.content.lower():
                    continue

                # Check user filter
                if from_user and str(msg.author.id) != from_user:
                    continue

                message = DiscordMessage(
                    id=str(msg.id),
                    content=msg.content,
                    created_at=msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC),
                    author=DiscordUser(id=str(msg.author.id)),
                    channel=DiscordChannel(id=str(msg.channel.id)),
                    guild=Organization(id=str(msg.guild.id)) if msg.guild else None,
                    is_edited=msg.edited_at is not None,
                    attachments=_discord_attachments(msg),
                )
                messages.append(message)

                if len(messages) >= limit:
                    break

            return messages
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to search messages: {e}") from e

    async def _send_message(
        self,
        channel: str | Channel,
        content: str,
        **kwargs: Any,
    ) -> Message:
        """Send a message to a Discord channel.

        Args:
            channel: The channel to send to (ID string or Channel object).
            content: The message content.
                        kwargs: Discord thread, reply, embed, file, and text-to-speech options.

        Returns:
            The sent message.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Thread overrides the channel: in Discord a thread IS a channel.
        thread_id = self._extract_thread_id(kwargs.pop("thread", None)) or kwargs.pop("thread_id", None)
        kwargs.pop("thread_id", None)
        target_channel_id = thread_id if thread_id is not None else await self._resolve_channel_id(channel)

        # reply_to → discord.MessageReference
        reply_to_id = self._extract_reply_to_id(kwargs.pop("reply_to", None))
        if thread_id is not None and reply_to_id == thread_id:
            # The thread's starter message lives in the parent channel, so it
            # cannot be referenced from inside the thread.
            reply_to_id = None

        try:
            if thread_id is not None:
                discord_channel = await self._fetch_or_start_thread(channel, thread_id)
            else:
                discord_channel = await self._client.fetch_channel(int(target_channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {target_channel_id} not found")
            target_channel_id = str(discord_channel.id)

            # Extract common kwargs
            embed = kwargs.get("embed")
            embeds = kwargs.get("embeds")
            file = kwargs.get("file")
            files = kwargs.get("files")
            tts = kwargs.get("tts", False)

            send_kwargs: dict[str, Any] = {"content": content, "tts": tts}
            if embed:
                send_kwargs["embed"] = embed
            if embeds:
                send_kwargs["embeds"] = [
                    discord.Embed.from_dict(FormattedEmbed(embed=item).to_discord_dict()) if isinstance(item, Embed) else item for item in embeds
                ]
            if file:
                send_kwargs["file"] = file
            if files:
                send_kwargs["files"] = files
            if kwargs.get("components"):
                send_kwargs["view"] = _discord_view(kwargs["components"])
            if reply_to_id is not None:
                send_kwargs["reference"] = discord.MessageReference(
                    message_id=int(reply_to_id),
                    channel_id=int(target_channel_id),
                )

            msg = await discord_channel.send(**send_kwargs)

            return DiscordMessage(
                id=str(msg.id),
                content=msg.content,
                created_at=msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC),
                author=DiscordUser(id=str(msg.author.id)),
                channel=DiscordChannel(id=str(msg.channel.id)),
                guild=Organization(id=str(msg.guild.id)) if msg.guild else None,
            )
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to send message: {e}") from e

    async def _fetch_or_start_thread(self, channel: str | Channel, thread_id: str) -> Any:
        """Return the thread channel ``thread_id``, starting it if it does not exist yet.

        A thread started from a message has the same ID as that message, so a
        message ID given as ``thread=`` opens a thread on that message in
        ``channel``. The thread is named after the message's first line.
        """
        try:
            return await self._client.fetch_channel(int(thread_id))
        except discord.NotFound:
            if not channel:
                raise
        parent = await self._client.fetch_channel(int(await self._resolve_channel_id(channel)))
        root = await parent.fetch_message(int(thread_id))
        name = (root.content or "").strip().split("\n")[0][:100] or "Thread"
        return await root.create_thread(name=name)

    async def read_thread(
        self,
        channel: str | Channel,
        thread_id: str,
        limit: int = 100,
    ) -> AsyncIterator[Message]:
        """Read messages from a thread, newest first like ``fetch_messages``.

        A Discord thread is a channel whose ID matches the message that
        started it, so ``thread_id`` may be either.
        """
        for message in await self.fetch_messages(thread_id, limit=limit):
            yield message

    async def create_thread(
        self,
        channel: str | Channel,
        message_id: str,
        name: str,
        **kwargs: Any,
    ) -> Channel:
        """Create a thread from a message.

        The thread has the same ID as the message it starts from.

        Args:
            channel: The channel containing the message (ID string or Channel object).
            message_id: The ID of the message to start the thread from.
            name: The thread name; Discord allows at most 100 characters.
            **kwargs: Passed to discord.py's ``Message.create_thread``, such as
                ``auto_archive_duration`` or ``reason``.

        Returns:
            The created thread as a Channel.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        channel_id = await self._resolve_channel_id(channel)
        try:
            parent = await self._client.fetch_channel(int(channel_id))
            root = await parent.fetch_message(int(message_id))
            thread = await root.create_thread(name=name[:100], **kwargs)
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to create thread: {e}") from e
        return _discord_channel_from_api(thread)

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
        """Upload a file to a Discord channel.

        Uses ``discord.File`` to send binary data directly.
        """
        import io

        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        channel_id = await self._resolve_channel_id(channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {channel_id} not found")

            file_obj = discord.File(fp=io.BytesIO(data), filename=filename)
            msg = await discord_channel.send(content=content or None, file=file_obj)

            return DiscordMessage(
                id=str(msg.id),
                content=msg.content or "",
                created_at=msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC),
                author=DiscordUser(id=str(msg.author.id)),
                channel=DiscordChannel(id=str(msg.channel.id)),
                guild=Organization(id=str(msg.guild.id)) if msg.guild else None,
            )
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to upload file: {e}") from e

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> Message:
        """Edit a Discord message.

        Args:
            message: The message to edit (ID string or Message object).
            content: The new content.
            channel: The channel containing the message (required if message is a string).
            **kwargs: Additional options.

        Returns:
            The edited message.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {channel_id} not found")

            msg = await discord_channel.fetch_message(int(message_id))
            edited_msg = await msg.edit(content=content, **kwargs)

            return DiscordMessage(
                id=str(edited_msg.id),
                content=edited_msg.content,
                created_at=edited_msg.created_at.replace(tzinfo=UTC) if edited_msg.created_at else datetime.now(UTC),
                author=DiscordUser(id=str(edited_msg.author.id)),
                channel=DiscordChannel(id=str(edited_msg.channel.id)),
                guild=Organization(id=str(edited_msg.guild.id)) if edited_msg.guild else None,
                is_edited=True,
            )
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to edit message: {e}") from e

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        """Delete a Discord message.

        Args:
            message: The message to delete (ID string or Message object).
            channel: The channel containing the message (required if message is a string).
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {channel_id} not found")

            msg = await discord_channel.fetch_message(int(message_id))
            await msg.delete()
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to delete message: {e}") from e

    async def forward_message(
        self,
        message: str | Message,
        to_channel: str | Channel,
        *,
        include_attribution: bool = True,
        prefix: str | None = None,
        **kwargs: Any,
    ) -> DiscordMessage:
        """Forward a message to another Discord channel.

        Discord doesn't have native forwarding, so this creates a new message
        with the original content and optional attribution using embeds.

        Args:
            message: The message to forward (DiscordMessage object or message ID).
            to_channel: The destination channel (ID string or Channel object).
            include_attribution: If True, include info about original source.
            prefix: Optional text to prepend to the forwarded message.
            **kwargs: Additional options (embed, reference, etc.).

        Returns:
            The forwarded message in the destination channel.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve the source message if it's just an ID
        if isinstance(message, str):
            raise ValueError("forward_message requires a Message object, not just a message ID. Use fetch_messages() to get the full message first.")  # noqa: TRY004

        # Resolve destination channel
        dest_channel_id = await self._resolve_channel_id(to_channel)

        try:
            discord_channel = await self._client.fetch_channel(int(dest_channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {dest_channel_id} not found")

            # Build the forwarded message content
            content_parts = []

            if prefix:
                content_parts.append(prefix)

            if include_attribution:
                # Add attribution info
                author_name = message.author.name if message.author else "Unknown"
                channel_name = message.channel.name if message.channel else "unknown channel"
                attribution = f"*Forwarded from #{channel_name} by {author_name}*\n"
                content_parts.append(attribution)

            # Add the original message content
            content_parts.append(message.content)

            forwarded_content = "".join(content_parts)

            # Send the forwarded message
            sent_msg = await discord_channel.send(content=forwarded_content, **kwargs)

            # Create the DiscordMessage result
            forwarded_msg = DiscordMessage(
                id=str(sent_msg.id),
                content=sent_msg.content,
                created_at=sent_msg.created_at.replace(tzinfo=UTC) if sent_msg.created_at else datetime.now(UTC),
                author=DiscordUser(id=str(sent_msg.author.id)),
                channel=DiscordChannel(id=str(sent_msg.channel.id)),
                guild=Organization(id=str(sent_msg.guild.id)) if sent_msg.guild else None,
                message_type=MessageType.FORWARD,
            )
            forwarded_msg.forwarded_from = message

            return forwarded_msg
        except (discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to forward message: {e}") from e

    async def set_presence(
        self,
        status: str,
        status_text: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set the bot's presence on Discord.

        Args:
            status: Presence status ('online', 'idle', 'dnd', 'invisible').
            status_text: Activity text (game name).
            **kwargs: Additional options:
                - activity_type: Type of activity ('playing', 'streaming', 'listening', 'watching', 'competing').
                - url: Streaming URL (for streaming activity).
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        if not HAS_DISCORD:
            raise RuntimeError("discord.py is not installed")

        discord_status = _status_to_discord(status)
        activity = None

        if status_text:
            activity_type = kwargs.get("activity_type", "playing")
            if activity_type == "streaming":
                url = kwargs.get("url", "https://twitch.tv/")
                activity = Activity(type=ActivityType.streaming, name=status_text, url=url)
            elif activity_type == "listening":
                activity = Activity(type=ActivityType.listening, name=status_text)
            elif activity_type == "watching":
                activity = Activity(type=ActivityType.watching, name=status_text)
            elif activity_type == "competing":
                activity = Activity(type=ActivityType.competing, name=status_text)
            else:  # playing
                activity = Game(name=status_text)

        # Check if websocket is connected (required for presence updates)
        if not hasattr(self._client, "ws") or self._client.ws is None:
            _log.warning("Cannot set presence: Discord gateway websocket not connected. Presence requires an active gateway connection.")
            return

        await self._client.change_presence(status=discord_status, activity=activity)

    async def get_presence(self, user: str | User) -> Presence | None:
        """Get a user's presence on Discord.

        Note: This requires the GUILD_PRESENCES intent and caching.
        The user must share a guild with the bot.

        Args:
            user_id: The user ID.

        Returns:
            The user's presence or None if not available.
        """
        user_id = str(user.id) if isinstance(user, User) else str(user)

        if self._client is None:
            return None

        try:
            # Try to find the member in cached guilds
            user_id_int = int(user_id)
            for guild in self._client.guilds:
                member = guild.get_member(user_id_int)
                if member is not None:
                    activities = []
                    for activity in member.activities:
                        activities.append(
                            {
                                "name": getattr(activity, "name", ""),
                                "type": str(getattr(activity, "type", "unknown")),
                            }
                        )

                    return DiscordPresence(
                        user=DiscordUser(id=user_id),
                        status=_discord_status_to_presence(member.status),
                        activities=activities,
                        desktop_status=_discord_status_to_presence(member.desktop_status)
                        if hasattr(member, "desktop_status")
                        else PresenceStatus.OFFLINE,
                        mobile_status=_discord_status_to_presence(member.mobile_status)
                        if hasattr(member, "mobile_status")
                        else PresenceStatus.OFFLINE,
                        web_status=_discord_status_to_presence(member.web_status) if hasattr(member, "web_status") else PresenceStatus.OFFLINE,
                    )
            return None
        except (ValueError, AttributeError):
            return None

    async def add_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Add a reaction to a message.

        Args:
            message: The message to react to (ID string or Message object).
            emoji: The emoji (unicode or custom format <:name:id>).
            channel: The channel containing the message (required if message is a string).
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {channel_id} not found")

            msg = await discord_channel.fetch_message(int(message_id))
            await msg.add_reaction(emoji)
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to add reaction: {e}") from e

    async def remove_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Remove a reaction from a message.

        Args:
            message: The message to remove reaction from (ID string or Message object).
            emoji: The emoji to remove.
            channel: The channel containing the message (required if message is a string).
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        try:
            discord_channel = await self._client.fetch_channel(int(channel_id))
            if discord_channel is None:
                raise RuntimeError(f"Channel {channel_id} not found")

            msg = await discord_channel.fetch_message(int(message_id))
            # Remove the bot's own reaction
            await msg.remove_reaction(emoji, self._client.user)
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to remove reaction: {e}") from e

    def mention_user(self, user: User) -> str:
        """Format a user mention for Discord.

        Args:
            user: The user to mention.

        Returns:
            Discord user mention format (<@user_id>).
        """
        if isinstance(user, DiscordUser):
            return _mention_user(user)
        return f"<@{user.id}>"

    def mention_channel(self, channel: Channel) -> str:
        """Format a channel mention for Discord.

        Args:
            channel: The channel to mention.

        Returns:
            Discord channel mention format (<#channel_id>).
        """
        if isinstance(channel, DiscordChannel):
            return _mention_channel(channel)
        return f"<#{channel.id}>"

    def mention_here(self) -> str:
        """Format an @here mention for Discord.

        Returns:
            Discord @here mention format.
        """
        return "@here"

    def mention_everyone(self) -> str:
        """Format an @everyone mention for Discord.

        Returns:
            Discord @everyone mention format.
        """
        return "@everyone"

    async def get_bot_info(self) -> User | None:
        """Get information about the connected bot user.

        Returns:
            The bot's User object, or None if not available.
        """
        if self._client is None:
            return None

        try:
            bot_user = self._client.user
            if bot_user:
                user = DiscordUser(
                    id=str(bot_user.id),
                    name=bot_user.display_name,
                    handle=bot_user.name,
                    avatar=Avatar(url=str(bot_user.display_avatar.url)) if bot_user.display_avatar else None,
                    discriminator=bot_user.discriminator or "0",
                    global_name=bot_user.global_name,
                    is_bot=bot_user.bot,
                    is_system=bot_user.system,
                )
                # Cache bot info
                self._bot_user_id = user.id
                self._bot_user_name = user.name or user.handle
                return user
        except Exception:  # noqa: BLE001, S110
            pass

        return None

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Create a DM channel with a user.

        Note: Discord only supports 1:1 DMs from bots, so only the first
        user in the list is used.

        Args:
            users: List of users to create a DM with. Only first user is used.

        Returns:
            The DM channel ID, or None if creation failed.
        """
        if not users:
            return None

        user = users[0]
        user_id = str(user.id) if isinstance(user, User) else str(user)

        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        try:
            discord_user = await self._client.fetch_user(int(user_id))
            if discord_user:
                dm_channel = await discord_user.create_dm()
                return str(dm_channel.id)
        except (discord.NotFound, discord.HTTPException, ValueError) as e:
            raise RuntimeError(f"Failed to create DM: {e}") from e

        return None

    async def create_channel(
        self,
        name: str,
        description: str = "",
        public: bool = True,
        guild_id: str | None = None,
        **kwargs: Any,
    ) -> str | None:
        """Create a new guild text channel.

        Note: This requires the bot to have MANAGE_CHANNELS permission
        in the target guild.

        Args:
            name: The channel name.
            description: Optional channel topic/description.
            public: If False, creates a private channel (not implemented yet).
            guild_id: The guild ID to create the channel in.
                     If not provided, uses config.guild_id.
            **kwargs: Additional options:
                - category_id: Category ID to put the channel under.

        Returns:
            The channel ID of the created channel, or None if failed.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        # Resolve guild ID
        target_guild_id = guild_id or self.config.guild_id
        if not target_guild_id:
            raise RuntimeError("Guild ID required for channel creation. Set guild_id in config or pass as argument.")

        try:
            guild = await self._client.fetch_guild(int(target_guild_id))
            if guild is None:
                raise RuntimeError(f"Guild {target_guild_id} not found")

            # Create the channel
            category_id = kwargs.get("category_id")
            category = None
            if category_id:
                category = await self._client.fetch_channel(int(category_id))

            channel = await guild.create_text_channel(
                name=name,
                topic=description if description else None,
                category=category,
            )

            return str(channel.id)
        except (discord.NotFound, discord.HTTPException, discord.Forbidden, ValueError) as e:
            raise RuntimeError(f"Failed to create channel: {e}") from e

    async def fetch_channel_by_name(
        self,
        name: str,
        guild_id: str | None = None,
    ) -> Channel | None:
        """Fetch a channel by name from a guild.

        This method searches through the guild's channels to find one
        matching the given name.

        Args:
            name: The channel name to search for (case-insensitive).
            guild_id: The guild ID to search in.
                     If not provided, uses config.guild_id.

        Returns:
            The channel if found, None otherwise.
        """
        if self._client is None:
            return None

        # Check cache first
        for cached_channel in self.channels.all():
            if isinstance(cached_channel, DiscordChannel) and cached_channel.name.lower() == name.lower():
                return cached_channel

        # Search the given or configured guild, else every guild the bot is in
        target_guild_id = guild_id or self.config.guild_id
        try:
            if target_guild_id:
                guilds = [await self._client.fetch_guild(int(target_guild_id))]
            else:
                guilds = [guild async for guild in self._client.fetch_guilds()]
            for guild in guilds:
                for discord_channel in await guild.fetch_channels():
                    if hasattr(discord_channel, "name") and discord_channel.name.lower() == name.lower():
                        channel = DiscordChannel(
                            id=str(discord_channel.id),
                            name=getattr(discord_channel, "name", ""),
                            topic=getattr(discord_channel, "topic", "") or "",
                            guild=Organization(id=str(guild.id)),
                            position=getattr(discord_channel, "position", 0),
                            nsfw=getattr(discord_channel, "nsfw", False),
                            slowmode_delay=getattr(discord_channel, "slowmode_delay", 0),
                            discord_type=_discord_channel_type_to_enum(discord_channel.type.value),
                        )
                        self.channels.add(channel)
                        return channel
        except (discord.NotFound, discord.HTTPException, ValueError):
            pass

        return None

    async def fetch_user_by_name(
        self,
        name: str,
        guild_id: str | None = None,
    ) -> User | None:
        """Fetch a user by username from a guild.

        This method searches through the guild's members to find one
        matching the given username or display name.

        Args:
            name: The username or display name to search for (case-insensitive).
            guild_id: The guild ID to search in.
                     If not provided, uses config.guild_id.

        Returns:
            The user if found, None otherwise.
        """
        if self._client is None:
            return None

        # Check cache first
        for cached_user in self.users.all():
            if isinstance(cached_user, DiscordUser):
                if cached_user.name.lower() == name.lower():
                    return cached_user
                if cached_user.handle.lower() == name.lower():
                    return cached_user
                # Handle username#discriminator format
                if "#" in name and cached_user.full_username.lower() == name.lower():
                    return cached_user

        # Resolve guild ID
        target_guild_id = guild_id or self.config.guild_id
        if not target_guild_id:
            return None

        try:
            guild = await self._client.fetch_guild(int(target_guild_id))
            if guild is None:
                return None

            # Search for member - need to search through members
            # For now, check the name without discriminator
            search_name = name.split("#")[0] if "#" in name else name

            # Try to use query_members first (works via gateway, may not need GUILD_MEMBERS intent)
            try:
                members = await guild.query_members(query=search_name, limit=10)
                for member in members:
                    member_name = member.name.lower()
                    member_display = member.display_name.lower()
                    search_lower = search_name.lower()

                    if member_name == search_lower or member_display == search_lower:
                        user = DiscordUser(
                            id=str(member.id),
                            name=member.display_name,
                            handle=member.name,
                            avatar=Avatar(url=str(member.display_avatar.url)) if member.display_avatar else None,
                            discriminator=member.discriminator or "0",
                            global_name=member.global_name,
                            is_bot=member.bot,
                            is_system=member.system,
                        )
                        self.users.add(user)
                        return user
            except (discord.HTTPException, discord.Forbidden):
                pass

            # Fall back to fetch_members if query didn't work
            # This requires GUILD_MEMBERS intent
            try:
                async for member in guild.fetch_members(limit=1000):
                    member_name = member.name.lower()
                    member_display = member.display_name.lower()
                    search_lower = search_name.lower()

                    if member_name == search_lower or member_display == search_lower:
                        user = DiscordUser(
                            id=str(member.id),
                            name=member.display_name,
                            handle=member.name,
                            avatar=Avatar(url=str(member.display_avatar.url)) if member.display_avatar else None,
                            discriminator=member.discriminator or "0",
                            global_name=member.global_name,
                            is_bot=member.bot,
                            is_system=member.system,
                        )
                        self.users.add(user)
                        return user
            except (discord.HTTPException, discord.Forbidden):
                # fetch_members requires GUILD_MEMBERS privileged intent
                pass

        except (discord.NotFound, discord.HTTPException, ValueError):
            pass

        return None

    # Organization/Guild methods

    async def fetch_organization(
        self,
        identifier: str | Organization | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Organization | None:
        """Fetch a guild (organization) from Discord.

        Args:
            identifier: A DiscordGuild object or guild ID string.
            id: Guild ID (alternative to positional identifier).
            name: Guild name to search for (case-insensitive).

        Returns:
            The guild if found, None otherwise.
        """
        # Handle Organization object input
        if isinstance(identifier, DiscordGuild):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier)

        if self._client is None:
            return None

        # ID-based lookup
        if id:
            try:
                guild_id = int(id)
                discord_guild = await self._client.fetch_guild(guild_id)
                if discord_guild:
                    return DiscordGuild.from_discord_guild(discord_guild)
            except (discord.NotFound, discord.HTTPException, ValueError):
                pass

        # Name-based lookup
        if name:
            if self._client is None:
                return None

            # Need to be connected to the gateway to access guilds
            if not self._client.is_ready():
                # Start the client connection in the background
                connect_task = asyncio.create_task(self._client.connect())
                # Wait for the client to be ready
                for _ in range(30):  # Wait up to 30 seconds
                    await asyncio.sleep(1)
                    if self._client.is_ready():
                        break
                else:
                    # Clean up if we didn't connect
                    connect_task.cancel()
                    try:
                        await connect_task
                    except asyncio.CancelledError:
                        pass
                    return None

            # Search through guilds
            for guild in self._client.guilds:
                if guild.name.lower() == name.lower():
                    return DiscordGuild.from_discord_guild(guild)

        return None

    async def list_organizations(self) -> list[Organization]:
        """List all guilds the bot has access to.

        Returns:
            List of guilds.
        """
        if self._client is None:
            return []

        # Need to be connected to the gateway to access guilds
        if not self._client.is_ready():
            # Start the client connection in the background
            connect_task = asyncio.create_task(self._client.connect())
            # Wait for the client to be ready
            for _ in range(30):  # Wait up to 30 seconds
                await asyncio.sleep(1)
                if self._client.is_ready():
                    break
            else:
                # Clean up if we didn't connect
                connect_task.cancel()
                try:
                    await connect_task
                except asyncio.CancelledError:
                    pass
                return []

        return [DiscordGuild.from_discord_guild(guild) for guild in self._client.guilds]

    # Aliases for Discord terminology
    async def fetch_guild(
        self,
        identifier: str | Organization | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Organization | None:
        """Fetch a guild from Discord.

        This is an alias for fetch_organization using Discord terminology.
        """
        return await self.fetch_organization(identifier, id=id, name=name)

    async def list_guilds(self) -> list[Organization]:
        """List all guilds the bot has access to.

        This is an alias for list_organizations using Discord terminology.
        """
        return await self.list_organizations()

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncIterator[DiscordMessage]:
        """Stream incoming messages in real-time using Discord gateway.

        This creates a connection to the Discord gateway and yields
        messages as they arrive. Requires the bot to be in a guild
        and have MESSAGE_CONTENT intent enabled.

        Args:
            channel: Optional channel to filter messages (ID string or Channel object).
            skip_own: If True (default), skip messages sent by the bot itself.
            skip_history: If True (default), skip messages that existed before
                         the stream started. Only yields new messages.

        Yields:
            DiscordMessage: Each message as it arrives.
        """
        async with aclosing(self.stream_events(channel=channel, skip_own=skip_own, skip_history=skip_history)) as events:
            async for event in events:
                if isinstance(event, DiscordMessage):
                    yield event

    async def stream_events(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncGenerator[DiscordMessage | ReactionEvent, None]:
        """Stream messages and reactions in real-time using Discord gateway.

        Reactions need the ``guild_reactions`` and ``dm_reactions`` intents,
        which ``discord.Intents.default()`` enables.

        Args:
            channel: Optional channel to filter events (ID string or Channel object).
            skip_own: If True (default), skip messages and reactions from the bot itself.
            skip_history: If True (default), skip messages that existed before
                         the stream started. Reaction events are always live.

        Yields:
            DiscordMessage | ReactionEvent: Each event as it arrives.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")

        if not HAS_DISCORD:
            raise RuntimeError("discord.py is not installed")

        # Resolve channel ID if provided
        channel_id: str | None = None
        if channel is not None:
            channel_id = await self._resolve_channel_id(channel)

        # Get bot info for filtering
        bot_user_id = str(self._client.user.id) if self._client.user else None

        # Track when the stream started for skip_history
        stream_start_time = datetime.now(UTC)

        # Create a queue for messages
        message_queue: asyncio.Queue[DiscordMessage | ReactionEvent] = asyncio.Queue()
        stop_event = asyncio.Event()

        # Store the original on_message handler if any
        original_handler = getattr(self._client, "_original_on_message", None)

        async def on_message(msg: Any) -> None:
            """Handle incoming messages."""
            try:
                _log.debug(
                    "stream_messages on_message: id=%s, channel=%s, author=%s, content=%s...",
                    msg.id,
                    msg.channel.id,
                    msg.author,
                    (msg.content[:50] if msg.content else "empty"),
                )
                # Skip bot's own messages
                if skip_own and bot_user_id and str(msg.author.id) == bot_user_id:
                    _log.debug("stream_messages on_message: Skipping own message")
                    return

                # Filter by channel if specified
                if channel_id and str(msg.channel.id) != channel_id:
                    _log.debug("stream_messages on_message: Skipping channel mismatch: msg.channel.id=%s, filter=%s", msg.channel.id, channel_id)
                    return

                # Skip messages from before the stream started
                if skip_history:
                    msg_time = msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC)
                    if msg_time < stream_start_time:
                        _log.debug("stream_messages on_message: Skipping old message: %s < %s", msg_time, stream_start_time)
                        return

                _log.debug("stream_messages on_message: Creating DiscordMessage and queueing...")

                mention_users = _mention_users(msg)

                # Create DiscordMessage
                channel = _discord_channel_from_api(msg.channel, msg.guild)
                is_dm = channel.discord_type in (DiscordChannelType.DM, DiscordChannelType.GROUP_DM)
                reference, reply_to = _discord_reply(msg, channel)
                discord_msg = DiscordMessage(
                    id=str(msg.id),
                    content=msg.content,
                    created_at=msg.created_at.replace(tzinfo=UTC) if msg.created_at else datetime.now(UTC),
                    author=DiscordUser(id=str(msg.author.id)),
                    channel=channel,
                    reference=reference,
                    reply_to=reply_to,
                    guild=Organization(id=str(msg.guild.id)) if msg.guild else None,
                    mentions=mention_users,
                    mention_texts=mention_texts_in(msg.content, mention_users),
                    mention_everyone=msg.mention_everyone,
                    mention_roles=[str(r.id) for r in msg.role_mentions] if msg.role_mentions else [],
                    attachments=_discord_attachments(msg),
                    metadata={
                        "channel_id": channel.id,
                        "channel_type": channel.channel_type.value,
                        "discord_type": channel.discord_type.value,
                        "is_dm": is_dm,
                    },
                )

                await message_queue.put(discord_msg)
                _log.debug("stream_messages on_message: Queued message, queue size now: %d", message_queue.qsize())

            except Exception as e:  # noqa: BLE001
                # Log errors for debugging
                _log.warning("stream_messages on_message exception: %s", e)

        async def on_raw_reaction(payload: Any) -> None:
            if skip_own and bot_user_id and str(payload.user_id) == bot_user_id:
                return
            if channel_id and str(payload.channel_id) != channel_id:
                return
            await message_queue.put(_discord_reaction_event(payload))

        async def on_raw_reaction_add(payload: Any) -> None:
            await on_raw_reaction(payload)

        async def on_raw_reaction_remove(payload: Any) -> None:
            await on_raw_reaction(payload)

        # Register the message and reaction handlers
        self._client.event(on_message)
        self._client.event(on_raw_reaction_add)
        self._client.event(on_raw_reaction_remove)
        self._client._original_on_message = original_handler
        _log.debug("stream_messages: Registered on_message handler, channel_id filter=%s", channel_id)

        async with self._gateway():
            _log.debug("stream_messages: Client ready, starting message loop")
            try:
                while not stop_event.is_set():
                    try:
                        # Wait for messages with a timeout to allow checking stop_event
                        event = await asyncio.wait_for(message_queue.get(), timeout=1.0)
                        _log.debug("stream_events: Yielding %s", type(event).__name__)
                        yield event
                    except TimeoutError:
                        continue
            finally:
                stop_event.set()

    @asynccontextmanager
    async def _gateway(self) -> AsyncGenerator[None]:
        """Keep the client connected to the gateway for the length of the block.

        The event and interaction streams share the connection: the first one
        to need it connects, unless the client is connected already, and the
        last one to leave closes the connection it opened.
        """
        if not self._gateway_users and not self._client.is_ready():
            # Start the client in the background to connect to gateway
            self._gateway_task = asyncio.create_task(self._client.connect())
            for _ in range(30):  # Wait up to 30 seconds
                await asyncio.sleep(1)
                if self._client.is_ready():
                    break
            else:
                task, self._gateway_task = self._gateway_task, None
                task.cancel()
                raise RuntimeError("Discord client failed to connect to gateway")
        self._gateway_users += 1
        try:
            yield
        finally:
            self._gateway_users -= 1
            if not self._gateway_users and self._gateway_task is not None:
                task, self._gateway_task = self._gateway_task, None
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def stream_interactions(
        self,
        channel: str | Channel | None = None,
    ) -> AsyncIterator[Interaction]:
        """Stream presses of buttons and choices from menus in real-time.

        Each is an :class:`~chatom.base.Interaction` whose ``action_id`` is the
        component's ``custom_id``. Discord shows a failure unless an
        interaction is answered within three seconds, so each one is
        acknowledged here without changing the message.

        Args:
            channel: Optional channel to filter interactions (ID string or Channel object).

        Yields:
            Interaction: Each interaction as it arrives.
        """
        if self._client is None:
            raise RuntimeError("Not connected to Discord")
        if not HAS_DISCORD:
            raise RuntimeError("discord.py is not installed")

        channel_id = await self._resolve_channel_id(channel) if channel is not None else None
        queue: asyncio.Queue[Interaction] = asyncio.Queue()

        async def on_interaction(interaction: Any) -> None:
            if interaction.type != discord.InteractionType.component:
                return
            if not interaction.response.is_done():
                # The view the buttons were sent in may acknowledge it first
                with suppress(discord.HTTPException, discord.InteractionResponded):
                    await interaction.response.defer()
            if channel_id and str(interaction.channel_id) != channel_id:
                return
            data = interaction.data or {}
            await queue.put(
                Interaction(
                    id=str(interaction.id),
                    type=_DISCORD_INTERACTION_TYPES.get(data.get("component_type"), InteractionType.OTHER),
                    action_id=data.get("custom_id", ""),
                    values=list(data.get("values") or []),
                    user=DiscordUser(id=str(interaction.user.id), name=interaction.user.name or "") if interaction.user else None,
                    channel=DiscordChannel(id=str(interaction.channel_id), name=getattr(interaction.channel, "name", None) or ""),
                    message_id=str(interaction.message.id) if interaction.message else "",
                    response_token=interaction.token,
                    created_at=interaction.created_at,
                    backend="discord",
                )
            )

        self._client.event(on_interaction)
        async with self._gateway():
            while True:
                yield await queue.get()
