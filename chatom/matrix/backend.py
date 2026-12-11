"""Matrix backend implementation using matrix-sdk-python."""

import asyncio
import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from logging import getLogger
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, unquote

from pydantic import Field, PrivateAttr

from ..backend import BackendBase
from ..base import (
    MATRIX_CAPABILITIES,
    BackendCapabilities,
    Channel,
    ChannelType,
    Emoji,
    Message,
    MessageReference,
    MessageType,
    PresenceStatus,
    ReactionEvent,
    ReactionEventType,
    Thread,
    User,
)
from ..format.variant import Format
from .channel import MatrixChannel
from .config import MatrixConfig
from .message import MatrixMessage
from .presence import MatrixPresence, MatrixPresenceState
from .user import MatrixUser

__all__ = ("MATRIX_CAPABILITIES", "MatrixBackend")

_log = getLogger(__name__)


def _diff_items(diff: Any) -> list[Any]:
    if hasattr(diff, "values"):
        return list(diff.values)
    if hasattr(diff, "value"):
        return [diff.value]
    return []


def _apply_diff(items: list[Any], diff: Any) -> None:
    """Apply one timeline VectorDiff to a local copy of the timeline."""
    kind = type(diff).__name__.rpartition(".")[2]
    if kind == "APPEND":
        items.extend(diff.values)
    elif kind == "CLEAR":
        items.clear()
    elif kind == "INSERT":
        items.insert(diff.index, diff.value)
    elif kind == "POP_BACK":
        items.pop()
    elif kind == "POP_FRONT":
        items.pop(0)
    elif kind == "PUSH_BACK":
        items.append(diff.value)
    elif kind == "PUSH_FRONT":
        items.insert(0, diff.value)
    elif kind == "REMOVE":
        del items[diff.index]
    elif kind == "RESET":
        items[:] = diff.values
    elif kind == "SET":
        items[diff.index] = diff.value
    elif kind == "TRUNCATE":
        del items[diff.length :]


def _event_json(item: Any) -> tuple[Any, dict] | None:
    """Return the timeline event and its decrypted JSON, once the server has echoed it."""
    event = item.as_event()
    if event is None or not event.is_remote or not event.event_or_transaction_id.is_EVENT_ID():
        return None
    info = event.lazy_provider.debug_info()
    if not info.original_json:
        return None
    raw = json.loads(info.original_json)
    # The timeline keeps the original event's JSON for an edited message, so
    # take the content of its latest edit, which carries m.new_content.
    edit = json.loads(info.latest_edit_json).get("content") or {} if info.latest_edit_json else {}
    if edit.get("m.new_content"):
        raw["content"] = edit
    return event, raw


