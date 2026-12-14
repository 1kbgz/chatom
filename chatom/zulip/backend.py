"""Zulip backend implementation."""

import asyncio
import base64
import re
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, ClassVar

from pydantic import Field, PrivateAttr

from ..backend import BackendBase
from ..base import (
    ZULIP_CAPABILITIES,
    Attachment,
    Avatar,
    BackendCapabilities,
    Channel,
    ChannelType,
    Emoji,
    Message,
    MessageReference,
    PresenceStatus,
    Reaction,
    ReactionEvent,
    ReactionEventType,
    Thread,
    User,
)
from ..format.variant import Format
from .channel import ZulipChannel
from .config import ZulipConfig
from .message import QUOTE_AND_REPLY, ZulipMessage
from .presence import ZulipPresence, ZulipPresenceStatus
from .user import ZulipUser

__all__ = ("ZULIP_CAPABILITIES", "ZulipBackend")


# @**Name**, @**Name|id**, and the silent @_**Name** forms of a user mention.
_ZULIP_MENTION = re.compile(r"@_?\*\*(?P<name>[^*|]+?)(?:\|(?P<id>\d+))?\*\*")
_ZULIP_WILDCARDS = {"all", "everyone", "stream", "channel", "topic"}


def _zulip_emoji(name: str, code: str, reaction_type: str) -> Emoji:
    return Emoji(name=name, id=code, is_custom=reaction_type == "realm_emoji")


def _remember(message_channels: OrderedDict[str, Channel | None], message_id: str, channel: Channel | None) -> None:
    """Record a message's channel, keeping the most recent 1000."""
    message_channels[message_id] = channel
    message_channels.move_to_end(message_id)
    if len(message_channels) > 1000:
        message_channels.popitem(last=False)


