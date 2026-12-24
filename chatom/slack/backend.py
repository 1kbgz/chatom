"""Slack backend implementation for chatom."""

import asyncio
import re
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import UTC, datetime
from logging import getLogger
from typing import Any, ClassVar

from pydantic import Field

from ..backend import BackendBase
from ..base import (
    SLACK_CAPABILITIES,
    Attachment,
    AttachmentType,
    BackendCapabilities,
    Channel,
    Embed,
    Emoji,
    Image,
    Interaction,
    InteractionType,
    Message,
    MessageType,
    Organization,
    PresenceStatus,
    ReactionEvent,
    ReactionEventType,
    Thread,
    User,
)
from ..format.embed import FormattedEmbed
from ..format.variant import Format
from .channel import SlackChannel
from .config import SlackConfig
from .mention import mention_channel as _mention_channel, mention_user as _mention_user
from .message import SlackMessage, unescape_slack
from .presence import SlackPresence, SlackPresenceStatus
from .user import SlackUser

__all__ = ("SlackBackend",)

_log = getLogger(__name__)


def _slack_reaction_event(event: dict, channel_id: str | None, skip_user_id: str | None, since_ts: float | None) -> ReactionEvent | None:
    """Convert a ``reaction_added``/``reaction_removed`` event, or None if filtered out.

    Reactions on files rather than messages are dropped.
    """
    item = event.get("item") or {}
    if item.get("type") != "message":
        return None
    user_id = event.get("user") or ""
    if skip_user_id and user_id == skip_user_id:
        return None
    if channel_id and item.get("channel") != channel_id:
        return None
    event_ts = event.get("event_ts")
    if since_ts is not None and event_ts and float(event_ts) < since_ts:
        return None
    item_user = event.get("item_user")
    return ReactionEvent(
        message=SlackMessage(
            id=item.get("ts", ""),
            channel=SlackChannel(id=item.get("channel", "")),
            author=SlackUser(id=item_user) if item_user else None,
        ),
        user=SlackUser(id=user_id) if user_id else None,
        emoji=Emoji(name=event.get("reaction", "")),
        event_type=ReactionEventType.ADDED if event.get("type") == "reaction_added" else ReactionEventType.REMOVED,
        timestamp=datetime.fromtimestamp(float(event_ts), tz=UTC) if event_ts else None,
        backend="slack",
    )


def _slack_link(attachment: Attachment) -> dict[str, Any]:
    """Return a chatom attachment as a Slack attachment that links to its file, showing it if it is an image."""
    name = attachment.filename or attachment.url
    link: dict[str, Any] = {"fallback": name, "title": name, "title_link": attachment.url}
    if attachment.attachment_type == AttachmentType.IMAGE:
        link["image_url"] = attachment.url
    return link


def _slack_interactions(payload: dict, channel_id: str | None) -> list[Interaction]:
    """Return the interactions in a Slack ``block_actions`` payload, one for each action in it."""
    if payload.get("type") != "block_actions":
        return []
    container = payload.get("container") or {}
    event_channel_id = (payload.get("channel") or {}).get("id") or container.get("channel_id") or ""
    if channel_id and event_channel_id != channel_id:
        return []
    user = payload.get("user") or {}
    interactions = []
    for action in payload.get("actions") or []:
        kind = action.get("type", "")
        selected = [action["selected_option"]] if action.get("selected_option") else action.get("selected_options") or []
        values = [option["value"] for option in selected] or ([action["value"]] if action.get("value") is not None else [])
        action_ts = action.get("action_ts")
        interactions.append(
            Interaction(
                id=action_ts or "",
                type=InteractionType.BUTTON if kind == "button" else InteractionType.SELECT if kind.endswith("select") else InteractionType.OTHER,
                action_id=action.get("action_id", ""),
                values=values,
                user=SlackUser(id=user.get("id", ""), name=user.get("name") or user.get("username") or ""),
                channel=SlackChannel(id=event_channel_id),
                message_id=container.get("message_ts") or (payload.get("message") or {}).get("ts") or "",
                response_token=payload.get("response_url") or "",
                created_at=datetime.fromtimestamp(float(action_ts), tz=UTC) if action_ts else None,
                raw=payload,
                backend="slack",
            )
        )
    return interactions


def _slack_attachments(files: list[dict]) -> list[Attachment]:
    """Convert Slack file objects into chatom attachments.

    Slack file URLs (``url_private``) require an ``Authorization: Bearer``
    header with the bot token, so :meth:`SlackBackend.download_attachment`
    overrides the base download to add it.
    """
    attachments: list[Attachment] = []
    for f in files or []:
        if not isinstance(f, dict):
            continue
        mimetype = f.get("mimetype", "") or ""
        # Prefer the direct-download URL when present.
        url = f.get("url_private_download") or f.get("url_private") or f.get("permalink") or ""
        att_type = Attachment.from_content_type(mimetype) if mimetype else AttachmentType.FILE
        file_id = f.get("id", "") or ""
        filename = f.get("name", "") or f.get("title", "") or "file"
        size = f.get("size")
        if att_type == AttachmentType.IMAGE or mimetype.startswith("image/"):
            attachments.append(
                Image(
                    id=file_id,
                    filename=filename,
                    url=url,
                    content_type=mimetype,
                    size=size,
                    width=f.get("original_w"),
                    height=f.get("original_h"),
                    thumbnail_url=f.get("thumb_360", "") or "",
                )
            )
        else:
            attachments.append(
                Attachment(
                    id=file_id,
                    filename=filename,
                    url=url,
                    content_type=mimetype,
                    size=size,
                    attachment_type=att_type,
                )
            )
    return attachments


