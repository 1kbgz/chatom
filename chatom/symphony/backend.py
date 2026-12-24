"""Symphony backend implementation for chatom.

This module provides the Symphony backend using the Symphony BDK
(Bot Development Kit).
"""

import asyncio
import base64
import contextlib
import importlib
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from pydantic import Field, model_validator

from ..backend import AttachmentDownloadLimitError, BackendBase, BackendSessionError
from ..base import (
    SYMPHONY_CAPABILITIES,
    Attachment,
    AttachmentType,
    BackendCapabilities,
    Capability,
    Channel,
    Emoji,
    Image,
    Interaction,
    InteractionType,
    Message,
    MessageReference,
    MessageType,
    Presence,
    PresenceStatus as BasePresenceStatus,
    ReactionEvent,
    ReactionEventType,
    User,
)
from ..format.variant import Format
from .channel import SymphonyChannel, SymphonyStreamType
from .config import SymphonyConfig, find_room_id
from .mention import mention_user as _mention_user
from .message import SymphonyMessage
from .presence import SymphonyPresence, SymphonyPresenceStatus
from .user import SymphonyUser

log = logging.getLogger(__name__)

# Try to import symphony-bdk
try:
    _bdk_config_module = importlib.import_module("symphony.bdk.core.config.model.bdk_config")
    _presence_service_module = importlib.import_module("symphony.bdk.core.service.presence.presence_service")
    _symphony_bdk_module = importlib.import_module("symphony.bdk.core.symphony_bdk")
    from symphony.bdk.core.service.datafeed.real_time_event_listener import RealTimeEventListener
    from symphony.bdk.gen.agent_model.v4_initiator import V4Initiator
    from symphony.bdk.gen.agent_model.v4_message_sent import V4MessageSent
    from symphony.bdk.gen.pod_model.user_search_query import UserSearchQuery
    from symphony.bdk.gen.pod_model.v3_room_attributes import V3RoomAttributes

    HAS_SYMPHONY = True
except ImportError:
    HAS_SYMPHONY = False
    _bdk_config_module = None
    _presence_service_module = None
    _symphony_bdk_module = None

try:
    # Removed in symphony-bdk-python 3.x, where v1_im_create_post takes a plain
    # list of user ids. Kept optional so 2.x, which requires the wrapper, works too.
    from symphony.bdk.gen.pod_model.user_id_list import UserIdList
except ImportError:
    UserIdList: Any = None

SymphonyBdk: Any = getattr(_symphony_bdk_module, "SymphonyBdk", None)
BdkConfig: Any = getattr(_bdk_config_module, "BdkConfig", None)
PresenceStatus: Any = getattr(_presence_service_module, "PresenceStatus", None)

__all__ = ("SymphonyBackend",)


# Map presence statuses
PRESENCE_MAP = {
    "available": "AVAILABLE",
    "online": "AVAILABLE",
    "busy": "BUSY",
    "dnd": "BUSY",
    "away": "AWAY",
    "idle": "AWAY",
    "on_the_phone": "ON_THE_PHONE",
    "brb": "BE_RIGHT_BACK",
    "be_right_back": "BE_RIGHT_BACK",
    "in_a_meeting": "IN_A_MEETING",
    "meeting": "IN_A_MEETING",
    "out_of_office": "OUT_OF_OFFICE",
    "ooo": "OUT_OF_OFFICE",
    "off_work": "OFF_WORK",
    "offline": "OFF_WORK",
}
# Symphony errors after which the bot's session no longer works until it signs in
# again. The BDK signs in again only after a 401; the agent can instead answer 400
# "Failed to lookup user" for every message with a mention.
_SESSION_ERRORS = ("Failed to lookup user", "Can't retrieve session")
_SERVICE_ACCOUNT = "SYSTEM"  # account type of a bot; a person's is NORMAL
_LOOKUP_FAILED = re.compile(r'Failed to lookup user \\?"(\d+)')


def _message_identifiers(message: Any) -> tuple[str, str] | None:
    """Return required stream and message IDs for a datafeed message."""
    stream = getattr(message, "stream", None)
    stream_id = getattr(stream, "stream_id", None)
    message_id = getattr(message, "message_id", None)
    if not stream_id or not message_id:
        return None
    return stream_id, message_id


def _attach_reply(message: SymphonyMessage, parent_id: str | None) -> SymphonyMessage:
    """Record what a received message replies to, from Symphony's parent ID and quote.

    Symphony also sets the parent ID on a forwarded message, which has no quote.
    """
    if parent_id:
        message.reference = MessageReference(message_id=parent_id, channel_id=message.channel_id)
        _, quote = message.split_reply_quote(message.content)
        message.reply_to = SymphonyMessage(id=parent_id, channel=message.channel, content=quote)
    return message


def _is_session_error(error: Exception) -> bool:
    status = getattr(error, "status", None)
    body = str(getattr(error, "body", "") or "")
    return status == 401 or (status == 400 and any(marker in body for marker in _SESSION_ERRORS))


def _error_text(error: Exception) -> str:
    return f"{getattr(error, 'status', '')} {getattr(error, 'body', '') or error}".strip()[:300]


def _rejected_content(error: Exception) -> str | None:
    """Symphony's reason for a 400 that rejects the request's content, or None for any other error."""
    if getattr(error, "status", None) != 400 or _is_session_error(error):
        return None
    body = getattr(error, "body", "") or ""
    try:
        reason = json.loads(body).get("message")
    except (TypeError, ValueError, AttributeError):
        reason = None
    return str(reason or body or error)[:300]


def _user_field(user_data: Any, name: str) -> str:
    """Read a field of a Symphony user, which a detail record keeps under its attributes."""
    if isinstance(user_data, dict):
        return user_data.get(name) or ""
    return getattr(user_data, name, None) or getattr(getattr(user_data, "user_attributes", None), name, None) or ""


def _symphony_attachments(attachments_info: Any, stream_id: str, message_id: str) -> list[Attachment]:
    """Convert Symphony ``V4AttachmentInfo`` objects into chatom attachments.

    Symphony has no public download URL; bytes are fetched via the BDK
    ``get_attachment(stream_id, message_id, attachment_id)`` call.  The
    stream and message IDs needed for that call are stored in the
    attachment ``metadata`` so :meth:`SymphonyBackend.download_attachment`
    can resolve them.
    """
    import mimetypes

    result: list[Attachment] = []
    for info in attachments_info or []:
        att_id = getattr(info, "id", "") or ""
        name = getattr(info, "name", "") or "file"
        size = getattr(info, "size", None)
        content_type = mimetypes.guess_type(name)[0] or ""
        att_type = Attachment.from_content_type(content_type) if content_type else AttachmentType.FILE
        meta = {"stream_id": stream_id, "message_id": message_id}
        if att_type == AttachmentType.IMAGE or content_type.startswith("image/"):
            result.append(
                Image(
                    id=att_id,
                    filename=name,
                    content_type=content_type,
                    size=size,
                    metadata=meta,
                )
            )
        else:
            result.append(
                Attachment(
                    id=att_id,
                    filename=name,
                    content_type=content_type,
                    size=size,
                    attachment_type=att_type,
                    metadata=meta,
                )
            )
    return result