class ZulipBackend(BackendBase):
    """Backend using Zulip's official synchronous Python client."""

    name: ClassVar[str] = "zulip"
    display_name: ClassVar[str] = "Zulip"
    format: ClassVar[Format] = Format.MARKDOWN
    mention_pattern: ClassVar[re.Pattern[str] | None] = re.compile(r"@\*\*[^*|]+\|([0-9]+)\*\*")

    user_class: ClassVar[type] = ZulipUser
    channel_class: ClassVar[type] = ZulipChannel
    message_class: ClassVar[type] = ZulipMessage
    presence_class: ClassVar[type] = ZulipPresence

    capabilities: BackendCapabilities | None = ZULIP_CAPABILITIES
    config: ZulipConfig = Field(default_factory=ZulipConfig)

    _client: Any = PrivateAttr(default=None)
    _bot_user_id: str | None = PrivateAttr(default=None)
    _bot_user: ZulipUser | None = PrivateAttr(default=None)

    async def _call(self, method: Any, *args: Any, **kwargs: Any) -> dict:
        response = await asyncio.to_thread(method, *args, **kwargs)
        if not isinstance(response, dict):
            raise TypeError("Zulip client returned a non-object response")
        if response.get("result") == "error":
            raise RuntimeError(f"Zulip API error: {response.get('msg', 'unknown error')}")
        return response

    def _ensure_connected(self) -> None:
        if not self.connected or self._client is None:
            raise ConnectionError("Not connected to Zulip. Call connect() first.")

    async def connect(self) -> None:
        """Create the SDK client and verify credentials with ``get_profile``."""
        if self._client is None:
            try:
                import zulip
            except ImportError as exc:
                raise ImportError("zulip is required for the Zulip backend. Install with: pip install zulip") from exc

            if self.config.config_file:
                self._client = zulip.Client(config_file=self.config.config_file, client=self.config.client_name)
            else:
                if not self.config.site or not self.config.email or not self.config.api_key_str:
                    raise ValueError("site, email, and api_key are required when config_file is not set")
                self._client = zulip.Client(
                    site=self.config.site,
                    email=self.config.email,
                    api_key=self.config.api_key_str,
                    client=self.config.client_name,
                    insecure=self.config.insecure,
                )

        profile = await self._call(self._client.get_profile)
        self._bot_user = self._user_from_api(profile)
        self._bot_user_id = self._bot_user.id
        self.users.add(self._bot_user)
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False
        self._client = None
        self._bot_user = None
        self._bot_user_id = None

    @staticmethod
    def _user_from_api(data: dict) -> ZulipUser:
        email = data.get("email", data.get("delivery_email", "")) or ""
        avatar_url = data.get("avatar_url") or ""
        return ZulipUser(
            id=str(data.get("user_id", data.get("id", ""))),
            name=data.get("full_name", data.get("name", "")) or "",
            display_name=data.get("full_name", data.get("name", "")) or "",
            handle=email.split("@", 1)[0] if email else "",
            email=email,
            avatar=Avatar(url=avatar_url) if avatar_url else None,
            is_bot=bool(data.get("is_bot", False)),
            role=data.get("role"),
            is_active=bool(data.get("is_active", True)),
            is_admin=bool(data.get("is_admin", False)),
            is_owner=bool(data.get("is_owner", False)),
            timezone=data.get("timezone", "") or "",
        )

    async def fetch_user(
        self,
        identifier: str | User | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        email: str | None = None,
        handle: str | None = None,
    ) -> ZulipUser | None:
        self._ensure_connected()
        if isinstance(identifier, ZulipUser):
            id = identifier.id
        elif isinstance(identifier, User):
            id = identifier.id or id
        elif identifier is not None:
            id = str(identifier)

        if id:
            cached = self.users.get_by_id(id)
            if isinstance(cached, ZulipUser):
                return cached
            if not id.isdigit():
                return None
            response = await self._call(self._client.get_user_by_id, int(id))
            data = response.get("user")
            if data:
                user = self._user_from_api(data)
                self.users.add(user)
                return user
            return None

        response = await self._call(self._client.get_users)
        users = response.get("members", response.get("users", []))
        for data in users:
            user = self._user_from_api(data)
            self.users.add(user)
            if email and user.email.casefold() == email.casefold():
                return user
            if handle and user.handle.casefold() == handle.lstrip("@").casefold():
                return user
            if name and user.name.casefold() == name.casefold():
                return user
        return None

    async def list_channels(self) -> list[Channel]:
        """List the channels (streams) the bot is subscribed to."""
        self._ensure_connected()
        response = await self._call(self._client.get_subscriptions)
        channels = []
        for data in response.get("subscriptions", []):
            channel = ZulipChannel.from_api(data)
            self.channels.add(channel)
            channels.append(channel)
        return channels

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> ZulipChannel | None:
        self._ensure_connected()
        if isinstance(identifier, Channel):
            id = identifier.id or id
            name = identifier.name or name
        elif identifier is not None:
            id = str(identifier)

        if id:
            cached = self.channels.get_by_id(id)
            if isinstance(cached, ZulipChannel):
                return cached

        response = await self._call(self._client.get_streams, include_all_active=True, include_default=True)
        for data in response.get("streams", []):
            channel = ZulipChannel.from_api(data)
            self.channels.add(channel)
            if id and channel.id == id:
                return channel
            if name and channel.name.casefold() == name.casefold():
                return channel
        return None

    async def is_channel_member(self, channel: str | Channel, user: str | User) -> bool:
        """Return whether ``user`` is subscribed to a stream, or is a recipient of a DM."""
        self._ensure_connected()
        user_id = user.id if isinstance(user, User) else user
        channel_id = await self._resolve_channel_id(channel)
        if channel_id.startswith("dm:"):
            return user_id in channel_id[3:].split(",")
        if not channel_id.isdigit():
            stream = await self.fetch_channel(name=channel_id)
            if stream is None:
                return False
            channel_id = stream.id
        response = await self._call(self._client.call_endpoint, f"streams/{channel_id}/members", "GET")
        return user_id in {str(member) for member in response.get("subscribers", [])}

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        """Fetch a stream's subscribers, or a DM's recipients and the bot."""
        self._ensure_connected()
        key = identifier.id if isinstance(identifier, Channel) else identifier or id
        if key and key.startswith("dm:"):
            user_ids = [*key[3:].split(","), *([self._bot_user_id] if self._bot_user_id else [])]
        else:
            channel = await self.fetch_channel(identifier, id=id, name=name)
            if channel is None:
                return []
            response = await self._call(self._client.call_endpoint, f"streams/{channel.id}/members", "GET")
            user_ids = [str(member) for member in response.get("subscribers", [])]
        if any(self.users.get_by_id(user_id) is None for user_id in user_ids):
            # One call loads every user, rather than one call per subscriber.
            response = await self._call(self._client.get_users)
            for data in response.get("members", response.get("users", [])):
                self.users.add(self._user_from_api(data))
        return [self.users.get_by_id(user_id) or ZulipUser(id=user_id, name="") for user_id in user_ids]

    async def create_dm(self, users: list[str | User]) -> str | None:
        """Return the DM channel ID for these users; Zulip starts the conversation with its first message."""
        self._ensure_connected()
        user_ids = {await self._resolve_user_id(user) for user in users} - {self._bot_user_id}
        return "dm:" + ",".join(sorted(user_ids))

    @staticmethod
    def _topic_thread(channel: ZulipChannel, topic: str) -> Thread:
        return Thread(id=f"{channel.id}:{topic}", name=topic, parent_channel=channel)

    def _direct_channel(self, recipients: list[dict]) -> ZulipChannel:
        users = [self._user_from_api(item) for item in recipients]
        if self._bot_user_id:
            users = [user for user in users if user.id != self._bot_user_id]
        channel_id = "dm:" + ",".join(sorted(user.id for user in users))
        channel_type = ChannelType.DIRECT if len(users) == 1 else ChannelType.GROUP
        return ZulipChannel(id=channel_id, name=", ".join(user.name for user in users), channel_type=channel_type, users=users)

    async def _resolve_named_mentions(self, message: ZulipMessage) -> None:
        """Look up @**Name** mentions that the user cache could not resolve."""
        known = set(message.mention_texts.values())
        for match in _ZULIP_MENTION.finditer(message.content):
            if match["id"] or match.group(0) in known or match["name"].casefold() in _ZULIP_WILDCARDS:
                continue
            user = await self.fetch_user(name=match["name"])
            if user is not None and user.id not in message.mention_texts:
                message.mention_texts[user.id] = match.group(0)
                message.mentions.append(user)
                known.add(match.group(0))

    def _message_from_api(self, data: dict) -> ZulipMessage:
        message_type = data.get("type", "stream")
        author = self._user_from_api(
            {
                "user_id": data.get("sender_id", ""),
                "full_name": data.get("sender_full_name", ""),
                "email": data.get("sender_email", ""),
                "avatar_url": data.get("avatar_url", ""),
            }
        )
        self.users.add(author)

        topic = data.get("topic", data.get("subject", "")) or ""
        if message_type in ("stream", "channel"):
            channel = ZulipChannel(
                id=str(data.get("stream_id", "")),
                name=data.get("display_recipient", "") if isinstance(data.get("display_recipient"), str) else "",
            )
            thread = self._topic_thread(channel, topic)
        else:
            recipients = data.get("display_recipient", [])
            channel = self._direct_channel(recipients if isinstance(recipients, list) else [])
            thread = None
        self.channels.add(channel)

        grouped_reactions: dict[tuple[str, str, str], list[ZulipUser]] = {}
        for item in data.get("reactions", []) or []:
            key = (item.get("emoji_name", ""), item.get("emoji_code", ""), item.get("reaction_type", ""))
            grouped_reactions.setdefault(key, []).append(self._user_from_api(item))
        reactions = [
            Reaction(emoji=_zulip_emoji(name, code, reaction_type), count=len(users), users=users)
            for (name, code, reaction_type), users in grouped_reactions.items()
        ]

        timestamp = data.get("timestamp")
        created_at = datetime.fromtimestamp(timestamp, tz=UTC) if timestamp is not None else None
        content = data.get("content", "") or ""
        is_html = data.get("content_type") == "text/html"
        flags = data.get("flags", []) or []
        # Zulip flags belong to the user making the request, which here is
        # always the bot, so "mentioned" means the bot itself was mentioned.
        mentions: list[User] = [self._bot_user] if "mentioned" in flags and self._bot_user is not None else []
        mention_texts: dict[str, str] = {}
        # A quote-and-reply's silent mention of the quoted author is not the sender mentioning anyone.
        quoted = QUOTE_AND_REPLY.match(content)
        for match in _ZULIP_MENTION.finditer(content, quoted.end() if quoted else 0):
            user = self.users.get_by_id(match["id"]) if match["id"] else self.users.lookup(name=match["name"])
            if match["id"] and user is None:
                user = ZulipUser(id=match["id"], name=match["name"])
            if user is not None and user.id not in mention_texts:
                mention_texts[user.id] = match.group(0)
                if all(known.id != user.id for known in mentions):
                    mentions.append(user)
        reply_id = re.search(r"/near/(\d+)", quoted["link"]) if quoted else None
        reply_to = None
        if quoted:
            quoted_author = self.users.get_by_id(quoted["user_id"]) if quoted["user_id"] else self.users.lookup(name=quoted["name"])
            reply_to = ZulipMessage(
                id=reply_id.group(1) if reply_id else "",
                content=quoted["quote"],
                author=quoted_author or ZulipUser(id=quoted["user_id"] or "", name=quoted["name"]),
                channel=channel,
                backend="zulip",
            )
        return ZulipMessage(
            id=str(data.get("id", "")),
            content=content,
            reply_to=reply_to,
            reference=MessageReference(message_id=reply_id.group(1), channel_id=channel.id) if reply_id else None,
            formatted_content=content if is_html else "",
            mention_texts=mention_texts,
            author=author,
            channel=channel,
            thread=thread,
            created_at=created_at,
            is_edited=bool(data.get("last_edit_timestamp") or data.get("edit_history")),
            backend="zulip",
            raw=data,
            topic=topic,
            recipient_id=data.get("recipient_id"),
            sender_email=data.get("sender_email", "") or "",
            client=data.get("client", "") or "",
            flags=flags,
            mentions=mentions,
            zulip_reactions=data.get("reactions", []) or [],
            reactions=reactions,
        )

    @staticmethod
    def _bound_id(value: str | Message | datetime | None) -> str | None:
        if value is None or isinstance(value, datetime):
            return None
        return value.id if isinstance(value, Message) else str(value)

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | Message | datetime | None = None,
        after: str | Message | datetime | None = None,
    ) -> list[Message]:
        """Fetch channel history and return newest messages first."""
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel)
        before_id = self._bound_id(before)
        after_id = self._bound_id(after)
        forward = bool(after_id and not before_id)
        if channel_id.startswith("dm:"):
            recipients = [int(value) if value.isdigit() else value for value in channel_id[3:].split(",") if value]
            narrow = [{"operator": "dm", "operand": recipients}]
        else:
            narrow = [{"operator": "channel", "operand": int(channel_id) if channel_id.isdigit() else channel_id}]

        def within_bounds(messages: list[Message]) -> list[Message]:
            if after_id:
                messages = [message for message in messages if int(message.id) > int(after_id)]
            if before_id:
                messages = [message for message in messages if int(message.id) < int(before_id)]
            if isinstance(after, datetime):
                after_dt = after if after.tzinfo else after.replace(tzinfo=UTC)
                messages = [message for message in messages if message.created_at and message.created_at >= after_dt]
            if isinstance(before, datetime):
                before_dt = before if before.tzinfo else before.replace(tzinfo=UTC)
                messages = [message for message in messages if message.created_at and message.created_at <= before_dt]
            return messages

        # Page from the anchor until enough messages fall inside the requested
        # range; a single request returns `limit` rows before any filtering.
        anchor: Any = before_id or after_id or "newest"
        collected: dict[str, Message] = {}
        matching: list[Message] = []
        while True:
            request: dict[str, Any] = {
                "anchor": anchor,
                "num_before": 0 if forward else limit,
                "num_after": limit if forward else 0,
                "include_anchor": not (before_id or after_id),
                "narrow": narrow,
                "apply_markdown": False,
            }
            response = await self._call(self._client.get_messages, request)
            batch = [self._message_from_api(item) for item in response.get("messages", [])]
            for message in batch:
                collected.setdefault(str(message.id), message)
            matching = within_bounds(list(collected.values()))
            if len(matching) >= limit or not batch:
                break
            if response.get("found_oldest" if not forward else "found_newest"):
                break
            # Step the anchor past this page and keep going.
            ids = [int(message.id) for message in batch if message.id]
            if not ids:
                break
            next_anchor = max(ids) + 1 if forward else min(ids) - 1
            if next_anchor == anchor:
                break
            anchor = next_anchor
        return sorted(matching, key=lambda message: int(message.id or 0), reverse=True)[:limit]

    async def read_thread(
        self,
        channel: str | Channel,
        thread_id: str,
        limit: int = 100,
    ) -> AsyncIterator[Message]:
        """Yield a topic's messages, oldest first.

        ``thread_id`` is the ``channel_id:topic`` ID of the thread on Zulip
        messages, or the topic itself.
        """
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel)
        topic = thread_id.removeprefix(f"{channel_id}:")
        narrow = [
            {"operator": "channel", "operand": int(channel_id) if channel_id.isdigit() else channel_id},
            {"operator": "topic", "operand": topic},
        ]
        anchor: Any = "oldest"
        count = 0
        while count < limit:
            request = {
                "anchor": anchor,
                "num_before": 0,
                "num_after": min(limit - count, 1000),
                "include_anchor": anchor == "oldest",
                "narrow": narrow,
                "apply_markdown": False,
            }
            response = await self._call(self._client.get_messages, request)
            batch = [self._message_from_api(item) for item in response.get("messages", [])]
            for message in batch[: limit - count]:
                count += 1
                yield message
            if response.get("found_newest") or not batch:
                return
            anchor = int(batch[-1].id)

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
        """Upload a file to Zulip and post it as a message link.

        Zulip stores uploads separately from messages: ``user_uploads``
        returns a URI which is then referenced from Markdown content.
        """
        self._ensure_connected()
        upload = BytesIO(data)
        upload.name = filename
        response = await self._call(self._client.upload_file, upload)
        uri = response.get("uri") or response.get("url") or ""
        if not uri:
            raise RuntimeError("Zulip upload did not return a URI")
        link = f"[{title or filename}]({uri})"
        body = f"{content}\n\n{link}" if content else link
        return await self.send_message(channel, body, **kwargs)

    async def download_attachment(
        self,
        attachment: Attachment,
        *,
        message: Message | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        """Download a Zulip upload, authenticating with the bot's API key.

        Zulip ``user_uploads`` URLs are relative to the realm and require
        credentials, so a plain public GET is not enough.
        """
        if attachment.data is not None:
            return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)

        url = (attachment.url or "").strip()
        if not url:
            return await super().download_attachment(attachment, message=message, max_bytes=max_bytes)
        if not url.startswith(("http://", "https://")):
            url = f"{self.config.site.rstrip('/')}/{url.lstrip('/')}"

        credentials = base64.b64encode(f"{self.config.email}:{self.config.api_key_str}".encode()).decode()
        return await self._download_url(url, headers={"Authorization": f"Basic {credentials}"}, max_bytes=max_bytes)

    @staticmethod
    def _topic_from_thread(thread: Any) -> str | None:
        if isinstance(thread, Thread):
            return thread.name or (thread.id.split(":", 1)[1] if ":" in thread.id else thread.id)
        if isinstance(thread, Message):
            return thread.thread.name if thread.thread else getattr(thread, "topic", "") or None
        if thread is not None:
            value = str(thread)
            return value.split(":", 1)[1] if ":" in value else value
        return None

    async def _send_message(self, channel: str | Channel, content: str, **kwargs: Any) -> ZulipMessage:
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel)
        thread = kwargs.pop("thread", None)
        reply_to = kwargs.pop("reply_to", None)
        topic = kwargs.pop("topic", None) or self._topic_from_thread(thread) or self._topic_from_thread(reply_to)

        if isinstance(channel, Channel) and channel.is_dm:
            recipients = [int(user.id) if user.id.isdigit() else user.email for user in channel.users]
            request = {"type": "private", "to": recipients, "content": content}
            message_channel = ZulipChannel.model_validate(channel.model_dump())
            message_thread = None
        elif channel_id.startswith("dm:"):
            recipients = [int(value) if value.isdigit() else value for value in channel_id[3:].split(",") if value]
            request = {"type": "private", "to": recipients, "content": content}
            message_channel = ZulipChannel(id=channel_id, channel_type=ChannelType.GROUP)
            message_thread = None
        else:
            destination: int | str = int(channel_id) if channel_id.isdigit() else channel_id
            topic = topic or self.config.default_topic
            request = {"type": "stream", "to": destination, "topic": topic, "content": content}
            channel_obj = channel if isinstance(channel, ZulipChannel) else await self.fetch_channel(id=channel_id)
            message_channel = channel_obj or ZulipChannel(id=channel_id)
            message_thread = self._topic_thread(message_channel, topic)

        response = await self._call(self._client.send_message, request)
        return ZulipMessage(
            id=str(response.get("id", response.get("message_id", ""))),
            content=content,
            author=self._bot_user,
            channel=message_channel,
            thread=message_thread,
            created_at=datetime.now(UTC),
            backend="zulip",
            topic=topic or "",
        )

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> ZulipMessage:
        self._ensure_connected()
        message_id = message.id if isinstance(message, Message) else str(message)
        await self._call(self._client.update_message, {"message_id": int(message_id), "content": content, **kwargs})
        if isinstance(channel, Channel):
            message_channel: Channel | None = channel
        elif channel is not None:
            message_channel = Channel(id=str(channel))
        else:
            message_channel = None
        return ZulipMessage(
            id=message_id,
            content=content,
            channel=message.channel if isinstance(message, Message) else message_channel,
            thread=message.thread if isinstance(message, Message) else None,
            created_at=message.created_at if isinstance(message, Message) else None,
            is_edited=True,
            backend="zulip",
            topic=getattr(message, "topic", "") if isinstance(message, Message) else "",
        )

    async def delete_message(self, message: str | Message, channel: str | Channel | None = None) -> None:
        self._ensure_connected()
        message_id = message.id if isinstance(message, Message) else str(message)
        await self._call(self._client.delete_message, int(message_id))

    async def add_reaction(self, message: str | Message, emoji: str, channel: str | Channel | None = None) -> None:
        self._ensure_connected()
        message_id = message.id if isinstance(message, Message) else str(message)
        await self._call(self._client.add_reaction, {"message_id": int(message_id), "emoji_name": emoji.strip(":")})

    async def remove_reaction(self, message: str | Message, emoji: str, channel: str | Channel | None = None) -> None:
        self._ensure_connected()
        message_id = message.id if isinstance(message, Message) else str(message)
        await self._call(self._client.remove_reaction, {"message_id": int(message_id), "emoji_name": emoji.strip(":")})

    async def get_bot_info(self) -> ZulipUser | None:
        self._ensure_connected()
        return self._bot_user

    async def get_presence(self, user: str | User) -> ZulipPresence | None:
        self._ensure_connected()
        resolved = user if isinstance(user, User) else await self.fetch_user(id=str(user))
        if resolved is None or not resolved.email:
            return None
        response = await self._call(self._client.get_user_presence, resolved.email)
        entries = response.get("presence", {})
        selected_name = "aggregated" if "aggregated" in entries else max(entries, key=lambda key: entries[key].get("timestamp", 0), default="")
        selected = entries.get(selected_name, {})
        try:
            zulip_status = ZulipPresenceStatus(selected.get("status", "offline"))
        except ValueError:
            zulip_status = ZulipPresenceStatus.OFFLINE
        timestamp = selected.get("timestamp")
        return ZulipPresence(
            user=resolved,
            status=zulip_status.generic,
            zulip_status=zulip_status,
            client=selected_name or "aggregated",
            last_seen=datetime.fromtimestamp(timestamp, tz=UTC) if timestamp is not None else None,
        )

    async def set_presence(self, status: str, status_text: str | None = None, **kwargs: Any) -> None:
        self._ensure_connected()
        base_status = PresenceStatus(status) if status in PresenceStatus._value2member_map_ else PresenceStatus.UNKNOWN
        zulip_status = ZulipPresenceStatus.from_base(base_status)
        native_status = "active" if zulip_status == ZulipPresenceStatus.ACTIVE else "idle"
        await self._call(self._client.update_presence, {"status": native_status, "ping_only": False, "new_user_input": True})

    async def stream_messages(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncIterator[ZulipMessage]:
        """Long-poll Zulip's registered message event queue."""
        async with aclosing(self.stream_events(channel=channel, skip_own=skip_own, skip_history=skip_history)) as events:
            async for event in events:
                if isinstance(event, ZulipMessage):
                    yield event

    async def _reaction_event(self, event: dict, message_channels: OrderedDict[str, Channel | None]) -> ReactionEvent:
        message_id = str(event.get("message_id", ""))
        if message_id not in message_channels:
            request = {"anchor": int(message_id), "num_before": 0, "num_after": 0, "narrow": [], "apply_markdown": False}
            try:
                response = await self._call(self._client.get_messages, request)
            except Exception:  # noqa: BLE001
                response = {}
            found = [item for item in response.get("messages", []) if str(item.get("id")) == message_id]
            _remember(message_channels, message_id, self._message_from_api(found[0]).channel if found else None)
        user_id = str(event.get("user_id", ""))
        return ReactionEvent(
            message=ZulipMessage(id=message_id, channel=message_channels[message_id]),
            user=self.users.get_by_id(user_id) or ZulipUser(id=user_id),
            emoji=_zulip_emoji(event.get("emoji_name", ""), event.get("emoji_code", ""), event.get("reaction_type", "")),
            event_type=ReactionEventType.ADDED if event.get("op") == "add" else ReactionEventType.REMOVED,
            timestamp=datetime.now(UTC),
            backend="zulip",
        )

    async def stream_events(
        self,
        channel: str | Channel | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ) -> AsyncGenerator[ZulipMessage | ReactionEvent, None]:
        """Long-poll Zulip's registered message and reaction event queue.

        Reaction events name only the message, so its channel comes from
        messages seen on this stream or, failing that, one message fetch.
        """
        self._ensure_connected()
        channel_id = await self._resolve_channel_id(channel) if channel is not None else None
        channel_obj = await self.fetch_channel(id=channel_id) if channel_id else None
        if channel_id and channel_id.startswith("dm:"):
            # The event queue cannot narrow to one conversation, so it takes every DM and the loop below keeps this one.
            narrow = [["is", "dm"]]
        else:
            narrow = [["stream", channel_obj.name if channel_obj and channel_obj.name else channel_id]] if channel_id else []
        registration = await self._call(self._client.register, ["message", "reaction"], narrow)
        queue_id = registration["queue_id"]
        last_event_id = registration.get("last_event_id", -1)
        # Zulip applies the narrow to message events only, so reactions are filtered here.
        message_channels: OrderedDict[str, Channel | None] = OrderedDict()
        try:
            while True:
                response = await self._call(self._client.get_events, queue_id=queue_id, last_event_id=last_event_id)
                for event in response.get("events", []):
                    last_event_id = max(last_event_id, event.get("id", last_event_id))
                    if event.get("type") == "reaction":
                        reaction = await self._reaction_event(event, message_channels)
                        if channel_id and reaction.channel_id != channel_id:
                            continue
                        if skip_own and self._bot_user_id and reaction.user_id == self._bot_user_id:
                            continue
                        yield reaction
                        continue
                    if event.get("type") != "message":
                        continue
                    # A message event carries the bot's flags beside the message, not in it.
                    message = self._message_from_api({**event.get("message", {}), "flags": event.get("flags", [])})
                    await self._resolve_named_mentions(message)
                    _remember(message_channels, message.id, message.channel)
                    if channel_id and message.channel_id != channel_id:
                        continue
                    if skip_own and self._bot_user_id and message.author_id == self._bot_user_id:
                        continue
                    yield message
        finally:
            deregister = getattr(self._client, "deregister", None)
            if deregister is not None:
                await self._call(deregister, queue_id)