class SlackBackend(BackendBase):
    """Slack backend implementation.

    This provides the backend interface for Slack using the
    slack_sdk library for API calls.

    Attributes:
        name: The backend identifier ('slack').
        display_name: Human-readable name.
        format: Slack uses its own mrkdwn format.
        capabilities: Slack-specific capabilities.
        config: Slack-specific configuration.

    Example:
        >>> config = SlackConfig(bot_token="xoxb-your-token")
        >>> backend = SlackBackend(config=config)
        >>> await backend.connect()
        >>> messages = await backend.fetch_messages("C123456")
    """

    name: ClassVar[str] = "slack"
    display_name: ClassVar[str] = "Slack"
    format: ClassVar[Format] = Format.SLACK_MARKDOWN
    mention_pattern: ClassVar[re.Pattern | None] = re.compile(r"<@(U[A-Z0-9]+)>")

    # Type classes for this backend (used by conversion module)
    user_class: ClassVar[type] = SlackUser
    channel_class: ClassVar[type] = SlackChannel
    presence_class: ClassVar[type] = SlackPresence

    capabilities: BackendCapabilities | None = SLACK_CAPABILITIES
    config: SlackConfig = Field(default_factory=SlackConfig)

    # Internal client (set during connect)
    _client: Any = None
    _async_client: Any = None

    # The one Socket Mode connection, which the event and interaction streams share
    _socket_client: Any = None
    _socket_task: Any = None
    _socket_listeners: Any = None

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
        arbitrary_types_allowed = True

    async def connect(self) -> None:
        """Connect to Slack using the configured credentials.

        Initializes the Slack WebClient with the bot token from config.

        Raises:
            ImportError: If slack_sdk is not installed.
            SlackApiError: If authentication fails.
        """
        try:
            from slack_sdk.web.async_client import AsyncWebClient
        except ImportError:
            raise ImportError("slack_sdk is required for Slack backend. Install with: pip install slack_sdk")

        token = self.config.bot_token_str
        if not token:
            raise ValueError("bot_token is required in SlackConfig")

        self._async_client = AsyncWebClient(token=token)

        # Verify the connection by calling auth.test
        response = await self._async_client.auth_test()
        if response.get("ok"):
            self.connected = True
            # Cache bot info from auth.test response
            self._bot_user_id = response.get("user_id")
            self._bot_user_name = response.get("user")
        else:
            raise ConnectionError(f"Slack auth failed: {response.get('error')}")

    async def disconnect(self) -> None:
        """Disconnect from Slack."""
        self._async_client = None
        self._client = None
        self.connected = False

    def _ensure_connected(self) -> None:
        """Ensure the client is connected."""
        if not self.connected or self._async_client is None:
            raise ConnectionError("Not connected to Slack. Call connect() first.")

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> SlackUser | None:
        """Fetch a user from Slack.

        Accepts flexible inputs:
        - User ID as positional arg or id=
        - SlackUser object (returns as-is or refreshes)
        - name= to search by display name or real name
        - email= to search by email address
        - handle= to search by username

        Args:
            identifier: A SlackUser object or user ID string.
            id: User ID.
            name: Display name or real name to search for.
            email: Email address to search for.
            handle: Username to search for.

        Returns:
            The user if found, None otherwise.
        """
        self._ensure_connected()

        # Handle User object input
        if isinstance(identifier, SlackUser):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            # It's a User-like object
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier) if isinstance(identifier, str) else str(identifier.id)

        # Check cache first for ID lookup
        if id:
            cached = self.users.get_by_id(id)
            if cached:
                return cached if isinstance(cached, SlackUser) else None

        # If we have an ID, fetch directly
        if id:
            return await self._fetch_user_by_id(id)

        # Search by email using users.lookupByEmail
        if email:
            try:
                response = await self._async_client.users_lookupByEmail(email=email)
                if response.get("ok"):
                    user_data = response.get("user", {})
                    return await self._fetch_user_by_id(user_data.get("id"))
            except Exception:  # noqa: BLE001, S110
                pass

        # Search by name or handle requires listing users
        if name or handle:
            try:
                cursor = None
                while True:
                    response = await self._async_client.users_list(limit=200, cursor=cursor)
                    if not response.get("ok"):
                        break

                    for user_data in response.get("members", []):
                        user_name = user_data.get("name", "")
                        profile = user_data.get("profile", {})
                        display_name = profile.get("display_name", "")
                        real_name = profile.get("real_name", "")

                        # Match handle (username)
                        if handle and user_name.lower() == handle.lower():
                            return await self._fetch_user_by_id(user_data.get("id"))

                        # Match name (display_name or real_name)
                        if name:  # noqa: SIM102
                            if display_name.lower() == name.lower() or real_name.lower() == name.lower() or user_name.lower() == name.lower():
                                return await self._fetch_user_by_id(user_data.get("id"))

                    # Pagination
                    cursor = response.get("response_metadata", {}).get("next_cursor")
                    if not cursor:
                        break
            except Exception:  # noqa: BLE001, S110
                pass

        return None

    async def _fetch_user_by_id(self, user_id: str) -> SlackUser | None:
        """Fetch a user by ID from the Slack API."""
        try:
            response = await self._async_client.users_info(user=user_id)
            if response.get("ok"):
                user_data = response.get("user", {})
                profile = user_data.get("profile", {})
                user = SlackUser(
                    id=user_data.get("id", user_id),
                    name=user_data.get("name", ""),
                    handle=user_data.get("name", ""),
                    email=profile.get("email", ""),
                    real_name=profile.get("real_name", ""),
                    display_name=profile.get("display_name", ""),
                    team_id=user_data.get("team_id", ""),
                    is_admin=user_data.get("is_admin", False),
                    is_owner=user_data.get("is_owner", False),
                    is_bot=user_data.get("is_bot", False),
                    tz=user_data.get("tz", ""),
                    tz_offset=user_data.get("tz_offset", 0),
                    status_text=profile.get("status_text", ""),
                    status_emoji=profile.get("status_emoji", ""),
                )
                self.users.add(user)
                return user
        except Exception:  # noqa: BLE001, S110
            pass
        return None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> SlackChannel | None:
        """Fetch a channel from Slack.

        Accepts flexible inputs:
        - Channel ID as positional arg or id=
        - SlackChannel object (returns as-is or refreshes)
        - name= to search by channel name

        Args:
            identifier: A SlackChannel object or channel ID string.
            id: Channel ID.
            name: Channel name to search for.

        Returns:
            The channel if found, None otherwise.
        """
        self._ensure_connected()

        # Handle Channel object input
        if isinstance(identifier, SlackChannel):
            return identifier
        if hasattr(identifier, "id") and identifier is not None:
            # It's a Channel-like object
            id = str(identifier.id)

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier) if isinstance(identifier, str) else str(identifier.id)

        # Check cache first for ID lookup
        if id:
            cached = self.channels.get_by_id(id)
            if cached:
                return cached if isinstance(cached, SlackChannel) else None

        # If we have an ID, fetch directly
        if id:
            return await self._fetch_channel_by_id(id)

        # Search by name requires listing conversations
        if name:
            try:
                cursor = None
                while True:
                    response = await self._async_client.conversations_list(
                        types="public_channel,private_channel",
                        limit=200,
                        cursor=cursor,
                    )
                    if not response.get("ok"):
                        _log.warning(f"conversations_list failed: {response.get('error')}")
                        break

                    for channel_data in response.get("channels", []):
                        if channel_data.get("name", "").lower() == name.lower():
                            return await self._fetch_channel_by_id(channel_data.get("id"))

                    # Pagination
                    cursor = response.get("response_metadata", {}).get("next_cursor")
                    if not cursor:
                        break
            except Exception as e:  # noqa: BLE001
                _log.warning(f"Error listing channels: {e}")

        return None

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        """Fetch members of a Slack conversation with conversations.members.

        Needs the ``channels:read``, ``groups:read``, ``im:read`` or ``mpim:read``
        scope for the conversation's type. Members not in the user cache are
        returned with only their ID.
        """
        self._ensure_connected()
        channel = await self.fetch_channel(identifier, id=id, name=name)
        if channel is None:
            return []
        member_ids: list[str] = []
        cursor = None
        while True:
            response = await self._async_client.conversations_members(channel=channel.id, limit=200, cursor=cursor)
            member_ids.extend(response.get("members", []))
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break
        return [self.users.get_by_id(member_id) or SlackUser(id=member_id, name="") for member_id in member_ids]

    async def list_channels(self) -> list[Channel]:
        """List the conversations the bot is in: channels, private channels, group DMs, and DMs, leaving out archived ones."""
        channels = []
        cursor = None
        while True:
            response = await self._async_client.users_conversations(
                types="public_channel,private_channel,mpim,im", exclude_archived=True, limit=200, cursor=cursor
            )
            if not response.get("ok"):
                raise RuntimeError(f"users.conversations failed: {response.get('error')}")
            for data in response.get("channels", []):
                channel = SlackChannel(
                    id=data.get("id", ""),
                    name=data.get("name", ""),
                    topic=data.get("topic", {}).get("value", ""),
                    is_channel=data.get("is_channel", False),
                    is_group=data.get("is_group", False),
                    is_im=data.get("is_im", False),
                    is_mpim=data.get("is_mpim", False),
                    is_private=data.get("is_private", False),
                    num_members=data.get("num_members"),
                )
                self.channels.add(channel)
                channels.append(channel)
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                return channels

    async def _fetch_channel_by_id(self, channel_id: str) -> SlackChannel | None:
        """Fetch a channel by ID from the Slack API."""
        try:
            response = await self._async_client.conversations_info(channel=channel_id)
            if response.get("ok"):
                channel_data = response.get("channel", {})
                # Creator is a user ID string - create incomplete User object
                creator_id = channel_data.get("creator")
                creator = SlackUser(id=creator_id, name="") if creator_id else None
                channel = SlackChannel(
                    id=channel_data.get("id", channel_id),
                    name=channel_data.get("name", ""),
                    topic=channel_data.get("topic", {}).get("value", ""),
                    is_channel=channel_data.get("is_channel", False),
                    is_group=channel_data.get("is_group", False),
                    is_im=channel_data.get("is_im", False),
                    is_mpim=channel_data.get("is_mpim", False),
                    is_private=channel_data.get("is_private", False),
                    is_shared=channel_data.get("is_shared", False),
                    is_ext_shared=channel_data.get("is_ext_shared", False),
                    is_org_shared=channel_data.get("is_org_shared", False),
                    creator=creator,
                    purpose=channel_data.get("purpose", {}).get("value", ""),
                    num_members=channel_data.get("num_members"),
                )
                self.channels.add(channel)
                return channel
        except Exception as e:  # noqa: BLE001
            _log.warning(f"Error fetching channel {channel_id}: {e}")
        return None

    def _parse_slack_message(self, msg_data: dict, channel_id: str) -> SlackMessage:
        """Parse a Slack API message into a SlackMessage object."""
        ts = msg_data.get("ts", "")
        # Convert Slack timestamp to datetime
        try:
            timestamp = float(ts.split(".")[0]) if ts else 0
            created_at = datetime.fromtimestamp(timestamp) if timestamp else None  # noqa: DTZ006
        except (ValueError, TypeError):
            created_at = None

        # Get user ID - this is a string, not a User object
        user_id = msg_data.get("user")
        bot_id = msg_data.get("bot_id")
        is_bot = bot_id is not None
        # Use user_id if available, otherwise use bot_id as the id
        author_id = user_id or bot_id or ""

        # Create author with bot info if available
        author = None
        if author_id:
            author = SlackUser(
                id=author_id,
                name="",
                is_bot=is_bot,
            )

        # Create thread object only if thread_ts exists
        thread_id = msg_data.get("thread_ts")
        thread = Thread(id=thread_id) if thread_id else None

        return SlackMessage(
            id=ts,
            content=unescape_slack(msg_data.get("text", "")),
            channel=SlackChannel(id=channel_id) if channel_id else None,
            author=author,
            is_bot=is_bot,
            organization=Organization(id=str(msg_data.get("team"))) if msg_data.get("team") else None,
            created_at=created_at,
            blocks=msg_data.get("blocks", []),
            thread=thread,
            reply_count=msg_data.get("reply_count", 0),
            files=msg_data.get("files", []) or [],
            attachments=_slack_attachments(msg_data.get("files", []) or []),
        )

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch messages from a Slack channel, newest-first.

        Uses the conversations.history API with ``oldest``/``latest`` bounds,
        paging via cursor to cover the full range up to ``limit``.

        Args:
            channel: The channel to fetch messages from (ID string or Channel object).
            limit: Maximum number of messages to return.
            before: Upper bound — Slack ts, Message, or datetime (``latest``).
            after: Lower bound — Slack ts, Message, or datetime (``oldest``).

        Returns:
            List of messages, ordered newest-to-oldest.
        """
        self._ensure_connected()

        # Resolve channel ID
        channel_id = await self._resolve_channel_id(channel)

        latest = self._to_slack_ts(before)
        oldest = self._to_slack_ts(after)

        messages: list[Message] = []
        cursor: str | None = None
        while len(messages) < limit:
            kwargs: dict = {"channel": channel_id, "limit": min(limit - len(messages), 1000)}
            if latest:
                kwargs["latest"] = latest
            if oldest:
                kwargs["oldest"] = oldest
            if cursor:
                kwargs["cursor"] = cursor

            response = await self._async_client.conversations_history(**kwargs)
            if not response.get("ok"):
                raise RuntimeError(f"Failed to fetch messages: {response.get('error')}")

            for msg_data in response.get("messages", []):
                messages.append(self._parse_slack_message(msg_data, channel_id))

            cursor = (response.get("response_metadata") or {}).get("next_cursor")
            if not response.get("has_more") or not cursor:
                break

        # Slack returns newest-first within and across cursor pages.
        return messages[:limit]

    async def fetch_replied_message(self, message: Message) -> Message | None:
        """Return the root of the thread that a thread reply is in.

        Slack sends a thread reply without its root, so this reads the root with
        ``conversations.replies``, which needs the conversation's history scope.
        """
        if message.reply_to is not None or not message.thread_id or message.thread_id == message.id:
            return message.reply_to
        async for root in self.read_thread(message.channel_id, message.thread_id, limit=1):
            return root
        return None

    async def read_thread(
        self,
        channel: str | Channel,
        thread_id: str,
        limit: int = 100,
    ) -> AsyncIterator[Message]:
        """Yield a thread's parent message and its replies, oldest first, with conversations.replies.

        Needs the history scope for the conversation's type, such as ``channels:history``.
        """
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel)
        count = 0
        cursor: str | None = None
        while count < limit:
            kwargs: dict = {"channel": channel_id, "ts": thread_id, "limit": min(limit - count, 1000)}
            if cursor:
                kwargs["cursor"] = cursor
            response = await self._async_client.conversations_replies(**kwargs)
            if not response.get("ok"):
                raise RuntimeError(f"Failed to read thread: {response.get('error')}")
            for msg_data in response.get("messages", [])[: limit - count]:
                count += 1
                yield self._parse_slack_message(msg_data, channel_id)
            cursor = (response.get("response_metadata") or {}).get("next_cursor")
            if not response.get("has_more") or not cursor:
                return

    @staticmethod
    def _to_slack_ts(value: str | Message | datetime | None) -> str | None:
        """Coerce a range bound to a Slack ``ts`` string, or None."""
        if value is None:
            return None
        if isinstance(value, datetime):
            dt = value if value.tzinfo else value.replace(tzinfo=UTC)
            return f"{dt.timestamp():.6f}"
        if isinstance(value, SlackMessage):
            return value.id
        return str(value)

    async def search_messages(
        self,
        query: str,
        channel: str | Channel | None = None,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[Message]:
        """Search for messages matching a query.

        Uses the search.messages API. Requires search:read scope.

        Args:
            query: The search query string. Supports Slack search modifiers
                   like "from:@user", "in:#channel", "has:link", etc.
            channel: Optional channel to limit search to (ID string or Channel object).
            limit: Maximum number of results (1-100).
            **kwargs: Additional options:
                      - sort: "score" or "timestamp" (default: "score")
                      - sort_dir: "asc" or "desc" (default: "desc")

        Returns:
            List of messages matching the query.

        Example:
            >>> results = await backend.search_messages("important")
            >>> results = await backend.search_messages("from:@john has:file")
        """
        self._ensure_connected()

        # Build search query with channel filter if provided
        search_query = query
        if channel:
            channel_id = await self._resolve_channel_id(channel)
            # Fetch channel name for search query
            channel_obj = await self.fetch_channel(id=channel_id)
            if channel_obj and channel_obj.name:
                search_query = f"in:#{channel_obj.name} {query}"
            else:
                search_query = f"in:{channel_id} {query}"

        sort = kwargs.pop("sort", "score")
        sort_dir = kwargs.pop("sort_dir", "desc")

        response = await self._async_client.search_messages(
            query=search_query,
            count=min(limit, 100),
            sort=sort,
            sort_dir=sort_dir,
        )

        if not response.get("ok"):
            raise RuntimeError(f"Failed to search messages: {response.get('error')}")

        messages = []
        matches = response.get("messages", {}).get("matches", [])
        for match in matches:
            channel_id = match.get("channel", {}).get("id", "")
            messages.append(self._parse_slack_message(match, channel_id))

        return messages

    async def _send_message(
        self,
        channel: str | Channel,
        content: str,
        **kwargs: Any,
    ) -> SlackMessage:
        """Send a message to a Slack channel.

        Uses the chat.postMessage API.

        Args:
            channel: The channel to send to (ID string or Channel object).
            content: The message content.
                        kwargs: Slack thread, reply, block, attachment, and unfurl options.

        Returns:
            The sent message.
        """
        self._ensure_connected()

        # Resolve channel ID
        channel_id = await self._resolve_channel_id(channel)

        # Translate standardized thread/reply_to kwargs to thread_ts
        if "thread_ts" not in kwargs:
            thread_ts = self._extract_thread_id(kwargs.pop("thread", None)) or self._extract_reply_to_id(kwargs.pop("reply_to", None))
            if thread_ts is None and "thread_id" in kwargs:
                thread_ts = kwargs.pop("thread_id")
            if thread_ts is not None:
                kwargs["thread_ts"] = thread_ts
        else:
            # thread_ts wins, drop higher-level kwargs
            kwargs.pop("thread", None)
            kwargs.pop("reply_to", None)
            kwargs.pop("thread_id", None)

        # A chatom attachment is a link to a file. Slack takes it as an attachment that links to the file.
        if kwargs.get("attachments"):
            kwargs["attachments"] = [_slack_link(item) if isinstance(item, Attachment) else item for item in kwargs["attachments"]]

        # Slack shows an embed as an attachment, with the embed's color on its edge
        embeds = kwargs.pop("embeds", None)
        if embeds:
            converted = [FormattedEmbed(embed=embed).to_slack_attachment() if isinstance(embed, Embed) else embed for embed in embeds]
            kwargs["attachments"] = [*(kwargs.get("attachments") or []), *converted]

        response = await self._async_client.chat_postMessage(
            channel=channel_id,
            text=content,
            **kwargs,
        )

        if not response.get("ok"):
            raise RuntimeError(f"Failed to send message: {response.get('error')}")

        msg_data = response.get("message", {})
        msg_data["ts"] = response.get("ts", msg_data.get("ts", ""))
        return self._parse_slack_message(msg_data, channel_id)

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
        """Upload a file to a Slack channel.

        Uses the ``files_upload_v2`` API (Slack SDK >=3.19).
        """
        self._ensure_connected()

        channel_id = await self._resolve_channel_id(channel)

        upload_kwargs: dict[str, Any] = {
            "channel": channel_id,
            "content": data,
            "filename": filename,
        }
        if title:
            upload_kwargs["title"] = title
        if content:
            upload_kwargs["initial_comment"] = content

        response = await self._async_client.files_upload_v2(**upload_kwargs)

        if not response.get("ok"):
            raise RuntimeError(f"Failed to upload file: {response.get('error')}")

        # Return a minimal message — Slack file uploads don't always
        # return a message payload in the same shape as chat.postMessage
        return SlackMessage(
            id=response.get("file", {}).get("id", ""),
            content=content,
            channel=SlackChannel(id=channel_id),
            backend="slack",
        )

    async def download_attachment(
        self,
        attachment: Any,
        *,
        message: Message | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        """Download a Slack attachment's bytes.

        Slack ``url_private`` links require the bot token as a bearer
        token; this override supplies it.  Falls back to ``files.info`` to
        resolve the private URL when the attachment only carries a file ID.
        """
        if max_bytes is not None and max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")

        if attachment.data is not None:
            return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

        token = self.config.bot_token_str
        headers = {"Authorization": f"Bearer {token}"} if token else None

        url = (getattr(attachment, "url", "") or "").strip()
        if not url and getattr(attachment, "id", ""):
            self._ensure_connected()
            info = await self._async_client.files_info(file=attachment.id)
            if info.get("ok"):
                f = info.get("file", {})
                url = f.get("url_private_download") or f.get("url_private") or ""

        if url:
            return await self._download_url(url, headers=headers, max_bytes=max_bytes)

        return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> SlackMessage:
        """Edit a Slack message.

        Uses the chat.update API.

        Args:
            message: The message to edit (ts string or SlackMessage object).
            content: The new content.
            channel: The channel containing the message (required if message is a string).
            **kwargs: Additional options.

        Returns:
            The edited message.
        """
        self._ensure_connected()

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        response = await self._async_client.chat_update(
            channel=channel_id,
            ts=message_id,
            text=content,
            **kwargs,
        )

        if not response.get("ok"):
            raise RuntimeError(f"Failed to edit message: {response.get('error')}")

        msg_data = response.get("message", {})
        msg_data["ts"] = response.get("ts", msg_data.get("ts", message_id))
        return self._parse_slack_message(msg_data, channel_id)

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        """Delete a Slack message.

        Uses the chat.delete API.

        Args:
            message: The message to delete (ts string or SlackMessage object).
            channel: The channel containing the message (required if message is a string).
        """
        self._ensure_connected()

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        response = await self._async_client.chat_delete(
            channel=channel_id,
            ts=message_id,
        )

        if not response.get("ok"):
            raise RuntimeError(f"Failed to delete message: {response.get('error')}")

    async def forward_message(
        self,
        message: Message,
        to_channel: str | Channel,
        *,
        include_attribution: bool = True,
        prefix: str | None = None,
        **kwargs: Any,
    ) -> SlackMessage:
        """Forward a message to another Slack channel.

        Slack doesn't have native forwarding, so this creates a new message
        with the original content and optional attribution.

        Args:
            message: The message to forward (SlackMessage object or message ts).
            to_channel: The destination channel (ID string or Channel object).
            include_attribution: If True, include info about original source.
            prefix: Optional text to prepend to the forwarded message.
            **kwargs: Additional options (thread_id, blocks, etc.).

        Returns:
            The forwarded message in the destination channel.
        """
        self._ensure_connected()

        # Resolve the source message if it's just an ID
        if isinstance(message, str):
            raise ValueError(  # noqa: TRY004
                "forward_message requires a SlackMessage object, not just a message ID. Use fetch_messages() to get the full message first."
            )

        # Resolve destination channel
        dest_channel_id = await self._resolve_channel_id(to_channel)

        # Build the forwarded message content
        content_parts = []

        if prefix:
            content_parts.append(prefix)

        if include_attribution:
            # Add attribution block
            author_name = message.author.name if message.author else "Unknown"
            channel_name = message.channel.name if message.channel else "unknown channel"
            attribution = f"_Forwarded from #{channel_name} by {author_name}_\n"
            content_parts.append(attribution)

        # Add the original message content
        content_parts.append(message.content)

        forwarded_content = "".join(content_parts)

        # Translate thread_id to thread_ts if provided
        if "thread_id" in kwargs and "thread_ts" not in kwargs:
            kwargs["thread_ts"] = kwargs.pop("thread_id")

        # Send the forwarded message
        response = await self._async_client.chat_postMessage(
            channel=dest_channel_id,
            text=forwarded_content,
            **kwargs,
        )

        if not response.get("ok"):
            raise RuntimeError(f"Failed to forward message: {response.get('error')}")

        msg_data = response.get("message", {})
        msg_data["ts"] = response.get("ts", msg_data.get("ts", ""))

        # Parse and set the forwarded_from reference
        forwarded_msg = self._parse_slack_message(msg_data, dest_channel_id)
        forwarded_msg.forwarded_from = message
        forwarded_msg.message_type = MessageType.FORWARD

        return forwarded_msg

    async def set_presence(
        self,
        status: str,
        status_text: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set user presence on Slack.

        Uses the users.setPresence API for presence and
        users.profile.set for status text.

        Args:
            status: Presence status ('auto' or 'away').
            status_text: Status text to display.
            **kwargs: Additional options (status_emoji,
                      status_expiration, etc.).
        """
        self._ensure_connected()

        # Set presence (auto or away)
        response = await self._async_client.users_setPresence(presence=status)
        if not response.get("ok"):
            raise RuntimeError(f"Failed to set presence: {response.get('error')}")

        # Set status text if provided
        if status_text is not None:
            profile = {"status_text": status_text}
            if "status_emoji" in kwargs:
                profile["status_emoji"] = kwargs["status_emoji"]
            if "status_expiration" in kwargs:
                profile["status_expiration"] = kwargs["status_expiration"]

            response = await self._async_client.users_profile_set(profile=profile)
            if not response.get("ok"):
                raise RuntimeError(f"Failed to set status: {response.get('error')}")

    async def get_presence(self, user: str | User) -> SlackPresence | None:
        """Get a user's presence on Slack.

        Uses the users.getPresence API.

        Args:
            user: The user ID string or User object.

        Returns:
            The user's presence.
        """
        self._ensure_connected()

        user_id = user.id if isinstance(user, User) else user
        response = await self._async_client.users_getPresence(user=user_id)

        if not response.get("ok"):
            return None

        presence_str = response.get("presence", "away")
        slack_status = SlackPresenceStatus.ACTIVE if presence_str == "active" else SlackPresenceStatus.AWAY

        return SlackPresence(
            status=(PresenceStatus.ONLINE if slack_status == SlackPresenceStatus.ACTIVE else PresenceStatus.IDLE),
            slack_presence=slack_status,
            auto_away=response.get("auto_away", False),
            manual_away=response.get("manual_away", False),
            connection_count=response.get("connection_count", 0),
            last_activity=response.get("last_activity"),
        )

    async def add_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Add a reaction to a message.

        Uses the reactions.add API.

        Args:
            message: The message to react to (ts string or SlackMessage object).
            emoji: The emoji name (without colons).
            channel: The channel containing the message (required if message is a string).
        """
        self._ensure_connected()

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        # Remove colons if present
        emoji = emoji.strip(":")

        response = await self._async_client.reactions_add(
            channel=channel_id,
            timestamp=message_id,
            name=emoji,
        )

        if not response.get("ok"):
            error = response.get("error")
            # Ignore already_reacted error
            if error != "already_reacted":
                raise RuntimeError(f"Failed to add reaction: {error}")

    async def remove_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Remove a reaction from a message.

        Uses the reactions.remove API.

        Args:
            message: The message to remove reaction from (ts string or SlackMessage object).
            emoji: The emoji name to remove.
            channel: The channel containing the message (required if message is a string).
        """
        self._ensure_connected()

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        # Remove colons if present
        emoji = emoji.strip(":")

        response = await self._async_client.reactions_remove(
            channel=channel_id,
            timestamp=message_id,
            name=emoji,
        )

        if not response.get("ok"):
            error = response.get("error")
            # Ignore no_reaction error
            if error != "no_reaction":
                raise RuntimeError(f"Failed to remove reaction: {error}")

    def mention_user(self, user: User) -> str:
        """Format a user mention for Slack.

        Args:
            user: The user to mention.

        Returns:
            Slack user mention format (<@user_id>).
        """
        if isinstance(user, SlackUser):
            return _mention_user(user)
        return f"<@{user.id}>"

    def mention_channel(self, channel: Channel) -> str:
        """Format a channel mention for Slack.

        Args:
            channel: The channel to mention.

        Returns:
            Slack channel mention format (<#channel_id>).
        """
        if isinstance(channel, SlackChannel):
            return _mention_channel(channel)
        return f"<#{channel.id}>"

    def mention_here(self) -> str:
        """Format an @here mention for Slack.

        Returns:
            Slack @here mention format (<!here>).
        """
        return "<!here>"

    def mention_everyone(self) -> str:
        """Format an @everyone mention for Slack.

        Returns:
            Slack @everyone mention format (<!everyone>).
        """
        return "<!everyone>"

    def mention_channel_all(self) -> str:
        """Format an @channel mention for Slack.

        Notifies all members of the current channel.

        Returns:
            Slack @channel mention format (<!channel>).
        """
        return "<!channel>"

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Create a DM/IM channel with the specified users.

        Uses conversations.open API to create or retrieve a DM channel.
        For a single user, creates a 1:1 DM. For multiple users, creates
        a group DM (multi-party DM).

        Args:
            users: List of users to include in the DM (ID strings or User objects).
                   Can be a single user or a list.

        Returns:
            The DM channel ID, or None if creation failed.
        """
        self._ensure_connected()

        # Resolve user IDs
        user_ids: list[str] = []
        for user in users:
            if isinstance(user, User):
                if user.is_incomplete:
                    resolved = await self.resolve_user(user)
                    user_ids.append(resolved.id)
                else:
                    user_ids.append(user.id)
            else:
                user_ids.append(user)

        if len(user_ids) == 1:
            # Single user DM
            response = await self._async_client.conversations_open(
                users=user_ids[0],
            )
        else:
            # Multi-party DM (group DM)
            response = await self._async_client.conversations_open(
                users=",".join(user_ids),
            )

        if response.get("ok"):
            channel = response.get("channel", {})
            return channel.get("id")
        else:
            error = response.get("error", "Unknown error")
            raise RuntimeError(f"Failed to create DM: {error}")

    async def create_channel(
        self,
        name: str,
        description: str = "",
        public: bool = True,
        **kwargs: Any,
    ) -> str | None:
        """Create a new Slack channel.

        Uses conversations.create API to create a public or private channel.

        Args:
            name: The channel name (will be lowercased and spaces replaced).
            description: Optional channel description/purpose.
            public: Whether the channel is public (default True).
                   Private channels are created with is_private=True.
            **kwargs: Additional options:
                - team_id: Workspace ID for Enterprise Grid.

        Returns:
            The channel ID of the created channel, or None if failed.
        """
        self._ensure_connected()

        # Normalize channel name (Slack requires lowercase, no spaces)
        name = name.lower().replace(" ", "-")

        response = await self._async_client.conversations_create(
            name=name,
            is_private=not public,
            **{k: v for k, v in kwargs.items() if k in ["team_id"]},
        )

        if response.get("ok"):
            channel = response.get("channel", {})
            channel_id = channel.get("id")

            # Set the description/purpose if provided
            if description and channel_id:
                await self._async_client.conversations_setPurpose(
                    channel=channel_id,
                    purpose=description,
                )

            return channel_id
        else:
            error = response.get("error", "Unknown error")
            raise RuntimeError(f"Failed to create channel: {error}")

    async def get_bot_info(self) -> User | None:
        """Get information about the connected bot user.

        Returns:
            The bot's User object.
        """
        self._ensure_connected()

        try:
            response = await self._async_client.auth_test()
            if response.get("ok"):
                user_id = response.get("user_id")
                user_name = response.get("user", "bot")

                # Try to fetch full user info
                user = await self.fetch_user(user_id)
                if user:
                    return user

                # Fall back to basic info
                return SlackUser(
                    id=user_id,
                    name=user_name,
                    handle=user_name,
                )
        except Exception:  # noqa: BLE001, S110
            pass

        return None

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncIterator[SlackMessage]:
        """Stream incoming messages in real-time using Socket Mode.

        This requires an app token (xapp-...) to be configured.

        Args:
            channel: Optional channel to filter messages (ID string or Channel object).
            skip_own: If True (default), skip messages sent by the bot itself.
            skip_history: If True (default), skip messages that existed before
                         the stream started. Only yields new messages.

        Yields:
            Message: Each message as it arrives.
        """
        async with aclosing(self.stream_events(channel=channel, skip_own=skip_own, skip_history=skip_history)) as events:
            async for event in events:
                if isinstance(event, SlackMessage):
                    yield event

    async def stream_events(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncGenerator[SlackMessage | ReactionEvent, None]:
        """Stream messages and reactions in real-time using Socket Mode.

        Reactions arrive only when the Slack app subscribes to the
        ``reaction_added`` and ``reaction_removed`` events, which need the
        ``reactions:read`` scope.

        Args:
            channel: Optional channel to filter events (ID string or Channel object).
            skip_own: If True (default), skip messages and reactions from the bot itself.
            skip_history: If True (default), skip events from before the stream started.

        Yields:
            SlackMessage | ReactionEvent: Each event as it arrives.
        """
        self._ensure_connected()

        # Resolve channel ID if provided
        channel_id: str | None = None
        if channel is not None:
            channel_id = await self._resolve_channel_id(channel)

        # Get bot info for filtering
        bot_info = await self.get_bot_info()
        bot_user_id = bot_info.id if bot_info else None

        # Track when the stream started for skip_history
        stream_start_ts = datetime.now().timestamp()  # noqa: DTZ005

        # Create a queue for messages
        message_queue: asyncio.Queue[SlackMessage | ReactionEvent] = asyncio.Queue()
        stop_event = asyncio.Event()
        # Slack sends a message that mentions the bot twice, as a message event
        # and an app_mention event, and retries events it thinks were missed.
        # Remember recent (channel, ts) pairs so each message is yielded once.
        delivered: OrderedDict[tuple[str, str], None] = OrderedDict()

        # IMPORTANT: aiohttp SocketModeClient runs handlers in the same event loop,
        # so handlers MUST be async and can use regular await
        backend_ref = self  # Capture reference for closure

        async def handle_message(req: Any):
            try:
                if req.type == "events_api":
                    event = req.payload.get("event", {})
                    event_type = event.get("type")

                    if event_type in ("reaction_added", "reaction_removed"):
                        reaction = _slack_reaction_event(
                            event, channel_id, bot_user_id if skip_own else None, stream_start_ts if skip_history else None
                        )
                        if reaction is not None:
                            await message_queue.put(reaction)
                        return

                    # Handle message events
                    if event_type in ("message", "app_mention"):
                        user_id = event.get("user")
                        event_channel_id = event.get("channel")
                        text = event.get("text", "")
                        ts = event.get("ts")
                        thread_ts = event.get("thread_ts")

                        # Skip bot's own messages
                        if skip_own and user_id == bot_user_id:
                            return

                        # Filter by channel if specified
                        if channel_id and event_channel_id != channel_id:
                            return

                        # Skip messages from before the stream started
                        if skip_history and ts and float(ts) < stream_start_ts:
                            return

                        if ts:
                            key = (event_channel_id or "", ts)
                            if key in delivered:
                                return
                            delivered[key] = None
                            if len(delivered) > 1000:
                                delivered.popitem(last=False)

                        # Detect if this is a DM based on channel type from event or channel ID pattern
                        channel_type = event.get("channel_type", "")
                        is_im = channel_type == "im" or (event_channel_id and event_channel_id.startswith("D"))

                        # Try to lookup user to get full info (id AND name)
                        # But don't fail if lookup fails - just use what we have
                        author = None
                        author_name = ""
                        try:
                            if user_id:
                                author = await backend_ref._fetch_user_by_id(user_id)
                                if author:
                                    author_name = author.name or ""
                        except Exception:  # noqa: BLE001, S110
                            pass  # Lookup failed, continue with basic info

                        # Try to lookup channel to get full info (id AND name)
                        # But don't fail if lookup fails - just use what we have
                        channel_obj = None
                        channel_name = ""
                        try:
                            if event_channel_id:
                                channel_obj = await backend_ref._fetch_channel_by_id(event_channel_id)
                                if channel_obj:
                                    channel_name = channel_obj.name or ""
                                    # Update is_im from channel object if available
                                    if hasattr(channel_obj, "is_im") and channel_obj.is_im:
                                        is_im = True
                        except Exception:  # noqa: BLE001, S110
                            pass  # Lookup failed, continue with basic info

                        # Parse user mentions from text (<@U12345678> format) and resolve
                        mention_users = []
                        mention_texts: dict[str, str] = {}
                        mention_pattern = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]+)?>")
                        for match in mention_pattern.finditer(text):
                            mention_user_id = match.group(1)
                            mention_texts.setdefault(mention_user_id, match.group(0))
                            try:
                                mention_user = await backend_ref._fetch_user_by_id(mention_user_id)
                                if mention_user:
                                    mention_users.append(mention_user)
                                else:
                                    # Fallback to just ID if resolution fails
                                    mention_users.append(SlackUser(id=mention_user_id))
                            except Exception:  # noqa: BLE001
                                mention_users.append(SlackUser(id=mention_user_id))

                        # Create SlackMessage with full user/channel info
                        # Mentions above come from the escaped text, so text a user
                        # typed as "<@U123>" does not count as a mention.
                        slack_msg = SlackMessage(
                            id=ts,
                            content=unescape_slack(text),
                            text=unescape_slack(text),
                            author=author,
                            channel=channel_obj,  # Proper SlackChannel object
                            thread=Thread(id=thread_ts) if thread_ts else None,
                            created_at=datetime.fromtimestamp(float(ts)) if ts else datetime.now(),  # noqa: DTZ005, DTZ006
                            mentions=list(mention_users),  # Resolved mention users
                            mention_texts=mention_texts,
                            files=event.get("files", []) or [],
                            attachments=_slack_attachments(event.get("files", []) or []),
                            metadata={
                                "is_im": is_im,
                                "author_name": author_name,
                                "channel_name": channel_name,
                            },
                        )

                        # Put message on queue (same event loop, no thread-safe needed)
                        await message_queue.put(slack_msg)
            except Exception as e:  # noqa: BLE001
                # Log the error for debugging
                _log.exception(f"Error handling Slack message: {e}")

        async with self._socket_listener(handle_message):
            try:
                while not stop_event.is_set():
                    try:
                        # Wait for messages with a timeout to allow checking stop_event
                        message = await asyncio.wait_for(message_queue.get(), timeout=1.0)
                        yield message
                    except TimeoutError:
                        continue
            finally:
                stop_event.set()

    @asynccontextmanager
    async def _socket_listener(self, listener: Any) -> AsyncGenerator[None]:
        """Give a listener each Socket Mode request for the length of the block.

        Slack sends a request to only one of an app's connections, so the event
        and interaction streams share one: the first listener opens it and the
        last one to leave closes it. Each request is acknowledged once, before
        the listeners see it.
        """
        if not self.config.app_token:
            raise RuntimeError("Socket Mode requires an app token (xapp-...). Set app_token in SlackConfig to enable streaming.")
        try:
            from slack_sdk.socket_mode.aiohttp import SocketModeClient
            from slack_sdk.socket_mode.response import SocketModeResponse
        except ImportError as e:
            raise RuntimeError(f"slack_sdk socket_mode required for streaming: {e}. Install with: pip install slack_sdk[socket_mode]") from e

        if self._socket_client is None:
            listeners: list[Any] = []

            async def dispatch(client: Any, req: Any) -> None:
                await client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
                for each in tuple(listeners):
                    await each(req)

            # Use app_token_str to get the actual token value
            self._socket_client = SocketModeClient(app_token=self.config.app_token_str, web_client=self._async_client)
            self._socket_client.socket_mode_request_listeners.append(dispatch)
            self._socket_listeners = listeners
            listeners.append(listener)
            self._socket_task = asyncio.create_task(self._socket_client.connect())
            # Wait for the socket connection to be established
            await asyncio.sleep(5)
        else:
            self._socket_listeners.append(listener)
        try:
            yield
        finally:
            self._socket_listeners.remove(listener)
            if not self._socket_listeners:
                client, task = self._socket_client, self._socket_task
                self._socket_client = self._socket_task = self._socket_listeners = None
                await client.close()
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def stream_interactions(
        self,
        channel: str | Channel | None = None,
    ) -> AsyncIterator[Interaction]:
        """Stream presses of buttons and choices from menus in real-time using Socket Mode.

        Each action in a ``block_actions`` payload is an
        :class:`~chatom.base.Interaction`. Its ``response_token`` is the
        payload's ``response_url``. The app needs interactivity enabled.

        Args:
            channel: Optional channel to filter interactions (ID string or Channel object).

        Yields:
            Interaction: Each interaction as it arrives.
        """
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel) if channel is not None else None
        queue: asyncio.Queue[Interaction] = asyncio.Queue()

        async def handle_interaction(req: Any) -> None:
            if req.type == "interactive":
                for interaction in _slack_interactions(req.payload, channel_id):
                    # The channel's name, as a message from the stream has it
                    with suppress(Exception):
                        interaction.channel = await self._fetch_channel_by_id(interaction.channel_id) or interaction.channel
                    await queue.put(interaction)

        async with self._socket_listener(handle_interaction):
            while True:
                yield await queue.get()