class _Listener:
    """Forward callbacks from matrix-sdk threads to the backend's event loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, handler, *args):
        self._loop = loop
        self._handler = handler
        self._args = args

    def on_update(self, update: Any) -> None:
        self._loop.call_soon_threadsafe(self._handler, *self._args, update)


class _Room:
    def __init__(self, room: Any, timeline: Any, encrypted: bool):
        self.room = room
        self.timeline = timeline
        self.encrypted = encrypted
        self.items: list[Any] = []
        self.handles: list[Any] = []
        self.send_lock = asyncio.Lock()
        self.awaiting_local: list[asyncio.Future] = []
        self.awaiting_sent: dict[str, asyncio.Future] = {}
        self.threads: dict[str, Any] = {}


# A user link in formatted_body, which is how clients mention someone.
_MATRIX_TO_USER = re.compile(r'https://matrix\.to/#/(@[^"<]+)')
# A mention "pill": a link to a user's matrix.to page whose text is what the body shows.
_MATRIX_PILL = re.compile(r'<a href="https://matrix\.to/#/(@[^"<?]+)[^"]*">(.*?)</a>', re.DOTALL)

# An HTML tag or character reference, which marks content as HTML rather than plain text.
_HTML_MARKUP = re.compile(r"</?[A-Za-z][^>]*>|&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z]+);")
_LIST_TAG = re.compile(r"<(/?)(ul|ol|li)\b([^>]*)>", re.IGNORECASE)


def _plain_lists(content: str) -> str:
    """Replace list tags with one line per item, numbered in ordered lists and indented when nested."""
    lists: list[list] = []

    def replace(match: re.Match[str]) -> str:
        closing, tag, attrs = match.group(1), match.group(2).lower(), match.group(3)
        if tag == "li":
            if closing:
                return ""
            if not lists:
                return "\n- "
            ordered, number = lists[-1]
            lists[-1][1] += 1
            return "\n" + "  " * (len(lists) - 1) + (f"{number}. " if ordered else "- ")
        if closing:
            if lists:
                lists.pop()
            return "" if lists else "\n\n"
        start = re.search(r'start="(\d+)"', attrs)
        lists.append([tag == "ol", int(start.group(1)) if start else 1])
        return ""

    return _LIST_TAG.sub(replace, content)


class MatrixBackend(BackendBase):
    """Matrix client-server backend on matrix-sdk-python, the bindings for matrix-rust-sdk.

    It reads and posts in encrypted and unencrypted rooms. ``store_path`` holds
    the device's encryption keys and the login session, so restarts reuse the
    same device. Set ``recovery_key`` to have a new device restore the
    account's cross-signing identity and sign itself; clients that exclude
    insecure devices only share room keys with signed devices.
    """

    name: ClassVar[str] = "matrix"
    display_name: ClassVar[str] = "Matrix"
    format: ClassVar[Format] = Format.HTML
    mention_pattern: ClassVar[re.Pattern[str] | None] = _MATRIX_TO_USER

    user_class: ClassVar[type] = MatrixUser
    channel_class: ClassVar[type] = MatrixChannel
    presence_class: ClassVar[type] = MatrixPresence

    capabilities: BackendCapabilities | None = MATRIX_CAPABILITIES
    config: MatrixConfig = Field(default_factory=MatrixConfig)

    _client: Any = PrivateAttr(default=None)
    _bot_user_id: str | None = PrivateAttr(default=None)
    _sdk: Any = PrivateAttr(default=None)
    _loop: Any = PrivateAttr(default=None)
    _rooms: dict[str, _Room] = PrivateAttr(default_factory=dict)
    _attaching: set[str] = PrivateAttr(default_factory=set)
    _sync_handle: Any = PrivateAttr(default=None)
    _subscribers: list[asyncio.Queue] = PrivateAttr(default_factory=list)
    _seen: set[str] = PrivateAttr(default_factory=set)
    _reactions: dict[str, set[tuple[str, str]]] = PrivateAttr(default_factory=dict)
    _started_ms: int = PrivateAttr(default=0)

    @property
    def bot_user_id(self) -> str | None:
        """Return authenticated Matrix user ID."""
        return self._bot_user_id

    @property
    def bot_user_name(self) -> str | None:
        """Return localpart of authenticated Matrix user ID."""
        if not self._bot_user_id:
            return None
        return self._bot_user_id.removeprefix("@").partition(":")[0]

    async def connect(self) -> None:
        """Log in or restore the saved session, then start syncing."""
        try:
            import matrix_sdk_python
        except ImportError as exc:
            raise ImportError("matrix-sdk-python is required for the Matrix backend. Install with: pip install matrix-sdk-python") from exc

        if not self.config.homeserver:
            raise ValueError("homeserver is required in MatrixConfig")
        if not self.config.user_id:
            raise ValueError("user_id is required in MatrixConfig")
        if not self.config.store_path:
            raise ValueError("store_path is required in MatrixConfig")

        # The bindings are generated at build time, so type checkers cannot see their members.
        sdk: Any = matrix_sdk_python
        self._sdk = sdk
        self._loop = asyncio.get_running_loop()
        store = Path(self.config.store_path).expanduser()
        store.mkdir(parents=True, exist_ok=True)
        os.chmod(store, 0o700)
        self._client = await (
            sdk.ClientBuilder()
            .homeserver_url(self.config.homeserver)
            .session_paths(str(store / "data"), str(store / "cache"))
            .auto_enable_cross_signing(True)
            .auto_enable_backups(True)
            .build()
        )
        await self._login(store / "session.json")
        await self._client.sync_once_v2(sdk.SyncSettingsV2(timeout_ms=0))
        await self._verify_device()

        self._bot_user_id = self._client.user_id()
        self._started_ms = int(time.time() * 1000)
        for room in self._client.rooms():
            await self._attach(room)
        self._sync_handle = self._client.sync_v2(
            sdk.SyncSettingsV2(timeout_ms=self.config.sync_timeout),
            _Listener(self._loop, self._on_sync),
        )
        self.connected = True

    async def _login(self, session_file: Path) -> None:
        sdk = self._sdk
        if session_file.exists():
            saved = json.loads(session_file.read_text())
            saved["sliding_sync_version"] = sdk.SlidingSyncVersion[saved["sliding_sync_version"]]
            await self._client.restore_session(sdk.Session(**saved))
            return
        if self.config.access_token_str:
            if not self.config.device_id:
                raise ValueError("device_id is required when using access_token")
            session = sdk.Session(
                access_token=self.config.access_token_str,
                refresh_token=None,
                user_id=self.config.user_id,
                device_id=self.config.device_id,
                homeserver_url=self.config.homeserver,
                oauth_data=None,
                sliding_sync_version=sdk.SlidingSyncVersion.NONE,
            )
            await self._client.restore_session(session)
        elif self.config.password_str:
            await self._client.login(self.config.user_id, self.config.password_str, self.config.device_name, self.config.device_id or None)
        else:
            raise ValueError("access_token or password is required in MatrixConfig")

        session = self._client.session()
        saved = {
            "access_token": session.access_token,
            "refresh_token": session.refresh_token,
            "user_id": session.user_id,
            "device_id": session.device_id,
            "homeserver_url": session.homeserver_url,
            "oauth_data": session.oauth_data,
            "sliding_sync_version": session.sliding_sync_version.name,
        }
        session_file.touch(mode=0o600)
        session_file.write_text(json.dumps(saved))

    async def _verify_device(self) -> None:
        encryption = self._client.encryption()
        await encryption.wait_for_e2ee_initialization_tasks()
        if encryption.verification_state() == self._sdk.VerificationState.VERIFIED:
            return
        if self.config.recovery_key_str:
            await encryption.recover(self.config.recovery_key_str)
        if encryption.verification_state() != self._sdk.VerificationState.VERIFIED:
            _log.warning("Matrix device %s is not cross-signed; encrypted rooms may not share keys with it", self._client.device_id())

    async def disconnect(self) -> None:
        """Stop syncing and drop the room listeners."""
        if self._sync_handle is not None:
            self._sync_handle.cancel()
        for state in self._rooms.values():
            for handle in state.handles:
                handle.cancel()
        self._sync_handle = None
        self._rooms = {}
        self._client = None
        self._bot_user_id = None
        self.connected = False

    def _ensure_connected(self) -> None:
        if not self.connected or self._client is None:
            raise ConnectionError("Not connected to Matrix. Call connect() first.")

    @staticmethod
    def _source(value: Any) -> dict:
        if isinstance(value, dict):
            return value
        source = getattr(value, "source", None)
        return source if isinstance(source, dict) else {}

    async def _attach(self, room: Any) -> _Room:
        room_id = room.id()
        if room_id in self._rooms:
            return self._rooms[room_id]
        state = _Room(room, await room.timeline(), await room.is_encrypted())
        self._rooms[room_id] = state
        # Describe the room before listening, so its first messages carry its type.
        await self._describe(state)
        # Dropping a TaskHandle cancels its listener, so keep them for the life of the room.
        state.handles.append(await state.timeline.add_listener(_Listener(self._loop, self._on_timeline, room_id)))
        state.handles.append(await room.subscribe_to_send_queue_updates(_Listener(self._loop, self._on_send_queue, room_id)))
        return state

    def _on_sync(self, response: Any) -> None:
        for room_id in response.rooms.joined:
            if room_id not in self._rooms and room_id not in self._attaching:
                room = self._client.get_room(room_id)
                if room is not None:
                    self._attaching.add(room_id)
                    task = asyncio.ensure_future(self._attach(room))
                    task.add_done_callback(lambda _, room_id=room_id: self._attaching.discard(room_id))
        for room_id in response.rooms.left:
            if (state := self._rooms.pop(room_id, None)) is not None:
                for handle in state.handles:
                    handle.cancel()

    def _on_timeline(self, room_id: str, diffs: list[Any]) -> None:
        state = self._rooms.get(room_id)
        if state is None:
            return
        for diff in diffs:
            _apply_diff(state.items, diff)
            for item in _diff_items(diff):
                self._publish(room_id, item)

    def _publish(self, room_id: str, item: Any) -> None:
        found = _event_json(item)
        if found is None:
            return
        event, raw = found
        self._publish_reactions(room_id, event, raw)
        # An event that fails to decrypt arrives as m.room.encrypted and is
        # replaced in the timeline once its key arrives, so only mark it seen
        # after it parses as a message.
        if raw.get("event_id") in self._seen or event.timestamp < self._started_ms:
            return
        message = self._parse_message_event(raw, room_id)
        if message is None:
            return
        self._seen.add(message.id)
        for queue in self._subscribers:
            queue.put_nowait(message)

    def _publish_reactions(self, room_id: str, event: Any, raw: dict) -> None:
        """Publish the reactions added to or removed from an event since it was last seen.

        The timeline folds m.reaction events into the item they annotate and
        re-sends that item, so changes come from comparing (key, sender) pairs.
        Reactions made before the stream started are not reported as added.
        """
        content = event.content
        current = {(r.key, s.sender_id): s.timestamp for r in content.content.reactions for s in r.senders} if content.is_MSG_LIKE() else {}
        event_id = raw.get("event_id", "")
        previous = self._reactions.get(event_id, set())
        if not current and not previous:
            return
        self._reactions[event_id] = set(current)
        sender = raw.get("sender", "")
        message = MatrixMessage(
            id=event_id,
            author=MatrixUser(id=sender, name=sender, handle=sender) if sender else None,
            channel=self._room_channel(room_id),
            backend="matrix",
        )
        changes = [(pair, ReactionEventType.ADDED, ts) for pair, ts in current.items() if pair not in previous and ts >= self._started_ms]
        changes += [(pair, ReactionEventType.REMOVED, int(time.time() * 1000)) for pair in previous - current.keys()]
        for (key, user_id), event_type, ts in changes:
            reaction = ReactionEvent(
                message=message,
                user=MatrixUser(id=user_id, name=user_id, handle=user_id),
                emoji=Emoji(name=key, unicode=key),
                event_type=event_type,
                timestamp=datetime.fromtimestamp(ts / 1000, tz=UTC),
                backend="matrix",
            )
            for queue in self._subscribers:
                queue.put_nowait(reaction)

    def _on_send_queue(self, room_id: str, update: Any) -> None:
        state = self._rooms.get(room_id)
        if state is None:
            return
        if update.is_NEW_LOCAL_EVENT() and state.awaiting_local:
            state.awaiting_sent[update.transaction_id] = state.awaiting_local.pop(0)
        elif update.is_SENT_EVENT():
            future = state.awaiting_sent.pop(update.transaction_id, None)
            if future is not None and not future.done():
                future.set_result(update.event_id)
        elif update.is_SEND_ERROR():
            future = state.awaiting_sent.pop(update.transaction_id, None)
            if future is not None and not future.done():
                future.set_exception(RuntimeError(f"Matrix send failed: {update.error}"))

    async def _describe(self, state: _Room) -> MatrixChannel:
        """Build and cache the room's channel, counting members from the local store.

        A room is a DM when the account lists it in m.direct, which Element
        does when the bot accepts a direct chat. The room summary's member
        counts read 0 on matrix.org, so joined members are counted instead.
        """
        room = state.room
        members = await room.members_no_sync()
        joined = 0
        while chunk := members.next_chunk(100):
            joined += sum(1 for member in chunk if member.membership.is_JOIN())
        if not await room.is_direct():
            channel_type = ChannelType.PRIVATE
        else:
            channel_type = ChannelType.GROUP if joined > 2 else ChannelType.DIRECT
        channel = MatrixChannel(
            id=room.id(),
            name=room.display_name() or room.id(),
            topic=room.topic() or "",
            canonical_alias=room.canonical_alias() or "",
            encrypted=state.encrypted,
            member_count=joined,
            channel_type=channel_type,
        )
        self.channels.add(channel)
        return channel

    async def list_channels(self) -> list[Channel]:
        """List the rooms the bot has joined."""
        channels = []
        for room_id, state in list(self._rooms.items()):
            cached = self.channels.get_by_id(room_id)
            channels.append(cached if isinstance(cached, MatrixChannel) else await self._describe(state))
        return channels

    def _room_channel(self, room_id: str) -> MatrixChannel:
        """Return the cached channel for a room, which carries its type, or a bare one."""
        cached = self.channels.get_by_id(room_id)
        return cached if isinstance(cached, MatrixChannel) else MatrixChannel(id=room_id, name=room_id)

    async def _room_state(self, channel: str | Channel) -> _Room:
        room_id = await self._resolve_channel_id(channel)
        if room_id.startswith("#"):
            resolved = await self._client.resolve_room_alias(room_id)
            room_id = resolved.room_id if resolved else room_id
        state = self._rooms.get(room_id)
        if state is None:
            room = self._client.get_room(room_id)
            if room is None:
                raise ValueError(f"Not joined to Matrix room {room_id}")
            state = await self._attach(room)
        return state

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> MatrixUser | None:
        """Fetch a Matrix profile by MXID, or search cached profiles."""
        self._ensure_connected()
        if isinstance(identifier, MatrixUser):
            return identifier
        if identifier is not None and hasattr(identifier, "id"):
            id = str(identifier.id)
        elif isinstance(identifier, str) and not id:
            id = identifier

        cached = self.users.lookup(id=id, name=name, handle=handle, email=email)
        if cached:
            return cached if isinstance(cached, MatrixUser) else MatrixUser.model_validate(cached.model_dump())
        if not id and handle:
            id = self._user_id_for(handle)
        if not id:
            return None
        try:
            profile = await self._client.get_profile(id)
        except Exception:  # noqa: BLE001
            return None
        display_name = profile.display_name or id
        user = MatrixUser(id=id, name=display_name, display_name=display_name, handle=id, avatar_mxc=profile.avatar_url or "")
        self.users.add(user)
        return user

    def _user_id_for(self, handle: str) -> str | None:
        """The MXID for a handle, on the bot's homeserver when the handle names none."""
        localpart = handle.strip().removeprefix("@")
        if not localpart or any(char.isspace() for char in localpart):
            return None
        if ":" in localpart:
            return f"@{localpart}"
        server = (self._bot_user_id or self.config.user_id or "").partition(":")[2]
        return f"@{localpart}:{server}" if server else None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> MatrixChannel | None:
        """Fetch a joined Matrix room by room ID, alias, or name."""
        self._ensure_connected()
        if isinstance(identifier, MatrixChannel):
            return identifier
        if identifier is not None and hasattr(identifier, "id"):
            id = str(identifier.id)
        elif isinstance(identifier, str) and not id:
            id = identifier
        if id:
            try:
                return await self._describe(await self._room_state(id))
            except ValueError:
                return None
        if name:
            cached = self.channels.lookup(name=name)
            return cached if isinstance(cached, MatrixChannel) else None
        return None

    async def is_channel_member(self, channel: str | Channel, user: str | User) -> bool:
        """Return whether ``user`` has joined a room."""
        self._ensure_connected()
        user_id = user.id if isinstance(user, User) else user
        try:
            member = await (await self._room_state(channel)).room.member(user_id)
        except Exception:  # noqa: BLE001
            return False
        return member.membership.is_JOIN()

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        """Fetch a room's joined members, loading the member list from the server."""
        self._ensure_connected()
        channel = await self.fetch_channel(identifier, id=id, name=name)
        if channel is None:
            return []
        members = await (await self._room_state(channel.id)).room.members()
        users: list[User] = []
        while chunk := members.next_chunk(100):
            for member in chunk:
                if member.membership.is_JOIN():
                    shown = member.display_name or member.user_id
                    users.append(
                        MatrixUser(id=member.user_id, name=shown, display_name=shown, handle=member.user_id, avatar_mxc=member.avatar_url or "")
                    )
        return users

    def _parse_message_event(self, event: Any, room_id: str) -> MatrixMessage | None:
        source = self._source(event)
        event_type = source.get("type") or getattr(event, "type", "m.room.message")
        if event_type != "m.room.message":
            return None
        content = source.get("content") or {}
        body = content.get("body", getattr(event, "body", ""))
        event_id = source.get("event_id") or getattr(event, "event_id", "")
        sender = source.get("sender") or getattr(event, "sender", "")
        timestamp = source.get("origin_server_ts") or getattr(event, "server_timestamp", None)
        created_at = None
        if timestamp is not None:
            created_at = datetime.fromtimestamp(float(timestamp) / 1000, tz=UTC)

        relation = content.get("m.relates_to") or {}
        reply_event_id = (relation.get("m.in_reply_to") or {}).get("event_id")
        thread_id = relation.get("event_id") if relation.get("rel_type") == "m.thread" else None
        new_content = content.get("m.new_content") if relation.get("rel_type") == "m.replace" else None
        if new_content:
            body = new_content.get("body", body)
        shown = new_content or content
        # Clients that follow intentional mentions list them in m.mentions;
        # older ones only link the user with a matrix.to URL in formatted_body.
        mentioned = (shown.get("m.mentions") or {}).get("user_ids") or _MATRIX_TO_USER.findall(shown.get("formatted_body", ""))
        mentions = [MatrixUser(id=user_id, name=user_id, handle=user_id) for user_id in dict.fromkeys(mentioned)]
        mention_texts: dict[str, str] = {}
        for user_id, text in _MATRIX_PILL.findall(shown.get("formatted_body", "")):
            mention_texts.setdefault(unquote(user_id), html.unescape(re.sub(r"<[^>]+>", "", text)))

        message = MatrixMessage(
            id=event_id,
            content=body,
            formatted_content=shown.get("formatted_body", ""),
            mention_texts={user.id: mention_texts[user.id] for user in mentions if mention_texts.get(user.id)},
            author=MatrixUser(id=sender, name=sender, handle=sender) if sender else None,
            mentions=mentions,
            channel=self._room_channel(room_id),
            thread=Thread(id=thread_id) if thread_id else None,
            reference=(MessageReference(message_id=reply_event_id, channel_id=room_id) if reply_event_id else None),
            message_type=MessageType.REPLY if reply_event_id else MessageType.DEFAULT,
            created_at=created_at,
            is_edited=bool(new_content),
            msgtype=shown.get("msgtype", "m.text"),
            event_type=event_type,
            transaction_id=(source.get("unsigned") or {}).get("transaction_id", ""),
            relates_to=relation,
            backend="matrix",
            raw=source,
        )
        _, fallback = message.split_reply_quote(body)
        if fallback and reply_event_id:
            quoted = "\n".join(line[1:].removeprefix(" ") for line in fallback.split("\n"))
            quoted_sender = re.match(r"<(@[^>\s]+)> ?", quoted)
            message.reply_to = MatrixMessage(
                id=reply_event_id,
                content=quoted[quoted_sender.end() :] if quoted_sender else quoted,
                author=MatrixUser(id=quoted_sender[1], name=quoted_sender[1], handle=quoted_sender[1]) if quoted_sender else None,
                channel=message.channel,
                backend="matrix",
            )
        return message

    async def fetch_replied_message(self, message: Message) -> Message | None:
        """Return the replied-to message, from the reply fallback or the room's loaded timeline."""
        if message.reply_to is not None or message.reference is None:
            return message.reply_to
        state = self._rooms.get(message.reference.channel_id or message.channel_id)
        if state is None:
            return None
        for item in state.items:
            found = _event_json(item)
            if found and found[1].get("event_id") == message.reference.message_id:
                return self._parse_message_event(found[1], state.room.id())
        return None

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch recent room messages, decrypted, newest first."""
        self._ensure_connected()
        state = await self._room_state(channel)
        room_id = state.room.id()
        at_start = False
        while True:
            messages: list[Message] = []
            for item in reversed(state.items):
                found = _event_json(item)
                message = self._parse_message_event(found[1], room_id) if found else None
                if message is not None:
                    messages.append(message)
            filtered = self._filter_message_bounds(messages, before, after)
            if len(filtered) >= limit or at_start:
                return filtered[:limit]
            at_start = await state.timeline.paginate_backwards(max(limit, 1))
            # Let the timeline listener apply the page before reading the items again.
            await asyncio.sleep(0)

    @staticmethod
    def _filter_message_bounds(
        messages: list[Message],
        before: str | Message | datetime | None,
        after: str | Message | datetime | None,
    ) -> list[Message]:
        def bound_id(value: Any) -> str | None:
            if isinstance(value, Message):
                return value.id
            return value if isinstance(value, str) else None

        before_id = bound_id(before)
        after_id = bound_id(after)
        if before_id and any(message.id == before_id for message in messages):
            messages = messages[next(i for i, message in enumerate(messages) if message.id == before_id) :]
        if after_id and any(message.id == after_id for message in messages):
            messages = messages[: next(i for i, message in enumerate(messages) if message.id == after_id) + 1]
        if isinstance(before, datetime):
            messages = [message for message in messages if message.created_at and message.created_at <= before]
        if isinstance(after, datetime):
            messages = [message for message in messages if message.created_at and message.created_at >= after]
        return messages

    @staticmethod
    def _plain_fallback(content: str) -> str:
        """Return the text of HTML content, keeping its line and paragraph breaks, list items, and table rows."""
        text = re.sub(r"<br\s*/?>", "\n", content, flags=re.IGNORECASE)
        text = _plain_lists(text)
        text = re.sub(r"</t[dh]>\s*(?=<t[dh]\b)", " | ", text, flags=re.IGNORECASE)
        text = re.sub(r"</tr>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</(?:p|div|blockquote|pre|h[1-6]|table)>", "\n\n", text, flags=re.IGNORECASE)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    @staticmethod
    def _translate_mentions(content: str) -> str:
        """Translate generic HTML mention nodes to Matrix matrix.to links."""

        def user_replacement(match: re.Match[str]) -> str:
            user_id, label = match.groups()
            href = f"https://matrix.to/#/{quote(html.unescape(user_id), safe=':@')}"
            return f'<a href="{href}">{label}</a>'

        def channel_replacement(match: re.Match[str]) -> str:
            channel_id, label = match.groups()
            href = f"https://matrix.to/#/{quote(html.unescape(channel_id), safe=':!#')}"
            return f'<a href="{href}">{label}</a>'

        content = re.sub(
            r'<span class="mention" data-user-id="([^"]+)">(.*?)</span>',
            user_replacement,
            content,
        )
        return re.sub(
            r'<span class="channel-mention" data-channel-id="([^"]+)">(.*?)</span>',
            channel_replacement,
            content,
        )

    def _message_content(self, content: str, formatted: bool = True) -> dict:
        # Content with no tags or entities is plain text; as HTML its newlines would collapse.
        if not formatted or not _HTML_MARKUP.search(content):
            return {"msgtype": "m.text", "body": content}
        content = self._translate_mentions(content)
        payload = {
            "msgtype": "m.text",
            "body": self._plain_fallback(content),
            "format": "org.matrix.custom.html",
            "formatted_body": content,
        }
        # Clients notify the users listed in m.mentions; without it they fall
        # back to matching display names in the body.
        user_ids = list(dict.fromkeys(unquote(user_id) for user_id in _MATRIX_TO_USER.findall(content)))
        if user_ids:
            payload["m.mentions"] = {"user_ids": user_ids}
        return payload

    def _content(self, content: str, formatted: bool) -> Any:
        payload = self._message_content(content, formatted)
        sdk = self._sdk
        if "formatted_body" not in payload:
            return sdk.message_event_content_new(sdk.MessageType.TEXT(sdk.TextMessageContent(body=payload["body"], formatted=None)))
        message = sdk.message_event_content_from_html(payload["body"], payload["formatted_body"])
        return message.with_mentions(sdk.Mentions(user_ids=(payload.get("m.mentions") or {}).get("user_ids", []), room=False))

    async def _thread_timeline(self, state: _Room, root_id: str) -> Any:
        """Return the room's timeline for one thread, created on first use."""
        timeline = state.threads.get(root_id)
        if timeline is None:
            # The package does not export this enum at its top level.
            from matrix_sdk_python._generated.matrix_sdk_ui import TimelineReadReceiptTracking

            sdk = self._sdk
            timeline = await state.room.timeline_with_configuration(
                sdk.TimelineConfiguration(
                    focus=sdk.TimelineFocus.THREAD(root_event_id=root_id),
                    filter=sdk.TimelineFilter.ALL(),
                    internal_id_prefix=None,
                    date_divider_mode=sdk.DateDividerMode.DAILY,
                    track_read_receipts=TimelineReadReceiptTracking.DISABLED,
                    report_utds=False,
                )
            )
            state.threads[root_id] = timeline
        return timeline

    async def read_thread(
        self,
        channel: str | Channel,
        thread_id: str,
        limit: int = 100,
    ) -> AsyncIterator[Message]:
        """Yield a thread's root message and its replies, oldest first.

        The room's main timeline includes threaded events, so this pages it
        back until the root appears and keeps the events that relate to it.
        """
        self._ensure_connected()
        state = await self._room_state(channel)
        room_id = state.room.id()
        at_start = False
        while True:
            messages = [message for item in state.items if (found := _event_json(item)) and (message := self._parse_message_event(found[1], room_id))]
            if at_start or any(message.id == thread_id for message in messages):
                break
            at_start = await state.timeline.paginate_backwards(100)
            # Let the timeline listener apply the page before reading the items again.
            await asyncio.sleep(0)
        thread = [message for message in messages if message.id == thread_id or (message.thread and message.thread.id == thread_id)]
        for message in thread[:limit]:
            yield message

    async def _send(self, state: _Room, send) -> str:
        """Run a send and wait for the server's event ID from the room's send queue."""
        async with state.send_lock:
            future = self._loop.create_future()
            state.awaiting_local.append(future)
            try:
                await send()
                return await asyncio.wait_for(future, timeout=60)
            finally:
                if future in state.awaiting_local:
                    state.awaiting_local.remove(future)

    async def _send_message(self, channel: str | Channel, content: str, **kwargs: Any) -> MatrixMessage:
        """Send a message, as HTML when it has markup, encrypted when the room is."""
        self._ensure_connected()
        state = await self._room_state(channel)
        payload = self._message_content(content, kwargs.pop("formatted", True))
        message = self._content(content, "formatted_body" in payload)
        thread_id = self._extract_thread_id(kwargs.pop("thread", None)) or kwargs.pop("thread_id", None)
        reply_id = self._extract_reply_to_id(kwargs.pop("reply_to", None))
        # A send on a thread's timeline carries the m.thread relation; the main
        # timeline would make a plain reply to the thread's root.
        timeline = await self._thread_timeline(state, thread_id) if thread_id else state.timeline
        if reply_id:
            event_id = await self._send(state, lambda: timeline.send_reply(message, reply_id))
        else:
            event_id = await self._send(state, lambda: timeline.send(message))
        room_id = state.room.id()
        return MatrixMessage(
            id=event_id,
            content=payload["body"],
            formatted_content=payload.get("formatted_body", ""),
            author=MatrixUser(id=self._bot_user_id or self.config.user_id),
            channel=self._room_channel(room_id),
            thread=Thread(id=thread_id) if thread_id else None,
            reference=(MessageReference(message_id=reply_id, channel_id=room_id) if reply_id else None),
            message_type=MessageType.REPLY if reply_id else MessageType.DEFAULT,
            backend="matrix",
        )

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> MatrixMessage:
        """Replace a message's content, encrypted when the room is."""
        self._ensure_connected()
        room_id, event_id = await self._resolve_message_id(message, channel)
        state = await self._room_state(room_id)
        payload = self._message_content(content, kwargs.pop("formatted", True))
        replacement_id = await self._send(state, lambda: state.room.edit(event_id, self._content(content, "formatted_body" in payload)))
        # Report the original event, not the m.replace event: redacting the
        # replacement would only drop the edit and leave the original visible.
        return MatrixMessage(
            id=event_id,
            replacement_event_id=replacement_id,
            content=payload["body"],
            formatted_content=payload.get("formatted_body", ""),
            author=MatrixUser(id=self._bot_user_id or self.config.user_id),
            channel=self._room_channel(room_id),
            is_edited=True,
            relates_to={"rel_type": "m.replace", "event_id": event_id},
            backend="matrix",
        )

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        """Redact a Matrix event."""
        self._ensure_connected()
        room_id, event_id = await self._resolve_message_id(message, channel)
        state = await self._room_state(room_id)
        await state.room.redact(event_id, None)

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Return the direct room with one user, creating it when there is none.

        Several users always get a new group room. A new room is encrypted and
        listed in the account's m.direct, as Element creates direct chats; the
        invited users join when they accept.
        """
        self._ensure_connected()
        user_ids = [await self._resolve_user_id(user) for user in users]
        if len(user_ids) == 1 and (existing := self._client.get_dm_room(user_ids[0])) is not None:
            return existing.id()
        sdk = self._sdk
        room_id = await self._client.create_room(
            sdk.CreateRoomParameters(
                name=None,
                is_encrypted=True,
                is_direct=True,
                visibility=sdk.RoomVisibility.PRIVATE(),
                preset=sdk.RoomPreset.TRUSTED_PRIVATE_CHAT,
                invite=user_ids,
            )
        )
        room = self._client.get_room(room_id)
        if room is not None:
            await self._attach(room)
            # m.direct may not have synced back yet, and the invitees have not joined.
            channel = self._room_channel(room_id)
            self.channels.add(channel.model_copy(update={"channel_type": ChannelType.GROUP if len(user_ids) > 1 else ChannelType.DIRECT}))
        return room_id

    async def get_bot_info(self) -> MatrixUser | None:
        """Return authenticated Matrix user profile."""
        if not self._bot_user_id:
            return None
        return await self.fetch_user(id=self._bot_user_id)

    async def _presence_request(self, method: str, user_id: str, body: dict | None = None) -> dict:
        """Call the presence endpoint with the session's token; matrix-sdk-python has no presence API."""
        session = self._client.session()
        request = urllib.request.Request(
            f"{session.homeserver_url.rstrip('/')}/_matrix/client/v3/presence/{quote(user_id, safe='')}/status",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {session.access_token}", "Content-Type": "application/json"},
            method=method,
        )

        def call() -> dict:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read() or b"{}")

        return await asyncio.to_thread(call)

    async def get_presence(self, user: str | User) -> MatrixPresence | None:
        """Fetch Matrix presence for a user."""
        self._ensure_connected()
        user_id = await self._resolve_user_id(user)
        try:
            response = await self._presence_request("GET", user_id)
        except (urllib.error.URLError, ValueError):
            return None
        state = MatrixPresenceState(response.get("presence", "offline"))
        return MatrixPresence(
            user=MatrixUser(id=user_id),
            status=state.generic,
            status_text=response.get("status_msg") or "",
            matrix_presence=state,
            currently_active=bool(response.get("currently_active", False)),
            last_active_ago=response.get("last_active_ago") or 0,
        )

    async def set_presence(
        self,
        status: str,
        status_text: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set authenticated Matrix user's presence."""
        self._ensure_connected()
        state = {
            PresenceStatus.ONLINE.value: MatrixPresenceState.ONLINE.value,
            PresenceStatus.IDLE.value: MatrixPresenceState.UNAVAILABLE.value,
            PresenceStatus.DND.value: MatrixPresenceState.UNAVAILABLE.value,
            PresenceStatus.OFFLINE.value: MatrixPresenceState.OFFLINE.value,
            "away": MatrixPresenceState.UNAVAILABLE.value,
        }.get(status, status)
        if state not in {item.value for item in MatrixPresenceState}:
            raise ValueError(f"Unsupported Matrix presence: {status}")
        body = {"presence": state} if status_text is None else {"presence": state, "status_msg": status_text}
        try:
            await self._presence_request("PUT", self._bot_user_id or self.config.user_id, body)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Matrix presence update failed: {exc}") from exc

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncIterator[MatrixMessage]:
        """Yield new room messages, decrypted, as the sync delivers them."""
        async with aclosing(self.stream_events(channel=channel, skip_own=skip_own, skip_history=skip_history)) as events:
            async for event in events:
                if isinstance(event, MatrixMessage):
                    yield event

    async def stream_events(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncGenerator[MatrixMessage | ReactionEvent, None]:
        """Yield new room messages and reaction changes as the sync delivers them."""
        self._ensure_connected()
        channel_id = (await self._room_state(channel)).room.id() if channel is not None else None
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.append(queue)
        try:
            while True:
                event = await queue.get()
                if channel_id and event.channel_id != channel_id:
                    continue
                own_id = event.user_id if isinstance(event, ReactionEvent) else event.author_id
                if skip_own and own_id == self._bot_user_id:
                    continue
                yield event
        except asyncio.CancelledError:
            return
        finally:
            self._subscribers.remove(queue)

    async def listen_for_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
    ) -> AsyncIterator[MatrixMessage]:
        """Compatibility alias for real-time Matrix event listening."""
        async for message in self.stream_messages(channel=channel, skip_own=skip_own):
            yield message
