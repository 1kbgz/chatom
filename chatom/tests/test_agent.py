"""Tests for the chatom.agent subpackage."""

from datetime import UTC, datetime
from typing import Any

import pytest

from chatom.backend import AttachmentDownloadLimitError, BackendBase
from chatom.base import Channel, Image, Message, User
from chatom.base.capabilities import (
    SLACK_CAPABILITIES,
    BackendCapabilities,
    Capability,
)


class _MockBackend(BackendBase):
    """Minimal BackendBase subclass for toolset tests.

    Implements the abstract methods plus the additional methods that
    BackendToolset dispatches to, without pulling in any platform SDK.
    """

    name = "mock"
    display_name = "Mock"

    # Internal storage — set after construction via _configure()
    _users: dict[str, User] = {}  # noqa: RUF012
    _channels: dict[str, Channel] = {}  # noqa: RUF012
    _messages: dict[str, list[Message]] = {}  # noqa: RUF012
    _download_error: Exception | None = None
    _download_max_bytes: int | None = None
    sent: list = []  # noqa: RUF012
    edited: list = []  # noqa: RUF012
    reactions: list = []  # noqa: RUF012
    uploaded: list = []  # noqa: RUF012
    removed_reactions: list = []  # noqa: RUF012
    deleted: list = []  # noqa: RUF012
    presence_set: list = []  # noqa: RUF012

    def _configure(
        self,
        *,
        capabilities: BackendCapabilities | None = None,
        users: dict[str, User] | None = None,
        channels: dict[str, Channel] | None = None,
        messages: dict[str, list[Message]] | None = None,
    ) -> "_MockBackend":
        """Populate the mock with test data. Returns self for chaining."""
        if capabilities is not None:
            self.capabilities = capabilities
        self._users = users or {}
        self._channels = channels or {}
        self._messages = messages or {}
        self.sent = []
        self.edited = []
        self.reactions = []
        self.uploaded = []
        self.removed_reactions = []
        self.deleted = []
        self.presence_set = []
        self._download_error = None
        self._download_max_bytes = None
        return self

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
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
        uid = id or (identifier if isinstance(identifier, str) else (identifier.id if identifier else None))
        if uid:
            return self._users.get(uid)
        for u in self._users.values():
            if name and u.name == name:
                return u
        return None

    async def fetch_channel(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Channel | None:
        cid = id or (identifier if isinstance(identifier, str) else (identifier.id if identifier else None))
        if cid:
            return self._channels.get(cid)
        for c in self._channels.values():
            if name and c.name == name:
                return c
        return None

    async def fetch_messages(
        self,
        channel: str | Channel,
        limit: int = 100,
        before: str | None = None,
        after: str | None = None,
    ) -> list[Message]:
        ch_id = channel if isinstance(channel, str) else channel.id
        msgs = self._messages.get(ch_id, [])
        if not msgs and isinstance(channel, Channel) and channel.name:
            for c in self._channels.values():
                if c.name == channel.name:
                    msgs = self._messages.get(c.id, [])
                    break
        return msgs[:limit]

    async def send_message(
        self,
        channel: str | Channel,
        content: str,
        **kwargs: Any,
    ) -> Message:
        ch_id = channel if isinstance(channel, str) else channel.id
        self.sent.append({"channel": ch_id, "content": content})
        return Message(id="sent_1", content=content, channel=Channel(id=ch_id))

    async def search_messages(
        self,
        query: str,
        channel: str | Channel | None = None,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[Message]:
        results: list[Message] = []
        for ch_msgs in self._messages.values():
            for m in ch_msgs:
                if query.lower() in (m.content or "").lower():
                    results.append(m)
        return results[:limit]

    async def fetch_channel_members(
        self,
        identifier: str | Channel | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> list[User]:
        return list(self._users.values())

    async def edit_message(
        self,
        message: str | Message,
        content: str,
        channel: str | Channel | None = None,
        **kwargs: Any,
    ) -> Message:
        msg_id = message if isinstance(message, str) else message.id
        ch_id = channel if isinstance(channel, str) else (channel.id if channel else "")
        self.edited.append({"message_id": msg_id, "content": content, "channel": ch_id})
        return Message(id=msg_id, content=content)

    async def add_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        msg_id = message if isinstance(message, str) else message.id
        ch_id = channel if isinstance(channel, str) else (channel.id if channel else "")
        self.reactions.append({"message_id": msg_id, "emoji": emoji, "channel": ch_id})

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
        ch_id = channel if isinstance(channel, str) else channel.id
        self.uploaded.append(
            {
                "channel": ch_id,
                "data": data,
                "filename": filename,
                "content_type": content_type,
                "content": content,
            }
        )
        return Message(id="uploaded_1", content=content, channel=Channel(id=ch_id))

    async def download_attachment(
        self,
        attachment: Any,
        *,
        message: Message | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        self._download_max_bytes = max_bytes
        if self._download_error is not None:
            raise self._download_error
        if attachment.data is not None:
            return attachment.data
        # Return deterministic bytes keyed off the attachment id for tests.
        return f"bytes:{getattr(attachment, 'id', '')}".encode()

    async def get_bot_info(self) -> User | None:
        return User(id="BOT1", name="Test Bot", handle="testbot")

    async def get_presence(self, user: str | User) -> Any:
        uid = user if isinstance(user, str) else user.id
        return {"user_id": uid, "status": "available"}

    async def remove_reaction(
        self,
        message: str | Message,
        emoji: str,
        channel: str | Channel | None = None,
    ) -> None:
        msg_id = message if isinstance(message, str) else message.id
        ch_id = channel if isinstance(channel, str) else (channel.id if channel else "")
        self.removed_reactions.append({"message_id": msg_id, "emoji": emoji, "channel": ch_id})

    async def delete_message(
        self,
        message: str | Message,
        channel: str | Channel | None = None,
    ) -> None:
        msg_id = message if isinstance(message, str) else message.id
        ch_id = channel if isinstance(channel, str) else (channel.id if channel else "")
        self.deleted.append({"message_id": msg_id, "channel": ch_id})

    async def set_presence(self, status: str, status_text: str | None = None, **kwargs: Any) -> None:
        self.presence_set.append({"status": status, "status_text": status_text})


@pytest.fixture
def alice() -> User:
    return User(id="U1", name="Alice", display_name="Alice A")


@pytest.fixture
def general() -> Channel:
    return Channel(id="C1", name="general", topic="General discussion")


@pytest.fixture
def sample_messages(alice: User, general: Channel) -> list[Message]:
    return [
        Message(
            id="m1",
            content="Hello world",
            author=alice,
            channel=general,
            created_at=datetime(2026, 3, 23, 10, 0),  # noqa: DTZ001
        ),
        Message(
            id="m2",
            content="How is everyone?",
            author=alice,
            channel=general,
            created_at=datetime(2026, 3, 23, 10, 5),  # noqa: DTZ001
        ),
    ]


@pytest.fixture
def mock_backend(alice: User, general: Channel, sample_messages: list[Message]) -> _MockBackend:
    return _MockBackend(capabilities=SLACK_CAPABILITIES)._configure(
        users={"U1": alice},
        channels={"C1": general},
        messages={"C1": sample_messages},
    )


@pytest.fixture
def readonly_backend(mock_backend: _MockBackend) -> _MockBackend:
    """Same data, but used with read_only=True."""
    return mock_backend


class TestBackendToolset:
    """Tests for BackendToolset."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool_name,args",
        [
            ("send_message", {"content": "sent text"}),
            ("upload_file", {"filename": "reaction.gif", "data_base64": "R0lGODlh", "content_type": "image/gif"}),
            ("create_file", {"filename": "note.txt", "text": "document"}),
            ("generate_image", {"filename": "image.png", "prompt": "a cat"}),
        ],
    )
    async def test_sent_observer_receives_actual_ids_for_text_and_uploads(self, mock_backend, tool_name, args):
        from unittest.mock import AsyncMock, Mock

        from chatom.agent.toolset import BackendToolset

        observer = Mock()
        toolset = BackendToolset(mock_backend, on_sent=observer, image_generator=AsyncMock(return_value=b"\x89PNG\r\n\x1a\nimage"))
        result = await toolset.call(tool_name, {"channel": {"id": "C1"}, **args})
        observer.assert_called_once()
        original, sent = observer.call_args.args
        assert original.channel_id == "C1" and sent.id
        assert sent.id == result.get("message_id", result.get("id"))

    @pytest.mark.asyncio
    async def test_sent_observer_is_not_called_on_upload_failure(self, mock_backend):
        from unittest.mock import AsyncMock, Mock

        from chatom.agent.toolset import BackendToolset

        observer = Mock()
        toolset = BackendToolset(mock_backend, on_sent=observer)
        with pytest.MonkeyPatch.context() as patcher:
            patcher.setattr(type(mock_backend), "upload_file", AsyncMock(side_effect=ValueError("invalid upload")))
            result = await toolset.call("upload_file", {"channel": {"id": "C1"}, "filename": "file.txt", "data_base64": "dGV4dA=="})
        assert result["error"] == "invalid_file"
        observer.assert_not_called()

    @pytest.mark.asyncio
    async def test_sent_observer_failure_does_not_repeat_or_fail_send(self, mock_backend):
        from unittest.mock import Mock

        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend, on_sent=Mock(side_effect=OSError("storage offline")))
        result = await toolset.call("send_message", {"channel": {"id": "C1"}, "content": "sent once"})
        assert result["id"]
        assert len(mock_backend.sent) == 1

    def test_tool_definitions_are_available_without_run_context(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        definitions = BackendToolset(mock_backend).tool_definitions()

        assert "read_channel_history" in definitions
        assert "send_message" in definitions
        assert "properties" in definitions["read_channel_history"].parameters_json_schema

    @pytest.mark.asyncio
    async def test_call_executes_tool_without_pydantic_context(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        result = await BackendToolset(mock_backend).call(
            "lookup_user",
            {"user": {"id": "U1"}},
        )

        assert result["name"] == "Alice"

    @pytest.mark.asyncio
    async def test_call_rejects_tool_omitted_by_read_only_policy(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        with pytest.raises(ValueError, match="not available"):
            await BackendToolset(mock_backend, read_only=True).call(
                "send_message",
                {"channel": {"id": "C1"}, "content": "blocked"},
            )

        assert mock_backend.sent == []

    @pytest.mark.asyncio
    async def test_call_rejects_tool_omitted_by_backend_capability(self) -> None:
        from chatom.agent.toolset import BackendToolset

        backend = _MockBackend(
            capabilities=BackendCapabilities(capabilities=frozenset({Capability.PLAINTEXT})),
        )

        with pytest.raises(ValueError, match="not available"):
            await BackendToolset(backend).call(
                "search_messages",
                {"query": "test", "limit": 10},
            )

    @pytest.mark.asyncio
    async def test_call_validates_arguments_before_backend_dispatch(self, mock_backend: _MockBackend) -> None:
        from pydantic import ValidationError

        from chatom.agent.toolset import BackendToolset

        with pytest.raises(ValidationError):
            await BackendToolset(mock_backend).call(
                "read_channel_history",
                {"channel": {"id": "C1"}, "limit": 201},
            )

    @pytest.mark.asyncio
    async def test_get_tools_returns_all_tools(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        ctx.retries = {}
        tools = await toolset.get_tools(ctx)

        expected_names = {
            "read_channel_history",
            "search_messages",
            "lookup_user",
            "lookup_channel",
            "get_channel_members",
            "get_bot_info",
            "get_presence",
            "send_message",
            "edit_message",
            "add_reaction",
            "remove_reaction",
            "delete_message",
            "set_presence",
            "list_recent_attachments",
            "download_attachment",
            "upload_file",
            "read_file",
            "create_file",
        }
        assert set(tools.keys()) == expected_names

    @pytest.mark.asyncio
    async def test_read_only_omits_write_tools(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend, read_only=True)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        ctx.retries = {}
        tools = await toolset.get_tools(ctx)

        write_tools = {
            "send_message",
            "edit_message",
            "add_reaction",
            "remove_reaction",
            "delete_message",
            "set_presence",
            "upload_file",
            "create_file",
        }
        assert write_tools.isdisjoint(set(tools.keys()))
        assert "read_channel_history" in tools
        assert "lookup_user" in tools
        # Read-side tools remain available in read-only mode.
        assert "list_recent_attachments" in tools
        assert "download_attachment" in tools
        assert "get_bot_info" in tools
        assert "get_presence" in tools

    @pytest.mark.asyncio
    async def test_disabled_tools_are_omitted(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend, disabled_tools={"delete_message", "set_presence"})
        from unittest.mock import MagicMock

        ctx = MagicMock()
        ctx.retries = {}
        tools = await toolset.get_tools(ctx)

        assert "delete_message" not in tools
        assert "set_presence" not in tools
        # Non-disabled tools remain.
        assert "remove_reaction" in tools
        assert "get_bot_info" in tools

    @pytest.mark.asyncio
    async def test_capability_gating(self) -> None:
        """Backend without MESSAGE_SEARCH should not expose search_messages."""
        from chatom.agent.toolset import BackendToolset

        caps = BackendCapabilities(
            capabilities=frozenset({Capability.PLAINTEXT}),
        )
        backend = _MockBackend(capabilities=caps)
        toolset = BackendToolset(backend, read_only=True)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        ctx.retries = {}
        tools = await toolset.get_tools(ctx)

        assert "search_messages" not in tools
        assert "edit_message" not in tools
        assert "add_reaction" not in tools
        assert "read_channel_history" in tools
        assert "lookup_user" in tools
        # No FILES capability → attachment tools are gated off.
        assert "list_recent_attachments" not in tools
        assert "download_attachment" not in tools
        assert "upload_file" not in tools

    @pytest.mark.asyncio
    async def test_id_property(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        assert toolset.id == "chatom-mock"

    @pytest.mark.asyncio
    async def test_call_read_channel_history(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "read_channel_history",
            {"channel": {"id": "C1"}, "limit": 10},
            ctx,
            tool,
        )
        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0]["content"] == "Hello world"

    @pytest.mark.asyncio
    async def test_call_lookup_user(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "lookup_user",
            {"user": {"id": "U1"}},
            ctx,
            tool,
        )
        assert result["name"] == "Alice"

    @pytest.mark.asyncio
    async def test_call_lookup_user_not_found(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "lookup_user",
            {"user": {"id": "U999"}},
            ctx,
            tool,
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_call_send_message(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "send_message",
            {"channel": {"id": "C1"}, "content": "Hello from agent"},
            ctx,
            tool,
        )
        assert result["content"] == "Hello from agent"
        assert mock_backend.sent[0]["content"] == "Hello from agent"

    @pytest.mark.asyncio
    async def test_call_add_reaction(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "add_reaction",
            {"message_id": "m1", "emoji": "thumbsup", "channel": {"id": "C1"}},
            ctx,
            tool,
        )
        assert result == {"ok": True}
        assert mock_backend.reactions[0]["emoji"] == "thumbsup"

    @pytest.mark.asyncio
    async def test_call_get_bot_info(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool("get_bot_info", {}, ctx, tool)
        assert result["id"] == "BOT1"
        assert result["handle"] == "testbot"

    @pytest.mark.asyncio
    async def test_call_get_presence(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool("get_presence", {"user": {"id": "U1"}}, ctx, tool)
        assert result["status"] == "available"
        assert result["user_id"] == "U1"

    @pytest.mark.asyncio
    async def test_call_remove_reaction(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "remove_reaction",
            {"message_id": "m1", "emoji": "thumbsup", "channel": {"id": "C1"}},
            ctx,
            tool,
        )
        assert result == {"ok": True}
        assert mock_backend.removed_reactions[0]["emoji"] == "thumbsup"

    @pytest.mark.asyncio
    async def test_call_delete_message(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        mock_backend._messages["C1"] = [Message(id="bot-response", author=User(id="BOT1", is_bot=True), channel=Channel(id="C1"))]
        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "delete_message",
            {"message_id": "bot-response", "channel": {"id": "C1"}},
            ctx,
            tool,
        )
        assert result == {"ok": True, "message_id": "bot-response"}
        assert mock_backend.deleted[0]["message_id"] == "bot-response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("author_id,exists", [("U1", True), ("BOT1", False)])
    async def test_delete_rejects_other_authors_or_channels(self, mock_backend: _MockBackend, author_id, exists) -> None:
        from chatom.agent.toolset import BackendToolset

        mock_backend._messages["C1"] = [Message(id="target", author=User(id=author_id), channel=Channel(id="C1"))] if exists else []
        result = await BackendToolset(mock_backend).call("delete_message", {"message_id": "target", "channel": {"id": "C1"}})
        assert result["error"] in {"access_denied", "not_found"}
        assert not mock_backend.deleted

    @pytest.mark.asyncio
    async def test_call_set_presence(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "set_presence",
            {"status": "away", "status_text": "lunch"},
            ctx,
            tool,
        )
        assert result == {"ok": True}
        assert mock_backend.presence_set[0] == {"status": "away", "status_text": "lunch"}

    @pytest.mark.asyncio
    async def test_call_list_recent_attachments(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        # Attach an image to one of the channel's messages.
        msgs = mock_backend._messages["C1"]
        msgs[0].attachments = [Image(id="att1", filename="pic.png", content_type="image/png", size=123)]

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "list_recent_attachments",
            {"channel": {"id": "C1"}, "limit": 50},
            ctx,
            tool,
        )
        assert isinstance(result, list)
        assert any(a["attachment_id"] == "att1" and a["filename"] == "pic.png" for a in result)
        assert result[0]["message_id"] == msgs[0].id

    @pytest.mark.asyncio
    async def test_call_download_attachment(self, mock_backend: _MockBackend) -> None:
        import base64

        from chatom.agent.toolset import BackendToolset

        msgs = mock_backend._messages["C1"]
        msgs[0].attachments = [Image(id="att1", filename="pic.png", content_type="image/png")]

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "download_attachment",
            {"attachment_id": "att1", "channel": {"id": "C1"}, "max_bytes": 20},
            ctx,
            tool,
        )
        assert result["filename"] == "pic.png"
        assert base64.b64decode(result["data_base64"]) == b"bytes:att1"
        assert mock_backend._download_max_bytes == 20

    @pytest.mark.asyncio
    @pytest.mark.parametrize("actual_size", [6, None])
    async def test_call_download_attachment_maps_limit_error(self, mock_backend: _MockBackend, actual_size: int | None) -> None:
        from unittest.mock import MagicMock

        from chatom.agent.toolset import BackendToolset

        msgs = mock_backend._messages["C1"]
        msgs[0].attachments = [Image(id="att1", filename="pic.png", content_type="image/png")]
        mock_backend._download_error = AttachmentDownloadLimitError(5, actual_size)

        result = await BackendToolset(mock_backend).call_tool(
            "download_attachment",
            {"attachment_id": "att1", "channel": {"id": "C1"}, "max_bytes": 5},
            MagicMock(),
            MagicMock(),
        )

        assert result["error"] == "too_large"
        assert (result.get("size") if actual_size is not None else "size" in result) == (actual_size if actual_size is not None else False)

    @pytest.mark.asyncio
    async def test_call_download_attachment_not_found(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "download_attachment",
            {"attachment_id": "missing", "channel": {"id": "C1"}},
            ctx,
            tool,
        )
        assert result["error"] == "not_found"

    @pytest.mark.asyncio
    async def test_call_upload_file(self, mock_backend: _MockBackend) -> None:
        import base64

        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        payload = base64.b64encode(b"PNGDATA").decode("ascii")
        result = await toolset.call_tool(
            "upload_file",
            {"channel": {"id": "C1"}, "filename": "out.png", "data_base64": payload},
            ctx,
            tool,
        )
        assert result["ok"] is True
        assert mock_backend.uploaded[0]["data"] == b"PNGDATA"
        assert mock_backend.uploaded[0]["filename"] == "out.png"
        # content_type inferred from filename
        assert mock_backend.uploaded[0]["content_type"] == "image/png"

    @pytest.mark.asyncio
    async def test_call_upload_file_invalid_base64(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        result = await toolset.call_tool(
            "upload_file",
            {"channel": {"id": "C1"}, "filename": "out.png", "data_base64": "not!base64!"},
            ctx,
            tool,
        )
        assert result["error"] == "invalid_data"

    @pytest.mark.asyncio
    async def test_call_upload_file_validation_error(self, mock_backend: _MockBackend, monkeypatch) -> None:
        import base64
        from unittest.mock import MagicMock

        from chatom.agent.toolset import BackendToolset

        async def reject_upload(self, **kwargs):
            raise ValueError("Use PNG or JPEG for image uploads.")

        monkeypatch.setattr(type(mock_backend), "upload_file", reject_upload)
        result = await BackendToolset(mock_backend).call_tool(
            "upload_file",
            {"channel": {"id": "C1"}, "filename": "drawing.svg", "data_base64": base64.b64encode(b"<svg/>").decode("ascii")},
            MagicMock(),
            MagicMock(),
        )
        assert result == {"error": "invalid_file", "message": "Use PNG or JPEG for image uploads."}

    @pytest.mark.asyncio
    async def test_call_unknown_tool_raises(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        tool = MagicMock()
        with pytest.raises(ValueError, match="Unknown tool"):
            await toolset.call_tool("nonexistent", {}, ctx, tool)

    @pytest.mark.asyncio
    async def test_tool_definitions_have_json_schemas(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        from unittest.mock import MagicMock

        ctx = MagicMock()
        ctx.retries = {}
        tools = await toolset.get_tools(ctx)
        for name, tool in tools.items():
            schema = tool.tool_def.parameters_json_schema
            assert "properties" in schema, f"{name} schema missing 'properties'"
            assert tool.tool_def.description, f"{name} missing description"


class TestToolBudget:
    """Tests for the per-run tool call budget."""

    @pytest.mark.asyncio
    async def test_unlimited_by_default(self, mock_backend: _MockBackend) -> None:
        from unittest.mock import MagicMock

        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend)
        ctx = MagicMock()
        tool = MagicMock()
        # Many calls succeed when no budget is configured.
        for _ in range(10):
            result = await toolset.call_tool("get_bot_info", {}, ctx, tool)
            assert result.get("error") != "budget_exceeded"

    @pytest.mark.asyncio
    async def test_total_budget_enforced(self, mock_backend: _MockBackend) -> None:
        from unittest.mock import MagicMock

        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(mock_backend, max_tool_calls=3)
        ctx = MagicMock()
        tool = MagicMock()
        # First 3 calls are admitted.
        for _ in range(3):
            result = await toolset.call_tool("get_bot_info", {}, ctx, tool)
            assert result.get("error") != "budget_exceeded"
        # 4th call is blocked with a controlled result, not an exception.
        blocked = await toolset.call_tool("get_bot_info", {}, ctx, tool)
        assert blocked["error"] == "budget_exceeded"
        assert "budget" in blocked["message"].lower()

    @pytest.mark.asyncio
    async def test_per_tool_budget_enforced(self, mock_backend: _MockBackend) -> None:
        from unittest.mock import MagicMock

        from chatom.agent.toolset import BackendToolset

        toolset = BackendToolset(
            mock_backend,
            per_tool_limits={"get_bot_info": 1},
        )
        ctx = MagicMock()
        tool = MagicMock()
        first = await toolset.call_tool("get_bot_info", {}, ctx, tool)
        assert first.get("error") != "budget_exceeded"
        second = await toolset.call_tool("get_bot_info", {}, ctx, tool)
        assert second["error"] == "budget_exceeded"
        assert "get_bot_info" in second["message"]
        # A different tool is unaffected by the per-tool cap.
        other = await toolset.call_tool("get_presence", {"user": {"id": "U1"}}, ctx, tool)
        assert other.get("error") != "budget_exceeded"

    @pytest.mark.asyncio
    async def test_denied_call_still_consumes_budget(self, mock_backend: _MockBackend) -> None:
        """A blocked tool cannot be retried indefinitely against the budget."""
        from unittest.mock import MagicMock

        from chatom.agent.toolset import AccessPolicy, BackendToolset

        policy = AccessPolicy(blocked_channel_ids={"C1", "C2", "C3"})
        toolset = BackendToolset(mock_backend, access_policy=policy, max_tool_calls=2)
        ctx = MagicMock()
        tool = MagicMock()
        # Access is denied, but the attempt still counts toward the budget.
        first = await toolset.call_tool("read_channel_history", {"channel": {"id": "C1"}}, ctx, tool)
        assert first["error"] == "access_denied"
        second = await toolset.call_tool("read_channel_history", {"channel": {"id": "C2"}}, ctx, tool)
        assert second["error"] == "access_denied"
        third = await toolset.call_tool("read_channel_history", {"channel": {"id": "C3"}}, ctx, tool)
        assert third["error"] == "budget_exceeded"


class TestChannelContext:
    """Tests for ChannelContext and build_channel_context."""

    @pytest.mark.asyncio
    async def test_build_channel_context(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.context import build_channel_context

        ctx = await build_channel_context(mock_backend, "C1", limit=10)
        assert ctx.channel_id == "C1"
        assert ctx.channel_name == "general"
        assert len(ctx.messages) == 2
        assert "Alice A" in ctx.participants

    @pytest.mark.asyncio
    async def test_build_channel_context_by_name(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.context import build_channel_context

        ctx = await build_channel_context(mock_backend, "general", limit=10)
        assert ctx.channel_name == "general"

    @pytest.mark.asyncio
    async def test_format_for_llm(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.context import build_channel_context

        ctx = await build_channel_context(mock_backend, "C1")
        text = ctx.format_for_llm()
        assert "#general" in text
        assert "Alice" in text
        assert "Hello world" in text
        assert "How is everyone?" in text
        assert "2026-03-23 10:00" in text

    @pytest.mark.asyncio
    async def test_token_budget_truncation(self, mock_backend: _MockBackend) -> None:
        from chatom.agent.context import build_channel_context

        ctx = await build_channel_context(
            mock_backend,
            "C1",
            token_budget=10,
        )
        assert len(ctx.messages) < 2

    @pytest.mark.asyncio
    async def test_empty_channel(self) -> None:
        from chatom.agent.context import build_channel_context

        backend = _MockBackend(capabilities=SLACK_CAPABILITIES)._configure(
            channels={"C2": Channel(id="C2", name="empty")},
        )
        ctx = await build_channel_context(backend, "C2")
        assert ctx.channel_name == "empty"
        assert len(ctx.messages) == 0
        assert len(ctx.participants) == 0


class TestChannelIdNormalization:
    """Symphony hands out one stream under two base64 encodings; the access
    checks must treat both encodings of the same stream as equal."""

    URL_SAFE = "rnwtyMXxNWMZZNFncwz2BH___oP7GF1WdA"
    STANDARD = "rnwtyMXxNWMZZNFncwz2BH///oP7GF1WdA=="

    def test_default_normalize_is_identity(self, mock_backend: _MockBackend) -> None:
        assert mock_backend.normalize_channel_id("C123") == "C123"

    def test_symphony_canonicalizes_encodings(self) -> None:
        symphony = pytest.importorskip("chatom.symphony")
        backend = symphony.SymphonyBackend(
            config=symphony.SymphonyConfig(host="h", bot_username="u", bot_certificate_path="/x.pem"),
        )
        assert backend.normalize_channel_id(self.URL_SAFE) == backend.normalize_channel_id(self.STANDARD)

    @pytest.mark.asyncio
    async def test_invoking_channel_allows_other_encoding(self) -> None:
        symphony = pytest.importorskip("chatom.symphony")
        from chatom.agent.toolset import AccessPolicy, BackendToolset

        backend = symphony.SymphonyBackend(
            config=symphony.SymphonyConfig(host="h", bot_username="u", bot_certificate_path="/x.pem"),
        )
        policy = AccessPolicy(
            invoking_channel_id=self.STANDARD,
            restrict_to_invoking_channel=True,
            block_dm_reads=False,
            require_membership=False,
        )
        toolset = BackendToolset(backend, access_policy=policy)
        # Same stream in the other encoding must be allowed (no raise).
        await toolset._check_channel_access(Channel(id=self.URL_SAFE))

    @pytest.mark.asyncio
    async def test_different_channel_still_denied(self) -> None:
        symphony = pytest.importorskip("chatom.symphony")
        from chatom.agent.toolset import AccessDeniedError, AccessPolicy, BackendToolset

        backend = symphony.SymphonyBackend(
            config=symphony.SymphonyConfig(host="h", bot_username="u", bot_certificate_path="/x.pem"),
        )
        policy = AccessPolicy(
            invoking_channel_id=self.STANDARD,
            restrict_to_invoking_channel=True,
            block_dm_reads=False,
            require_membership=False,
        )
        toolset = BackendToolset(backend, access_policy=policy)
        with pytest.raises(AccessDeniedError):
            await toolset._check_channel_access(Channel(id="c29tZU90aGVyU3RyZWFt"))


class TestResolveHistoryBounds:
    """The shared range resolver behind read_channel_history."""

    def test_none_when_empty(self):
        from chatom.agent.toolset import resolve_history_bounds

        assert resolve_history_bounds() == (None, None)

    def test_iso_after_before_parsed(self):
        from datetime import datetime

        from chatom.agent.toolset import resolve_history_bounds

        after, before = resolve_history_bounds(after="2026-07-17T18:51:00Z", before="2026-07-17T19:21:00+00:00")
        assert after == datetime(2026, 7, 17, 18, 51, tzinfo=UTC)
        assert before == datetime(2026, 7, 17, 19, 21, tzinfo=UTC)

    def test_last_minutes_sets_recent_lower_bound(self):
        from datetime import datetime

        from chatom.agent.toolset import resolve_history_bounds

        after, before = resolve_history_bounds(last_minutes=30)
        assert before is None
        assert after is not None
        age = (datetime.now(UTC) - after).total_seconds()
        assert 29 * 60 <= age <= 31 * 60

    def test_last_minutes_takes_more_recent_of_two_lower_bounds(self):
        from chatom.agent.toolset import resolve_history_bounds

        # An old explicit `after` is overridden by the more recent last_minutes.
        after, _ = resolve_history_bounds(after="2000-01-01T00:00:00Z", last_minutes=30)
        assert after.year != 2000