class SymphonyBackend(BackendBase):
    """Symphony backend implementation using Symphony BDK.

    This provides the backend interface for Symphony using the official
    Symphony Bot Development Kit (BDK).

    Attributes:
        name: The backend identifier ('symphony').
        display_name: Human-readable name.
        format: Symphony uses MessageML format.
        capabilities: Symphony-specific capabilities.
        config: Symphony-specific configuration.

    Example:
        >>> from chatom.symphony import SymphonyBackend, SymphonyConfig
        >>> config = SymphonyConfig(
        ...     host="mycompany.symphony.com",
        ...     bot_username="my-bot",
        ...     bot_private_key_path="/path/to/private-key.pem",
        ... )
        >>> backend = SymphonyBackend(config=config)
        >>> await backend.connect()
    """

    name: ClassVar[str] = "symphony"
    display_name: ClassVar[str] = "Symphony"
    format: ClassVar[Format] = Format.SYMPHONY_MESSAGEML
    mention_pattern: ClassVar[re.Pattern | None] = re.compile(r'<mention\s+uid="(\d+)"\s*/>')

    # Type classes for this backend (used by conversion module)
    user_class: ClassVar[type] = SymphonyUser
    channel_class: ClassVar[type] = SymphonyChannel
    presence_class: ClassVar[type] = SymphonyPresence

    capabilities: BackendCapabilities | None = SYMPHONY_CAPABILITIES
    config: SymphonyConfig = Field(default_factory=SymphonyConfig)

    # SDK instance
    _bdk: Any = None
    _bot_user_id_int: int | None = None
    _bot_user_name_cached: str | None = None
    _datafeed_task: Any = None
    _datafeed_listeners: int = 0

    @model_validator(mode="after")
    def _declare_reaction_capability(self) -> "SymphonyBackend":
        """Advertise reactions only when the internal service is opted in to.

        The module-level constant leaves EMOJI_REACTIONS out, because the public
        API has no bot endpoint. With use_internal_reactions set, this instance
        really can react, so the capability is added for that instance only.
        """
        if self.config.use_internal_reactions and self.capabilities is not None and not self.capabilities.supports(Capability.EMOJI_REACTIONS):
            object.__setattr__(
                self,
                "capabilities",
                self.capabilities.model_copy(update={"capabilities": self.capabilities.capabilities | {Capability.EMOJI_REACTIONS}}),
            )
        return self

    @property
    def bot_user_id(self) -> str | None:
        """Get the bot's user ID as a string (cached from connect)."""
        return str(self._bot_user_id_int) if self._bot_user_id_int else None

    @property
    def bot_user_name(self) -> str | None:
        """Get the bot's username (from config or cached from connect)."""
        return self._bot_user_name_cached or self.config.bot_username

    class Config:
        """Pydantic config."""

        arbitrary_types_allowed = True

    def normalize_channel_id(self, channel_id: str) -> str:
        """Canonicalize a Symphony stream id for equality comparison.

        Symphony returns stream ids in both standard and URL-safe base64,
        with or without ``=`` padding, depending on which API produced them
        (for example the datafeed vs. stream lookups). Decode whichever form
        was given and re-encode to standard padded base64 so the same stream
        compares equal regardless of source. Non-base64 values are returned
        unchanged.

        Args:
            channel_id: The stream id to canonicalize.

        Returns:
            The canonical stream id.
        """
        if not channel_id:
            return channel_id
        try:
            raw = base64.urlsafe_b64decode(channel_id + "=" * (-len(channel_id) % 4))
            return base64.b64encode(raw).decode("ascii")
        except (ValueError, TypeError):
            return channel_id

    async def connect(self) -> None:
        """Connect to Symphony using the BDK.

        This initializes the Symphony BDK and authenticates the bot.

        Raises:
            RuntimeError: If symphony-bdk is not installed or connection fails.
        """
        if not HAS_SYMPHONY:
            raise RuntimeError("symphony-bdk is not installed. Install with: pip install symphony-bdk-python")

        if not self.config.host or not self.config.bot_username:
            raise RuntimeError("Symphony host and bot_username are required")

        if not self.config.has_rsa_auth and not self.config.has_cert_auth:
            raise RuntimeError("Either RSA private key or certificate must be configured")

        try:
            # Create BDK configuration
            bdk_config = BdkConfig(**self.config.to_bdk_config())

            # Initialize BDK
            self._bdk = SymphonyBdk(bdk_config)

            # Get bot session info
            session_service = self._bdk.sessions()
            session = await session_service.get_session()
            self._bot_user_id_int = session.id
            self._bot_user_name_cached = getattr(session, "username", None) or self.config.bot_username

            self.connected = True

        except Exception as e:
            raise RuntimeError(f"Failed to connect to Symphony: {e}") from e

    async def disconnect(self) -> None:
        """Disconnect from Symphony."""
        if self._bdk is not None:
            try:
                await self._bdk.close_clients()
            except Exception:  # noqa: BLE001, S110
                pass
            self._bdk = None

        self._bot_user_id_int = None
        self._bot_user_name_cached = None
        self.connected = False

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> User | None:
        """Fetch a user from Symphony.

        Accepts flexible inputs:
        - User ID as positional arg or id=
        - User object (returns as-is or refreshes)
        - name= to search by display name
        - email= to search by email address
        - handle= to search by username

        Args:
            identifier: A User object or user ID string.
            id: User ID.
            name: Display name to search for.
            email: Email address to search for.
            handle: Username to search for.

        Returns:
            The user if found, None otherwise.
        """
        # Handle User object input
        if isinstance(identifier, (SymphonyUser, User)):
            if isinstance(identifier, SymphonyUser):
                return identifier
            id = identifier.id

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier)

        # Check cache first for ID lookup
        if id:
            cached = self.users.get_by_id(id)
            if cached:
                return cached

        if self._bdk is None:
            return None

        # If we have an ID, fetch directly
        if id:
            return await self._fetch_user_by_id(id)

        # Try to look up by email
        if email:
            try:
                user_service = self._bdk.users()
                results = await user_service.list_users_by_emails([email])
                if results:
                    # Results is a dict with 'users' key
                    users_list = results.get("users", []) if isinstance(results, dict) else getattr(results, "users", [])
                    if users_list and len(users_list) > 0:
                        user_data = users_list[0]
                        # Build SymphonyUser directly from this data instead of fetching again
                        result = self._build_user_from_data(user_data)
                        if result:
                            return result
            except Exception:  # noqa: BLE001, S110
                pass

        # Try to look up by username (handle)
        if handle:
            try:
                user_service = self._bdk.users()
                results = await user_service.list_users_by_usernames([handle])
                if results:
                    # Results is a dict with 'users' key
                    users_list = results.get("users", []) if isinstance(results, dict) else getattr(results, "users", [])
                    if users_list and len(users_list) > 0:
                        user_data = users_list[0]
                        # Build SymphonyUser directly from this data instead of fetching again
                        result = self._build_user_from_data(user_data)
                        if result:
                            return result
            except Exception:  # noqa: BLE001, S110
                pass

        # Search by display name
        if name:
            try:
                user_service = self._bdk.users()
                query = UserSearchQuery(query=name)
                results = await user_service.search_users(query=query, local=True)
                if results and hasattr(results, "users") and results.users:
                    # Find best match
                    for user_data in results.users:
                        display = getattr(user_data, "display_name", None) or getattr(user_data, "displayName", "")
                        if display.lower() == name.lower():
                            return await self._fetch_user_by_id(str(user_data.id))
                    # If no exact match, return first result
                    if results.users:
                        return await self._fetch_user_by_id(str(results.users[0].id))
            except Exception:  # noqa: BLE001, S110
                pass

        return None

    def _build_user_from_data(self, user_data: dict | Any) -> SymphonyUser | None:
        """Build a SymphonyUser from API response data (dict or object)."""
        try:
            if isinstance(user_data, dict):
                uid = user_data.get("id")
                display_name = user_data.get("display_name") or user_data.get("displayName")
                username = user_data.get("username")
                email = user_data.get("email_address") or user_data.get("emailAddress")
            else:
                uid = getattr(user_data, "id", None)
                display_name = getattr(user_data, "display_name", None) or getattr(user_data, "displayName", None)
                username = getattr(user_data, "username", None)
                email = getattr(user_data, "email_address", None) or getattr(user_data, "emailAddress", None)

            if not uid:
                return None

            # If email is not set but username looks like an email, use it
            if not email and username and "@" in username:
                email = username

            account_type = _user_field(user_data, "account_type")
            user = SymphonyUser(
                id=str(uid),
                name=display_name or username or "",
                handle=username or "",
                email=email or "",
                department=_user_field(user_data, "department"),
                account_type=account_type,
                is_bot=account_type == _SERVICE_ACCOUNT,
            )
            self.users.add(user)
            return user
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    async def _user_detail(user_service: Any, user_id: int) -> Any:
        """Look up one user, preferring the endpoint a non-admin bot can call.

        ``get_user_detail`` is an admin endpoint and returns 403 for a bot
        without admin entitlements, which is the normal case on a shared pod.
        ``list_users_by_ids`` carries the same fields and needs no privileges,
        so it is tried first and the admin call is only a fallback. The bot's
        own pod is searched before the directory, which leaves out the
        department.
        """
        for local in (True, False):
            try:
                results = await user_service.list_users_by_ids([user_id], local=local)
                users = results.get("users", []) if isinstance(results, dict) else getattr(results, "users", None) or []
                if users:
                    return users[0]
            except Exception:  # noqa: BLE001, S110
                pass
        try:
            return await user_service.get_user_detail(user_id)
        except Exception:  # noqa: BLE001
            log.debug("Could not fetch detail for Symphony user %s", user_id)
            return None

    async def _fetch_user_by_id(self, user_id: str) -> SymphonyUser | None:
        """Fetch a user by ID from the Symphony API."""
        try:
            user_service = self._bdk.users()
            user_data = await self._user_detail(user_service, int(user_id))
            if user_data is None:
                return None

            # Handle both dict and object responses
            if isinstance(user_data, dict):
                uid = user_data.get("id")
                display_name = user_data.get("display_name") or user_data.get("displayName")
                username = user_data.get("username")
                email = user_data.get("email_address") or user_data.get("emailAddress") or user_data.get("email")
            else:
                uid = user_data.id
                display_name = getattr(user_data, "display_name", None) or getattr(user_data, "displayName", None)
                username = user_data.username
                # Try multiple email field names
                email = getattr(user_data, "email_address", None) or getattr(user_data, "emailAddress", None) or getattr(user_data, "email", None)
                # V2UserDetail has email in user_attributes.email_address
                if not email and hasattr(user_data, "user_attributes"):
                    attrs = user_data.user_attributes
                    if attrs:
                        email = getattr(attrs, "email_address", None) or getattr(attrs, "emailAddress", None)

            # If email is not set but username looks like an email, use it
            if not email and username and "@" in username:
                email = username

            account_type = _user_field(user_data, "account_type")
            user = SymphonyUser(
                id=str(uid),
                name=display_name or username or "",
                handle=username or "",
                email=email or "",
                department=_user_field(user_data, "department"),
                account_type=account_type,
                is_bot=account_type == _SERVICE_ACCOUNT,
            )
            self.users.add(user)
            return user
        except Exception:  # noqa: BLE001
            return None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Channel | None:
        """Fetch a channel (stream/room) from Symphony.

        Accepts flexible inputs:
        - Stream ID as positional arg or id=
        - Channel object (returns as-is or refreshes)
        - name= to search by room name

        Args:
            identifier: A Channel object or stream ID string.
            id: Stream ID.
            name: Room name to search for.

        Returns:
            The channel if found, None otherwise.
        """
        # Handle Channel object input
        if isinstance(identifier, (SymphonyChannel, Channel)):
            if isinstance(identifier, SymphonyChannel):
                return identifier
            id = identifier.id

        # Resolve identifier to id
        if identifier and not id:
            id = str(identifier)

        # Check cache first for ID lookup
        if id:
            cached = self.channels.get_by_id(id)
            if cached:
                log.debug(f"fetch_channel: returning cached channel for id={id}")
                return cached

        log.info(f"fetch_channel: _bdk is {'set' if self._bdk else 'None'}, id={id}, name={name}")
        if self._bdk is None:
            log.warning("fetch_channel: _bdk is None, cannot search for channel")
            return None

        # If we have an ID, fetch directly
        if id:
            return await self._fetch_channel_by_id(id)

        # Search by room name; only a room with exactly this name is used
        if name:
            try:
                log.info(f"Searching for room by name: {name}")
                room_id = await find_room_id(self._bdk.streams(), name)
                log.info(f"Room named {name!r}: {room_id or 'not found'}")
                if room_id:
                    return await self._fetch_channel_by_id(room_id)
            except Exception:
                log.exception(f"Error searching for room by name: {name}")

        return None

    async def list_channels(self) -> list[Channel]:
        """List the bot's active rooms and IMs."""
        if self._bdk is None:
            raise ConnectionError("Not connected to Symphony. Call connect() first.")
        from symphony.bdk.gen.pod_model.stream_filter import StreamFilter

        stream_service = self._bdk.streams()
        channels, skip, limit = [], 0, 100
        while True:
            result = await stream_service.list_streams(StreamFilter(include_inactive_streams=False), skip=skip, limit=limit)
            # symphony-bdk-python 2.x returns a StreamList wrapper with .value; 3.x returns the list.
            page = getattr(result, "value", result) or []
            for stream in page:
                kind = getattr(stream.stream_type, "type", "")
                if kind not in ("ROOM", "IM", "MIM"):
                    continue
                room_attributes = getattr(stream, "room_attributes", None)
                channel = SymphonyChannel(
                    id=stream.id,
                    name=getattr(room_attributes, "name", None) or stream.id,
                    stream_type=SymphonyStreamType(kind),
                )
                self.channels.add(channel)
                channels.append(channel)
            if len(page) < limit:
                return channels
            skip += limit

    async def _fetch_channel_by_id(self, stream_id: str) -> SymphonyChannel | None:
        """Fetch a channel by stream ID from the Symphony API."""
        try:
            stream_service = self._bdk.streams()
            stream_info = await stream_service.get_stream(stream_id)

            # Rooms carry their name in room_attributes; IMs have none, so they are named by stream id
            room_attributes = getattr(stream_info, "room_attributes", None)
            channel = SymphonyChannel(
                id=stream_id,
                name=getattr(room_attributes, "name", None) or stream_id,
            )
            self.channels.add(channel)
            return channel
        except Exception:  # noqa: BLE001
            return None

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        """Fetch members of a Symphony room.

        Args:
            identifier: A Channel object or stream ID string.
            id: Stream/room ID.
            name: Room name (will be resolved via search).

        Returns:
            List of users who are members of the room.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Resolve channel ID
        channel_id = None
        if isinstance(identifier, (Channel, SymphonyChannel)):
            channel_id = identifier.id
            if not channel_id and identifier.name:
                name = identifier.name
        elif isinstance(identifier, str) and identifier:
            channel_id = identifier

        if not channel_id and id:
            channel_id = id

        if not channel_id and name:
            # Resolve by name
            resolved = await self.fetch_channel(name=name)
            if resolved:
                channel_id = resolved.id

        if not channel_id:
            return []

        try:
            stream_service = self._bdk.streams()
            membership_list = await stream_service.list_room_members(channel_id)
            # symphony-bdk-python 2.x returns a wrapper with .value; 3.x returns
            # the list directly.
            entries = getattr(membership_list, "value", membership_list) or []
            return [SymphonyUser(id=str(member.id)) for member in entries]
        except Exception:
            log.exception("Error fetching room members for %s", channel_id)
            return []

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch messages from a Symphony stream, newest-first.

        Returns up to *limit* messages ordered newest-to-oldest. ``after`` and
        ``before`` bound the range and accept a millisecond-epoch id string, a
        :class:`Message` (its ``created_at`` is used), or a
        :class:`~datetime.datetime`. The stream is paged in full over the
        bounded range (Symphony's API returns oldest-first from a ``since``
        timestamp; we widen/skip to cover everything) before trimming to the
        most recent *limit*.

        Args:
            channel: The stream to fetch from (ID string or Channel object).
            limit: Maximum number of messages to return.
            before: Upper bound — epoch-ms id, Message, or datetime.
            after: Lower bound — epoch-ms id, Message, or datetime.

        Returns:
            List of messages, ordered newest-to-oldest.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        channel_id = await self._resolve_channel_id(channel)
        since_ms = self._to_epoch_ms(after)
        until_ms = self._to_epoch_ms(before)
        return await self._fetch_range(channel_id, limit, since_ms, until_ms)

    @staticmethod
    def _to_epoch_ms(value: str | Message | datetime | None) -> int | None:
        """Coerce a range bound to a millisecond epoch, or None."""
        if value is None:
            return None
        if isinstance(value, datetime):
            dt = value if value.tzinfo else value.replace(tzinfo=UTC)
            return int(dt.timestamp() * 1000)
        if isinstance(value, Message):
            return int(value.created_at.timestamp() * 1000) if value.created_at else None
        return int(value)

    async def _fetch_range(
        self,
        channel_id: str,
        limit: int,
        since_ms: int | None,
        until_ms: int | None,
    ) -> list[Message]:
        """Collect every message in the ``[since_ms, until_ms]`` range, then
        return the most recent *limit* of them, newest-first.

        Symphony's ``list_messages`` returns oldest-first from a ``since``
        timestamp, so each later page is asked for from the newest message
        already held (some pods ignore ``skip``), widening the lower bound in
        growing windows when the caller gave no ``after`` bound.
        """
        message_service = self._bdk.messages()
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        page_limit = 500  # Symphony API max per request
        max_backstop_ms = now_ms - int(timedelta(days=90).total_seconds() * 1000)

        async def page_from(start_ms: int) -> list:
            """Fetch ALL messages at/after ``start_ms``, paging by time."""
            collected: list = []
            seen: set[str] = set()
            since = start_ms
            while True:
                try:
                    batch = await message_service.list_messages(
                        stream_id=channel_id,
                        since=since,
                        limit=page_limit,
                    )
                except Exception as e:
                    raise RuntimeError(f"Failed to fetch messages: {e}") from e
                new = [msg for msg in batch if msg.message_id not in seen]
                seen.update(msg.message_id for msg in new)
                collected.extend(new)
                newest = max((msg.timestamp for msg in batch), default=since)
                # A short page is the last, and so is one that holds nothing new or does not move the time on.
                if len(batch) < page_limit or not new or newest <= since:
                    break
                since = newest
            return collected

        if since_ms is not None:
            raw = await page_from(max(since_ms, max_backstop_ms))
        else:
            # No lower bound: widen a lookback window until we have >= limit.
            window_hours = 1
            raw = []
            while True:
                start = now_ms - int(window_hours * 3600 * 1000)
                start = max(start, max_backstop_ms)
                raw = await page_from(start)
                if len(raw) >= limit or start <= max_backstop_ms:
                    break
                window_hours = min(window_hours * 2, 24 * 90)

        messages = self._convert_messages(raw, channel_id)
        if since_ms is not None:
            messages = [m for m in messages if m.created_at and int(m.created_at.timestamp() * 1000) >= since_ms]
        if until_ms is not None:
            messages = [m for m in messages if m.created_at and int(m.created_at.timestamp() * 1000) <= until_ms]
        messages.sort(key=lambda m: m.created_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return messages[:limit]

    def _convert_messages(self, messages_data: list, channel_id: str) -> list[Message]:
        """Convert raw V4Message objects to SymphonyMessage instances.

        Symphony returns some messages without their text, a deleted post for
        one. Those are left out.
        """
        messages: list[Message] = []
        for msg in messages_data:
            if getattr(msg, "message", None) is None:
                log.warning("Left out a message in %s that Symphony returned without its text", channel_id)
                continue
            data = getattr(msg, "data", None)
            author = None
            if msg.user:
                display_name = getattr(msg.user, "display_name", None) or ""
                username = getattr(msg.user, "username", None) or ""
                author = SymphonyUser(
                    id=str(msg.user.user_id),
                    name=display_name or username,
                    display_name=display_name,
                    handle=username,
                )
            messages.append(
                _attach_reply(
                    SymphonyMessage(
                        id=msg.message_id,
                        content=msg.message,
                        created_at=datetime.fromtimestamp(msg.timestamp / 1000, tz=UTC),
                        author=author,
                        channel=SymphonyChannel(id=channel_id),
                        data=data,
                        mentions=[
                            self.users.get_by_id(str(uid)) or SymphonyUser(id=str(uid)) for uid in SymphonyMessage.extract_mentions_from_data(data)
                        ],
                        attachments=_symphony_attachments(getattr(msg, "attachments", None), channel_id, msg.message_id),
                    ),
                    getattr(msg, "parent_message_id", None),
                )
            )
        return messages

    async def search_messages(
        self,
        query: str,
        channel: str | Channel | None = None,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[Message]:
        """Search for messages matching a query.

        Uses Symphony's message search API.

        Args:
            query: The search query string.
            channel: Optional stream to limit search to (ID string or Channel object).
            limit: Maximum number of results.
            **kwargs: Additional options:
                      - from_user: Filter by sender user ID
                      - hashtags: List of hashtags to filter by
                      - cashtags: List of cashtags to filter by

        Returns:
            List of messages matching the query.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        try:
            message_service = self._bdk.messages()

            # Build search parameters
            search_params: dict = {
                "query": query,
                "limit": limit,
            }

            # Add stream filter if provided
            if channel:
                channel_id = await self._resolve_channel_id(channel)
                search_params["stream_id"] = channel_id

            # Add optional filters
            if "from_user" in kwargs:
                search_params["from_user_id"] = kwargs["from_user"]
            if "hashtags" in kwargs:
                search_params["hashtags"] = kwargs["hashtags"]
            if "cashtags" in kwargs:
                search_params["cashtags"] = kwargs["cashtags"]

            # Use Symphony search API
            messages_data = await message_service.search_messages(**search_params)

            messages: list[Message] = []
            for msg in messages_data:
                stream_id = getattr(msg, "stream_id", "") or ""
                message = SymphonyMessage(
                    id=msg.message_id,
                    content=msg.message,
                    created_at=datetime.fromtimestamp(msg.timestamp / 1000, tz=UTC),
                    author=SymphonyUser(id=str(msg.user.user_id)) if msg.user else None,
                    channel=SymphonyChannel(id=stream_id) if stream_id else None,
                )
                messages.append(message)

            return messages

        except Exception as e:
            raise RuntimeError(f"Failed to search messages: {e}") from e

    def split_content(self, content: str) -> list[str]:
        """Send content whole: a MessageML document cannot be cut into separate documents."""
        return [content]

    async def _send_message(
        self,
        channel: str | Channel,
        content: str,
        **kwargs: Any,
    ) -> Message:
        """Send a message to a Symphony stream.

        Args:
            channel: The stream to send to (ID string or Channel object).
            content: The message content (MessageML).
            kwargs: Symphony template data and attachments; thread and reply options are ignored.

        Returns:
            The sent message.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Drop standardized thread/reply_to kwargs: Symphony has no
        # corresponding concept (single timeline, no native reply).
        thread_val = kwargs.pop("thread", None)
        reply_val = kwargs.pop("reply_to", None)
        if thread_val is not None or reply_val is not None:
            log.debug("Symphony has no thread/reply concept; dropping thread=%r reply_to=%r", thread_val, reply_val)

        # Resolve channel ID
        channel_id = await self._resolve_channel_id(channel)

        try:
            # Ensure content is wrapped in messageML tags
            if not content.strip().startswith("<messageML>"):
                content = f"<messageML>{content}</messageML>"

            # Build message params
            data = kwargs.get("data")
            attachments = kwargs.get("attachments")

            result = await self._send_bdk_message(
                stream_id=channel_id,
                message=content,
                data=data,
                attachment=attachments,
            )

            return SymphonyMessage(
                id=result.message_id,
                content=content,
                created_at=datetime.fromtimestamp(result.timestamp / 1000, tz=UTC),
                author=SymphonyUser(id=str(self._bot_user_id_int)) if self._bot_user_id_int else None,
                channel=SymphonyChannel(id=channel_id),
            )

        except BackendSessionError:
            raise
        except Exception as e:
            raise RuntimeError(f"Failed to send message: {e}") from e

    async def _send_bdk_message(self, *args: Any, **kwargs: Any) -> Any:
        """Send through the BDK message service, signing in again once if the session stopped working.

        Raises:
            BackendSessionError: If signing in again fails, or the send still fails
                with a session error afterwards.
        """
        messages = self._bdk.messages()
        try:
            return await messages.send_message(*args, **kwargs)
        except Exception as error:
            if not _is_session_error(error):
                raise
            failure = error
        log.warning("Symphony send failed with a session error, signing in again: %s", _error_text(failure))
        try:
            await self._bdk.bot_session().refresh()
        except Exception as error:
            raise BackendSessionError(f"Symphony sign-in failed after a session error: {_error_text(failure)}") from error
        for attachment in kwargs.get("attachment") or []:
            if hasattr(attachment, "seek"):
                attachment.seek(0)
        try:
            return await messages.send_message(*args, **kwargs)
        except Exception as error:
            if _is_session_error(error) and await self._session_lost(error):
                raise BackendSessionError(f"Symphony send still failing after signing in again: {_error_text(error)}") from error
            raise

    async def _session_lost(self, error: Exception) -> bool:
        """Whether a session error that outlasted signing in again means the session is lost.

        The agent answers "Failed to lookup user" both when the session is lost and
        when a mention names a user who does not exist or is deactivated, so the pod
        is asked whether the user is active.
        """
        match = _LOOKUP_FAILED.search(str(getattr(error, "body", "") or ""))
        if match is None:
            return True
        try:
            found = await self._bdk.users().list_users_by_ids([int(match[1])], active=True)
        except Exception:  # noqa: BLE001
            return True
        users = found.get("users", []) if isinstance(found, dict) else getattr(found, "users", None) or []
        return bool(users)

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
        """Upload a file to a Symphony stream.

        Sends the file as an attachment via the Symphony BDK message API.
        The binary data is written to a temporary file and its open binary
        handle is passed to the BDK's attachment parameter.
        Images require matching PNG, JPEG, or GIF filenames, MIME types, and signatures.
        """
        import mimetypes
        import os
        import tempfile
        from xml.etree import ElementTree

        from defusedxml.ElementTree import fromstring

        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        filename_type = mimetypes.guess_type(filename)[0] or ""
        media_type = (content_type or filename_type).partition(";")[0].strip().lower()
        log.info("Symphony upload filename=%r content_type=%r size=%d", filename, media_type, len(data))
        if media_type.startswith("image/") or filename_type.startswith("image/"):
            signatures = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/gif": (b"GIF87a", b"GIF89a")}
            if media_type not in signatures or filename_type != media_type or not data.startswith(signatures[media_type]):
                log.warning("Symphony upload rejected filename=%r content_type=%r size=%d", filename, media_type, len(data))
                raise ValueError("Use PNG or JPEG, or GIF, with a matching filename, MIME type, and file signature for Symphony image uploads.")

        channel_id = await self._resolve_channel_id(channel)

        fd, tmp_path = tempfile.mkstemp(suffix=f"_{filename}")
        try:
            os.write(fd, data)
            os.close(fd)

            body = content or title or filename
            if not body.strip().startswith("<messageML>"):
                body = f"<messageML>{body}</messageML>"
            if media_type.startswith("image/"):
                root = fromstring(body)
                ElementTree.SubElement(root, "img", {"src": f"cid:{os.path.basename(tmp_path)}"})
                body = ElementTree.tostring(root, encoding="unicode")

            attachment = await asyncio.to_thread(open, tmp_path, "rb")
            try:
                result = await self._send_bdk_message(
                    stream_id=channel_id,
                    message=body,
                    attachment=[attachment],
                )
            finally:
                await asyncio.to_thread(attachment.close)

            return SymphonyMessage(
                id=result.message_id,
                content=body,
                created_at=datetime.fromtimestamp(result.timestamp / 1000, tz=UTC),
                author=SymphonyUser(id=str(self._bot_user_id_int)) if self._bot_user_id_int else None,
                channel=SymphonyChannel(id=channel_id),
            )
        except BackendSessionError:
            raise
        except Exception as e:
            log.warning(
                "Symphony upload failed filename=%r content_type=%r size=%d status=%r error_type=%s",
                filename,
                media_type,
                len(data),
                getattr(e, "status", None),
                type(e).__name__,
            )
            raise RuntimeError(f"Failed to upload file: {e}") from e
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)

    async def download_attachment(
        self,
        attachment: Any,
        *,
        message: Message | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        """Download a Symphony attachment's bytes.

        Symphony attachments have no public URL; they are fetched with the
        BDK ``get_attachment(stream_id, message_id, attachment_id)`` call,
        which returns the content base64-encoded.  The required stream and
        message IDs come from the attachment ``metadata`` (populated when
        the message was received) or from the supplied ``message``.
        """
        import base64

        if max_bytes is not None and max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")

        if attachment.data is not None:
            return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        meta = getattr(attachment, "metadata", {}) or {}
        stream_id = meta.get("stream_id") or (message.channel_id if message else "")
        message_id = meta.get("message_id") or (message.id if message else "")
        attachment_id = getattr(attachment, "id", "") or ""

        if not (stream_id and message_id and attachment_id):
            raise NotImplementedError(
                "Cannot download Symphony attachment: stream_id, message_id and attachment_id are required "
                "(pass the owning message= or use an attachment received from this backend)."
            )

        message_service = self._bdk.messages()
        if max_bytes is not None:
            size = getattr(attachment, "size", None)
            if size is not None and size > max_bytes:
                raise AttachmentDownloadLimitError(max_bytes, size)
            api = getattr(message_service, "_attachment_api", None)
            if api is None or not hasattr(self._bdk, "bot_session"):
                raise AttachmentDownloadLimitError(max_bytes, size)
            session = self._bdk.bot_session()
            response = await api.v1_stream_sid_attachment_get(
                sid=stream_id,
                file_id=attachment_id,
                message_id=message_id,
                session_token=await session.session_token,
                key_manager_token=await session.key_manager_token,
                _preload_content=False,
            )
            try:
                if response.status != 200:
                    raise RuntimeError(f"Symphony attachment download returned HTTP {response.status}.")
                encoded_limit = 4 * ((max_bytes + 2) // 3) + 2
                encoded_data = bytearray()
                while chunk := await response.content.read(65_536):
                    encoded_data.extend(chunk)
                    if len(encoded_data) > encoded_limit:
                        raise AttachmentDownloadLimitError(max_bytes)
                encoded_value = bytes(encoded_data)
                if encoded_value.startswith(b'"'):
                    encoded_value = json.loads(encoded_value)
                data = base64.b64decode(encoded_value, validate=True)
                if len(data) > max_bytes:
                    raise AttachmentDownloadLimitError(max_bytes, len(data))
                return data
            finally:
                response.release()
        encoded = await message_service.get_attachment(
            stream_id=stream_id,
            message_id=message_id,
            attachment_id=attachment_id,
        )
        if isinstance(encoded, (bytes, bytearray)):
            return base64.b64decode(encoded)
        return base64.b64decode(str(encoded))

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> Message:
        """Edit a Symphony message.

        Note: Symphony has limited support for message editing via the
        update_message API.

        Args:
            message: The message to edit (ID string or Message object).
            content: The new content (MessageML).
            channel: The stream containing the message (required if message is a string).
            **kwargs: Additional options.

        Returns:
            The edited message.

        Raises:
            ValueError: If Symphony rejects the content, for example MessageML that does not parse.
                The message is Symphony's reason.
            RuntimeError: If the edit fails for any other reason.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Resolve message and channel IDs
        channel_id, message_id = await self._resolve_message_id(message, channel)

        try:
            message_service = self._bdk.messages()

            # Ensure content is wrapped in messageML tags
            if not content.strip().startswith("<messageML>"):
                content = f"<messageML>{content}</messageML>"

            result = await message_service.update_message(
                stream_id=channel_id,
                message_id=message_id,
                message=content,
                data=kwargs.get("data"),
            )

            return SymphonyMessage(
                id=result.message_id,
                content=content,
                created_at=datetime.now(UTC),
                author=SymphonyUser(id=str(self._bot_user_id_int)) if self._bot_user_id_int else None,
                channel=SymphonyChannel(id=channel_id),
            )

        except Exception as e:
            reason = _rejected_content(e)
            if reason is not None:
                raise ValueError(f"Symphony rejected the message: {reason}") from e
            raise RuntimeError(f"Failed to edit message: {e}") from e

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        """Delete (suppress) a Symphony message.

        Args:
            message: The message to delete (ID string or Message object).
            channel: The stream containing the message (not used for Symphony).
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Resolve message ID (channel not needed for Symphony suppress)
        if isinstance(message, Message):
            message_id = message.id
        else:
            message_id = message

        try:
            message_service = self._bdk.messages()
            await message_service.suppress_message(message_id)

        except Exception as e:
            raise RuntimeError(f"Failed to delete message: {e}") from e

    async def forward_message(
        self,
        message: str | Message,
        to_channel: str | Channel,
        *,
        include_attribution: bool = True,
        prefix: str | None = None,
        **kwargs: Any,
    ) -> SymphonyMessage:
        """Forward a message to another Symphony room/stream.

        Symphony doesn't have native forwarding, so this creates a new message
        with the original content and optional attribution in MessageML format.

        Args:
            message: The message to forward (SymphonyMessage object or message ID).
            to_channel: The destination stream (ID string or Channel object).
            include_attribution: If True, include info about original source.
            prefix: Optional text to prepend to the forwarded message.
            **kwargs: Additional options (data for entity data, etc.).

        Returns:
            The forwarded message in the destination stream.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Resolve the source message if it's just an ID
        if isinstance(message, str):
            raise ValueError("forward_message requires a Message object, not just a message ID. Use fetch_messages() to get the full message first.")  # noqa: TRY004

        # Resolve destination channel/stream
        dest_channel_id = await self._resolve_channel_id(to_channel)

        try:
            # Build the forwarded message content in MessageML
            # Styled to resemble Symphony's native forwarded message UI
            content_parts = []

            if prefix:
                content_parts.append(f"<p>{prefix}</p>")

            if include_attribution:
                # Build attribution to resemble Symphony's native forward UI:
                # "Forwarded message:"
                # "Author Name" in "Room Name" · timestamp
                author_name = message.author.display_name if message.author else "Unknown"
                channel_name = message.channel.name if message.channel else "unknown room"
                timestamp_str = ""
                if message.created_at:
                    timestamp_str = message.created_at.strftime("%b %d, %Y · %H:%M")

                # Create a card-like format resembling Symphony's native forward
                content_parts.append('<card accent="tempo-bg-color--blue">')
                content_parts.append("<header>")
                content_parts.append("<b>Forwarded message:</b>")
                content_parts.append("</header>")
                content_parts.append("<body>")
                content_parts.append(f"<p><b>{author_name}</b> in <i>{channel_name}</i>")
                if timestamp_str:
                    content_parts.append(f" · {timestamp_str}")
                content_parts.append("</p>")

            # Add the original message content
            if message.formatted_content:
                # Strip any outer messageML tags if present
                msg_content = message.formatted_content
                msg_content = msg_content.removeprefix("<messageML>")
                msg_content = msg_content.removesuffix("</messageML>")
                # Use plain content if available, otherwise use the formatted content directly
                # Don't wrap in <p> if formatted_content already contains markup
                if message.content:
                    content_parts.append(f"<p>{message.content}</p>")
                else:
                    # formatted_content may already have <p> tags, add directly
                    content_parts.append(msg_content)
            else:
                content_parts.append(f"<p>{message.content}</p>")

            if include_attribution:
                content_parts.append("</body>")
                content_parts.append("</card>")

            forwarded_content = "<messageML>" + "".join(content_parts) + "</messageML>"

            # Send the forwarded message
            result = await self._send_bdk_message(
                dest_channel_id,
                forwarded_content,
            )

            # Create the SymphonyMessage result
            forwarded_msg = SymphonyMessage(
                id=result.id if hasattr(result, "id") else str(result),
                content=message.content,
                formatted_content=forwarded_content,
                created_at=datetime.now(UTC),
                author=SymphonyUser(id=str(self._bot_user_id_int)) if self._bot_user_id_int else None,
                channel=SymphonyChannel(id=dest_channel_id),
                message_type=MessageType.FORWARD,
            )
            forwarded_msg.forwarded_from = message

            return forwarded_msg

        except BackendSessionError:
            raise
        except Exception as e:
            raise RuntimeError(f"Failed to forward message: {e}") from e

    async def set_presence(
        self,
        status: str,
        status_text: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set user presence on Symphony.

        Args:
            status: Presence status (available, busy, away, etc.).
            status_text: Not supported by Symphony.
            **kwargs: Additional options:
                - soft: If True, respect current activity state.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        if not HAS_SYMPHONY:
            raise RuntimeError("symphony-bdk is not installed")

        try:
            presence_service = self._bdk.presence()

            # Map status to Symphony presence
            mapped_status = PRESENCE_MAP.get(status.lower(), "AVAILABLE")

            # Get PresenceStatus enum value
            presence_status = getattr(PresenceStatus, mapped_status, PresenceStatus.AVAILABLE)

            soft = kwargs.get("soft", True)

            await presence_service.set_presence(presence_status, soft=soft)

        except Exception as e:
            raise RuntimeError(f"Failed to set presence: {e}") from e

    async def get_presence(self, user: str | User) -> Presence | None:
        """Get a user's presence on Symphony.

        Args:
            user: The user ID string or User object.

        Returns:
            The user's presence.
        """
        if self._bdk is None:
            return None

        user_id = user.id if isinstance(user, User) else user

        try:
            presence_service = self._bdk.presence()
            presence_data = await presence_service.get_user_presence(int(user_id), local=False)

            # Map Symphony presence to our enum
            status_map = {
                "AVAILABLE": SymphonyPresenceStatus.AVAILABLE,
                "BUSY": SymphonyPresenceStatus.BUSY,
                "AWAY": SymphonyPresenceStatus.AWAY,
                "ON_THE_PHONE": SymphonyPresenceStatus.ON_THE_PHONE,
                "BE_RIGHT_BACK": SymphonyPresenceStatus.BE_RIGHT_BACK,
                "IN_A_MEETING": SymphonyPresenceStatus.IN_A_MEETING,
                "OUT_OF_OFFICE": SymphonyPresenceStatus.OUT_OF_OFFICE,
                "OFF_WORK": SymphonyPresenceStatus.OFF_WORK,
                "OFFLINE": SymphonyPresenceStatus.OFFLINE,
            }

            symphony_status = status_map.get(presence_data.category, SymphonyPresenceStatus.OFFLINE)

            # Map Symphony status to base PresenceStatus
            base_status_map = {
                SymphonyPresenceStatus.AVAILABLE: BasePresenceStatus.ONLINE,
                SymphonyPresenceStatus.BUSY: BasePresenceStatus.DND,
                SymphonyPresenceStatus.ON_THE_PHONE: BasePresenceStatus.DND,
                SymphonyPresenceStatus.IN_A_MEETING: BasePresenceStatus.DND,
                SymphonyPresenceStatus.AWAY: BasePresenceStatus.IDLE,
                SymphonyPresenceStatus.BE_RIGHT_BACK: BasePresenceStatus.IDLE,
                SymphonyPresenceStatus.OUT_OF_OFFICE: BasePresenceStatus.IDLE,
                SymphonyPresenceStatus.OFF_WORK: BasePresenceStatus.OFFLINE,
                SymphonyPresenceStatus.OFFLINE: BasePresenceStatus.OFFLINE,
            }
            base_status = base_status_map.get(symphony_status, BasePresenceStatus.UNKNOWN)

            user = SymphonyUser(id=user_id)
            return SymphonyPresence(
                user=user,
                status=base_status,
                symphony_status=symphony_status,
            )

        except Exception:  # noqa: BLE001
            return None

    # Symphony's reaction service, which backs the web client. Not in the
    # published API specification; see SymphonyConfig.use_internal_reactions.
    _REACTIONS_PATH = "/maestro/reactions/v1/message"

    @staticmethod
    def _standard_base64_message_id(message_id: str) -> str:
        """Convert a message id to the padded, non-URL-safe form reactions want.

        Symphony hands message ids out URL-safe and unpadded, but the reaction
        service matches on the standard alphabet with padding.
        """
        converted = message_id.replace("-", "+").replace("_", "/")
        return converted + "=" * (-len(converted) % 4)

    # Shortnames are how Slack and the rest of chatom name reactions, so the
    # common ones are translated rather than refused. Install the `emoji`
    # package for the full set.
    _SHORTNAME_FALLBACK: ClassVar[dict[str, str]] = {
        "+1": "\N{THUMBS UP SIGN}",
        "-1": "\N{THUMBS DOWN SIGN}",
        "thumbsup": "\N{THUMBS UP SIGN}",
        "thumbsdown": "\N{THUMBS DOWN SIGN}",
        "eyes": "\N{EYES}",
        "tada": "\N{PARTY POPPER}",
        "rocket": "\N{ROCKET}",
        "heart": "\N{HEAVY BLACK HEART}",
        "white_check_mark": "\N{WHITE HEAVY CHECK MARK}",
        "heavy_check_mark": "\N{HEAVY CHECK MARK}",
        "x": "\N{CROSS MARK}",
        "warning": "\N{WARNING SIGN}",
        "fire": "\N{FIRE}",
        "clap": "\N{CLAPPING HANDS SIGN}",
        "pray": "\N{PERSON WITH FOLDED HANDS}",
        "smile": "\N{SMILING FACE WITH OPEN MOUTH}",
        "laughing": "\N{SMILING FACE WITH OPEN MOUTH AND TIGHTLY-CLOSED EYES}",
        "cry": "\N{CRYING FACE}",
        "100": "\N{HUNDRED POINTS SYMBOL}",
    }

    @classmethod
    def _reaction_emoji(cls, emoji: str | Emoji) -> str:
        """Resolve a reaction to the literal emoji character the service wants.

        Reactions are named by shortname elsewhere in chatom, as Slack does, but
        Symphony answers ``REACTIONS_INVALID_EMOJI`` for anything that is not the
        character, so shortnames are translated here. The optional ``emoji``
        package covers every shortname; without it a small common set is built
        in and anything else has to arrive as the character or as an
        :class:`~chatom.base.Emoji` carrying ``unicode``.
        """
        if isinstance(emoji, Emoji):
            resolved = emoji.unicode or cls._SHORTNAME_FALLBACK.get(emoji.name.strip(":").lower(), "")
            if not resolved:
                raise ValueError(f"Emoji {emoji.name!r} has no unicode value; Symphony reactions need the character itself")
            return resolved

        resolved = (emoji or "").strip()
        if not resolved:
            raise ValueError("Symphony reactions need a non-empty emoji")
        if not resolved.isascii():
            return resolved

        name = resolved.strip(":").lower()
        try:
            import emoji as emoji_lib
        except ImportError:
            pass
        else:
            converted = emoji_lib.emojize(f":{name}:", language="alias")
            if converted != f":{name}:":
                return converted

        converted = cls._SHORTNAME_FALLBACK.get(name)
        if converted:
            return converted
        raise ValueError(
            f"Symphony reactions need the emoji character and {resolved!r} could not be translated; "
            "pass the character itself, an Emoji with unicode set, or install the `emoji` package"
        )

    async def _post_reaction(self, message: str | Message, emoji: str | Emoji | None, channel: str | Channel | None) -> None:
        """Add or remove a reaction through Symphony's internal service.

        Omitting the emoji removes this bot's reaction; the service rejects an
        empty string, so removal has to leave the field out entirely.
        """
        if not self.config.use_internal_reactions:
            raise NotImplementedError(
                "Symphony users can react with emoji, but the public Agent and Pod REST APIs expose no endpoint for a bot "
                "to do so. Set SymphonyConfig.use_internal_reactions to opt in to the internal maestro service, which is "
                "not part of Symphony's published API and may change without notice."
            )
        if self._bdk is None:
            raise RuntimeError("Not connected to Symphony. Call connect() first.")
        _, message_id = await self._resolve_message_id(message, channel)

        payload: dict[str, Any] = {
            "messageId": self._standard_base64_message_id(message_id),
            "timestamp": int(time.time() * 1000),
        }
        if emoji is not None:
            payload["emoji"] = self._reaction_emoji(emoji)

        session_token = await self._bdk._bot_session.session_token
        url = f"{self.config.scheme}://{self.config.host}:{self.config.port}{self._REACTIONS_PATH}"
        request = Request(
            url,
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json", "sessionToken": session_token},
        )

        def _send() -> None:
            with urlopen(request, timeout=self.config.timeout) as response:
                response.read()

        try:
            await asyncio.to_thread(_send)
        except HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise RuntimeError(f"Symphony reaction request failed ({exc.code}): {detail}") from exc

    async def add_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Add a reaction to a message.

        Note: Symphony doesn't support reactions in the same way.
        This raises NotImplementedError.

        Args:
            message: The message to react to (ID string or Message object).
            emoji: The emoji.
            channel: The stream containing the message (not used).

        Raises:
            NotImplementedError: Unless ``use_internal_reactions`` is set.
        """
        await self._post_reaction(message, emoji, channel)

    async def remove_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        """Remove a reaction from a message.

        Note: Symphony doesn't support reactions.

        Args:
            message: The message to remove reaction from (ID string or Message object).
            emoji: The emoji to remove.
            channel: The stream containing the message (not used).

        Raises:
            NotImplementedError: Unless ``use_internal_reactions`` is set.
        """
        # The service rejects an empty emoji, so removal omits the field.
        await self._post_reaction(message, None, channel)

    async def fetch_reactions(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> list[ReactionEvent]:
        """Fetch the reactions on a message.

        Args:
            message: The message to read reactions from (ID string or Message object).
            channel: The stream containing the message (not used).

        Returns:
            One added-reaction event per user and emoji, oldest first.

        Raises:
            NotImplementedError: Unless ``use_internal_reactions`` is set.
        """
        if not self.config.use_internal_reactions:
            raise NotImplementedError(
                "Symphony's public Agent and Pod REST APIs expose no endpoint for a bot to read reactions. Set "
                "SymphonyConfig.use_internal_reactions to opt in to the internal maestro service, which is not part of "
                "Symphony's published API and may change without notice."
            )
        if self._bdk is None:
            raise RuntimeError("Not connected to Symphony. Call connect() first.")
        message_id = message.id if isinstance(message, Message) else message

        session_token = await self._bdk._bot_session.session_token
        url = f"{self.config.scheme}://{self.config.host}:{self.config.port}{self._REACTIONS_PATH}"
        request = Request(
            f"{url}?initialMessageId={quote(self._standard_base64_message_id(message_id), safe='')}",
            headers={"Accept": "application/json", "sessionToken": session_token},
        )

        def _get() -> dict:
            with urlopen(request, timeout=self.config.timeout) as response:
                return json.loads(response.read() or b"{}")

        try:
            found = (await asyncio.to_thread(_get)).get("reactions") or {}
        except HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise RuntimeError(f"Symphony reaction request failed ({exc.code}): {detail}") from exc

        added = sorted((entry["ts"], str(entry["userId"]), emoji) for emoji, entries in found.items() for entry in entries)
        return [
            ReactionEvent(
                user=SymphonyUser(id=user_id),
                emoji=Emoji(unicode=emoji),
                event_type=ReactionEventType.ADDED,
                timestamp=datetime.fromtimestamp(ts / 1000, tz=UTC),
                backend=self.name,
            )
            for ts, user_id, emoji in added
        ]

    def mention_user(self, user: User) -> str:
        """Format a user mention for Symphony.

        Args:
            user: The user to mention.

        Returns:
            Symphony user mention format (<mention uid="..."/>).
        """
        if isinstance(user, SymphonyUser):
            return _mention_user(user)
        # For base User, use ID as user_id
        return f'<mention uid="{user.id}"/>'

    def mention_channel(self, channel: Channel) -> str:
        """Format a channel mention for Symphony.

        Symphony doesn't have channel mentions in the same way.
        Returns the channel name.

        Args:
            channel: The channel to mention.

        Returns:
            The channel name.
        """
        if isinstance(channel, SymphonyChannel):
            return channel.name or channel.stream_id or channel.id
        return channel.name or channel.id

    def mention_here(self) -> str:
        """Format an @here mention for Symphony.

        Symphony doesn't have an @here equivalent.
        Returns an empty string (no-op).

        Returns:
            Empty string (Symphony doesn't support @here).
        """
        return ""

    def mention_everyone(self) -> str:
        """Format an @everyone mention for Symphony.

        Uses Symphony's mention all users tag.

        Returns:
            Symphony MessageML mention all tag.
        """
        return '<mention uid="all"/>'

    def mention_channel_all(self) -> str:
        """Format an @channel mention for Symphony.

        Symphony uses the same tag for all broadcast mentions.

        Returns:
            Symphony MessageML mention all tag.
        """
        return '<mention uid="all"/>'

    # Additional Symphony-specific methods

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Create a direct message (IM) or multi-party IM.

        Args:
            users: List of users to include in the DM (ID strings or User objects).
                   The calling bot is implicitly included in the conversation.

        Returns:
            The stream ID of the created DM.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        try:
            stream_service = self._bdk.streams()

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

            # Convert string IDs to int for Symphony API
            int_user_ids = [int(uid) for uid in user_ids]

            # Use the underlying v1/im/create API which supports both 1:1 IMs and MIMs
            # The caller (bot) is implicitly included as a participant
            # Note: create_im_admin requires admin privileges and excludes the caller
            uid_list = UserIdList(value=int_user_ids) if UserIdList is not None else int_user_ids
            stream = await stream_service._streams_api.v1_im_create_post(
                uid_list=uid_list,
                session_token=await stream_service._auth_session.session_token,
            )

            return stream.id

        except Exception as e:
            raise RuntimeError(f"Failed to create DM: {e}") from e

    async def create_im(self, users: list[str | User]) -> str | None:
        """Create an instant message (IM) or multi-party IM.

        This is an alias for create_dm, using Symphony's terminology.

        Args:
            users: List of users to include in the IM (ID strings or User objects).

        Returns:
            The stream ID of the created IM.
        """
        return await self.create_dm(users)

    async def create_channel(
        self,
        name: str,
        description: str = "",
        public: bool = False,
        **kwargs: Any,
    ) -> str | None:
        """Create a room (chat room).

        Args:
            name: The room name.
            description: The room description.
            public: Whether the room is public.
            **kwargs: Additional options:
                - read_only: Whether the room is read-only.

        Returns:
            The stream ID of the created room.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        try:
            stream_service = self._bdk.streams()
            read_only = kwargs.get("read_only", False)

            # Create V3RoomAttributes with proper fields
            room_attrs = V3RoomAttributes(
                name=name,
                description=description,
                public=public,
                read_only=read_only,
            )

            room = await stream_service.create_room(room_attrs)

            return room.room_system_info.id

        except Exception as e:
            raise RuntimeError(f"Failed to create room: {e}") from e

    async def create_room(
        self,
        name: str,
        description: str = "",
        public: bool = False,
        **kwargs: Any,
    ) -> str | None:
        """Create a room (chat room).

        This is an alias for create_channel, using Symphony's terminology.

        Args:
            name: The room name.
            description: The room description.
            public: Whether the room is public.
            **kwargs: Additional options:
                - read_only: Whether the room is read-only.

        Returns:
            The stream ID of the created room.
        """
        return await self.create_channel(name, description, public, **kwargs)

    async def get_bot_info(self) -> User | None:
        """Get information about the connected bot user.

        Returns:
            The bot's User object.
        """
        if self._bdk is None:
            return None

        try:
            session = await self._bdk.sessions().get_session()
            return SymphonyUser(
                id=str(session.id),
                name=session.display_name or session.username or str(session.id),
                handle=session.username or str(session.id),
                email=getattr(session, "email_address", None) or "",
            )
        except Exception:  # noqa: BLE001
            return None

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> "AsyncIterator[Message]":
        """Stream incoming messages in real-time using Symphony datafeed.

        This async generator yields Message objects as they arrive.

        Args:
            channel: Optional stream to filter messages (ID string or Channel object).
            skip_own: If True (default), skip messages sent by the bot itself.
            skip_history: If True (default), skip messages that existed before
                         the stream started. Only yields new messages.

        Yields:
            Message: Each message as it arrives.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")

        # Resolve channel ID if provided
        channel_id: str | None = None
        if channel is not None:
            channel_id = await self._resolve_channel_id(channel)

        if not HAS_SYMPHONY:
            raise RuntimeError("symphony-bdk-python required for streaming")

        # Get bot info for filtering
        bot_info = await self.get_bot_info()
        bot_user_id = str(bot_info.id) if bot_info else None

        # Track when the stream started for skip_history
        stream_start_time = datetime.now(tz=UTC)

        # Create a queue for messages
        message_queue: asyncio.Queue[Message] = asyncio.Queue()
        stop_event = asyncio.Event()

        class MessageCollector(RealTimeEventListener):
            """Internal listener that puts messages into the queue."""

            def __init__(
                self,
                queue: "asyncio.Queue[Message]",
                filter_channel: str | None,
                bot_id: str | None,
                backend: "SymphonyBackend",
                start_time: datetime,
                do_skip_own: bool,
                do_skip_history: bool,
            ):
                self._queue = queue
                self._filter_channel = filter_channel
                self._bot_id = bot_id
                self._backend = backend
                self._start_time = start_time
                self._skip_own = do_skip_own
                self._skip_history = do_skip_history

            async def on_message_sent(self, initiator: V4Initiator, event: V4MessageSent):
                msg = event.message
                if not msg:
                    return

                identifiers = _message_identifiers(msg)
                if identifiers is None:
                    return
                stream_id, message_id = identifiers
                sender_id = str(initiator.user.user_id) if initiator.user else None

                # Skip bot's own messages
                if self._skip_own and sender_id == self._bot_id:
                    return

                # Filter by channel if specified
                if self._filter_channel and stream_id != self._filter_channel:
                    return

                # Extract mentions from data field and resolve to full User objects
                mention_ids_int = SymphonyMessage.extract_mentions_from_data(msg.data)
                # Resolve mention IDs to full SymphonyUser objects (with name/handle)
                mention_users = []
                for uid in mention_ids_int:
                    user = await self._backend._fetch_user_by_id(str(uid))
                    if user:
                        mention_users.append(user)
                    else:
                        # Fallback to just ID if resolution fails
                        mention_users.append(SymphonyUser(id=str(uid)))

                # Parse message timestamp
                msg_timestamp = datetime.fromtimestamp(int(msg.timestamp) / 1000, tz=UTC) if msg.timestamp else datetime.now(tz=UTC)

                # Skip messages from before the stream started
                if self._skip_history and msg_timestamp < self._start_time:
                    return

                # Determine stream type from the stream object
                stream_type_str = getattr(msg.stream, "stream_type", None) or "ROOM"
                try:
                    stream_type = SymphonyStreamType(stream_type_str)
                except ValueError:
                    stream_type = SymphonyStreamType.ROOM

                # Look up the channel for its name, but always keep the stream
                # id: _fetch_channel_by_id can return None (get_stream may fail
                # or be denied), and the message must still carry the channel it
                # came from so downstream consumers know the invoking channel.
                looked_up = await self._backend._fetch_channel_by_id(stream_id)
                channel = SymphonyChannel(
                    id=stream_id,
                    name=(looked_up.name if looked_up else "") or "",
                    stream_type=stream_type,
                )

                # Lookup author to get full info (id AND name)
                author = None
                if sender_id:
                    author = await self._backend._fetch_user_by_id(sender_id)

                # Convert to SymphonyMessage
                symphony_msg = SymphonyMessage(
                    id=message_id,
                    content=msg.message or "",
                    presentation_ml=msg.message or "",
                    author=author,  # Use looked-up author with full info
                    channel=channel,
                    created_at=msg_timestamp,
                    data=msg.data,
                    mentions=list(mention_users),  # List of SymphonyUser objects
                    attachments=_symphony_attachments(getattr(msg, "attachments", None), stream_id, message_id),
                )

                # If we didn't find the author via lookup, use info from initiator
                if author is None and initiator.user:
                    username = getattr(initiator.user, "username", "") or str(initiator.user.user_id)
                    # If username looks like an email, use it as email
                    email = username if "@" in username else ""
                    user = SymphonyUser(
                        id=sender_id or "",
                        name=initiator.user.display_name or str(initiator.user.user_id),
                        handle=username,
                        email=email,
                    )
                    self._backend.users.add(user)
                    symphony_msg.author = user

                await self._queue.put(_attach_reply(symphony_msg, getattr(msg, "parent_message_id", None)))

        collector = MessageCollector(
            message_queue,
            channel_id,
            bot_user_id,
            self,
            stream_start_time,
            skip_own,
            skip_history,
        )

        async with self._datafeed_listener(collector):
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

    @contextlib.asynccontextmanager
    async def _datafeed_listener(self, listener: Any) -> AsyncGenerator[None]:
        """Subscribe a listener to the datafeed for the length of the block.

        The BDK has one datafeed loop, which the message and interaction
        streams share: the first listener starts it and the last one to leave
        stops it.
        """
        datafeed_loop = self._bdk.datafeed()
        datafeed_loop.subscribe(listener)
        if self._datafeed_task is None:
            self._datafeed_task = asyncio.create_task(datafeed_loop.start())
        self._datafeed_listeners += 1
        try:
            yield
        finally:
            datafeed_loop.unsubscribe(listener)
            self._datafeed_listeners -= 1
            if not self._datafeed_listeners:
                datafeed_task, self._datafeed_task = self._datafeed_task, None
                await datafeed_loop.stop()
                datafeed_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await datafeed_task

    async def stream_interactions(
        self,
        channel: str | Channel | None = None,
    ) -> AsyncIterator[Interaction]:
        """Stream Symphony Elements actions, such as a press of a button in a form the bot posted.

        Each is an :class:`~chatom.base.Interaction` whose ``action_id`` is the
        name of the button pressed. Its ``metadata`` holds the id of the form
        (``form_id``) and the values submitted with it (``form_values``).

        Args:
            channel: Optional stream to filter actions (ID string or Channel object).

        Yields:
            Interaction: Each action as it arrives.
        """
        if self._bdk is None:
            raise RuntimeError("Symphony not connected")
        if not HAS_SYMPHONY:
            raise RuntimeError("symphony-bdk-python required for streaming")

        filter_channel = self.normalize_channel_id(await self._resolve_channel_id(channel)) if channel is not None else None
        queue: asyncio.Queue[Interaction] = asyncio.Queue()
        backend = self

        class ActionCollector(RealTimeEventListener):
            """Internal listener that puts Elements actions into the queue."""

            async def on_symphony_elements_action(self, initiator: V4Initiator, event: Any):
                stream_id = event.stream.stream_id
                if filter_channel is not None and backend.normalize_channel_id(stream_id) != filter_channel:
                    return
                values = dict(event.form_values or {})
                user = initiator.user
                # The room's name, as a message from the datafeed has it
                looked_up = await backend._fetch_channel_by_id(stream_id)
                await queue.put(
                    Interaction(
                        type=InteractionType.BUTTON,
                        # Symphony gives the name of the pressed button as the form value `action`
                        action_id=str(values.get("action", "")),
                        user=SymphonyUser(id=str(user.user_id), name=user.display_name or "") if user else None,
                        channel=SymphonyChannel(id=stream_id, name=(looked_up.name if looked_up else "") or ""),
                        message_id=event.form_message_id or "",
                        backend=backend.name,
                        metadata={"form_id": event.form_id, "form_values": values},
                    )
                )

        async with self._datafeed_listener(ActionCollector()):
            while True:
                yield await queue.get()
