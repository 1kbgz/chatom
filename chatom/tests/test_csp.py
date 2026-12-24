"""Tests for chatom.csp module.

These tests verify the CSP integration layer for chatom backends,
including BackendAdapter, message_reader, message_writer, and
channel name resolution.
"""

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from queue import Queue

import pytest

# Skip all tests if csp is not installed
pytest.importorskip("csp")

import csp
from csp import ts

from chatom.base import Channel, Message, User
from chatom.csp import HAS_CSP, BackendAdapter, message_reader, message_writer
from chatom.csp.nodes import MessageReaderPushAdapterImpl, _send_messages_thread


class MockBackendConfig:
    """Mock config for MockBackendForCSP."""


# Class-level storage for tracking messages across all MockBackendForCSP instances
# This is needed because CSP nodes create new backend instances per thread
_mock_sent_messages: list[Message] = []
_mock_sent_kwargs: list[dict] = []
_mock_presence_updates: list[str] = []


def reset_mock_tracking():
    """Reset class-level message tracking."""
    global _mock_sent_messages, _mock_sent_kwargs, _mock_presence_updates
    _mock_sent_messages = []
    _mock_sent_kwargs = []
    _mock_presence_updates = []


class MockBackendForCSP:
    """Mock backend for testing CSP integration.

    Note: CSP nodes create new backend instances per thread, so we use
    class-level tracking for sent_messages and presence_updates.
    """

    def __init__(self, config=None):
        self.config = config or MockBackendConfig()
        self.connected = False
        self._channels = {}
        self._messages_to_stream: list[Message] = []
        self._stream_delay = 0.01
        self._bot_user_id = "bot123"

    @property
    def sent_messages(self) -> list[Message]:
        """Get all sent messages (class-level for cross-instance tracking)."""
        return _mock_sent_messages

    @property
    def presence_updates(self) -> list[str]:
        """Get all presence updates (class-level for cross-instance tracking)."""
        return _mock_presence_updates

    async def connect(self):
        """Connect to backend."""
        self.connected = True

    async def disconnect(self):
        """Disconnect from backend."""
        self.connected = False

    async def send_message(self, channel: str, content: str, **kwargs) -> Message:
        """Send a message."""
        msg = Message(
            id=f"msg_{len(_mock_sent_messages)}",
            channel=Channel(id=channel),
            content=content,
            author=User(id=self._bot_user_id),
        )
        _mock_sent_messages.append(msg)
        _mock_sent_kwargs.append(kwargs)
        return msg

    async def set_presence(self, status: str):
        """Set presence."""
        _mock_presence_updates.append(status)

    async def fetch_channel(
        self,
        identifier: str | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
    ) -> Channel | None:
        """Fetch a channel by ID or name."""
        channel_id = id or identifier
        if channel_id and channel_id in self._channels:
            return self._channels[channel_id]
        if name:
            for ch in self._channels.values():
                if ch.name == name:
                    return ch
        return None

    def add_channel(self, id: str, name: str):
        """Add a mock channel."""
        self._channels[id] = Channel(id=id, name=name)

    def add_messages_to_stream(self, messages: list[Message]):
        """Add messages that will be returned by stream_messages."""
        self._messages_to_stream.extend(messages)

    async def stream_messages(
        self,
        channel: str | None = None,
        skip_own: bool = True,
        skip_history: bool = True,
    ):
        """Stream messages from the backend."""
        for msg in self._messages_to_stream:
            if channel and msg.channel_id != channel:
                continue
            if skip_own and msg.author_id == self._bot_user_id:
                continue
            await asyncio.sleep(self._stream_delay)
            yield msg


class TestHasCSP:
    """Tests for HAS_CSP flag."""

    def test_has_csp_is_true(self):
        """Test that HAS_CSP is True when csp is installed."""
        assert HAS_CSP is True

    def test_imports_work(self):
        """Test that all exports can be imported."""
        from chatom.csp import HAS_CSP, BackendAdapter, message_reader, message_writer

        assert BackendAdapter is not None
        assert message_reader is not None
        assert message_writer is not None
        assert HAS_CSP is True


class TestBackendAdapter:
    """Tests for BackendAdapter class."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        return MockBackendForCSP()

    @pytest.fixture
    def adapter(self, mock_backend):
        """Create a BackendAdapter with mock backend."""
        return BackendAdapter(mock_backend)

    def test_adapter_creation(self, adapter, mock_backend):
        """Test adapter creation."""
        assert adapter.backend is mock_backend

    def test_backend_property(self, adapter, mock_backend):
        """Test backend property returns the wrapped backend."""
        assert adapter.backend is mock_backend
        assert adapter._backend is mock_backend


class TestMessageReaderPushAdapterImpl:
    """Tests for MessageReaderPushAdapterImpl class."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        return MockBackendForCSP()

    def test_init_defaults(self, mock_backend):
        """Test default initialization."""
        impl = MessageReaderPushAdapterImpl(mock_backend)
        assert impl._backend is mock_backend
        assert impl._channels == set()
        assert impl._skip_own is True
        assert impl._skip_history is True
        assert impl._running_event.is_set() is False

    def test_init_with_channels(self, mock_backend):
        """Test initialization with channels."""
        channels = {"general", "support"}
        impl = MessageReaderPushAdapterImpl(
            mock_backend,
            channels=channels,
            skip_own=False,
            skip_history=False,
        )
        assert impl._channels == channels
        assert impl._skip_own is False
        assert impl._skip_history is False

    def test_start_creates_thread(self, mock_backend, mocker):
        """Test that start creates and starts a thread."""
        impl = MessageReaderPushAdapterImpl(mock_backend)
        # Mock push_tick since CSP engine isn't running
        mocker.patch.object(impl, "push_tick")
        # Mock _run to prevent thread from doing async work
        mocker.patch.object(impl, "_run")
        impl.start(datetime.now(), datetime.now() + timedelta(hours=1))  # noqa: DTZ005

        assert impl._running_event.is_set() is True
        assert impl._thread is not None
        # Thread may finish quickly since _run is mocked, so just verify it was created

        # Cleanup
        impl._running_event.clear()
        if impl._thread.is_alive():
            impl._thread.join(timeout=1.0)

    def test_stop_stops_thread(self, mock_backend, mocker):
        """Test that stop stops the thread."""
        impl = MessageReaderPushAdapterImpl(mock_backend)
        # Mock push_tick since CSP engine isn't running
        mocker.patch.object(impl, "push_tick")
        # Mock _run to prevent thread from doing async work
        mocker.patch.object(impl, "_run")
        impl.start(datetime.now(), datetime.now() + timedelta(hours=1))  # noqa: DTZ005
        impl.stop()

        assert impl._running_event.is_set() is False


class TestChannelResolution:
    """Tests for channel name resolution."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend with channels."""
        backend = MockBackendForCSP()
        backend.add_channel("C123", "general")
        backend.add_channel("C456", "support")
        return backend

    @pytest.mark.asyncio
    async def test_resolve_channel_by_id(self, mock_backend):
        """Test resolving channel by ID."""
        impl = MessageReaderPushAdapterImpl(mock_backend, channels={"C123"})

        # Simulate connection
        await mock_backend.connect()
        await impl._resolve_channels(mock_backend)

        assert "C123" in impl._resolved_channel_ids

    @pytest.mark.asyncio
    async def test_resolve_channel_by_name(self, mock_backend):
        """Test resolving channel by name."""
        impl = MessageReaderPushAdapterImpl(mock_backend, channels={"general"})

        await mock_backend.connect()
        await impl._resolve_channels(mock_backend)

        # Should resolve "general" to "C123"
        assert "C123" in impl._resolved_channel_ids

    @pytest.mark.asyncio
    async def test_resolve_mixed_channels(self, mock_backend):
        """Test resolving mix of IDs and names."""
        impl = MessageReaderPushAdapterImpl(
            mock_backend,
            channels={"C123", "support"},  # ID  # Name
        )

        await mock_backend.connect()
        await impl._resolve_channels(mock_backend)

        assert "C123" in impl._resolved_channel_ids
        assert "C456" in impl._resolved_channel_ids

    @pytest.mark.asyncio
    async def test_resolve_unknown_channel_not_found(self, mock_backend):
        """Test that unknown channels are not added to resolved set."""
        impl = MessageReaderPushAdapterImpl(mock_backend, channels={"unknown_channel"})

        await mock_backend.connect()
        await impl._resolve_channels(mock_backend)

        # The channel was not found by ID or name, so it gets added as-is
        assert "unknown_channel" in impl._resolved_channel_ids

    @pytest.mark.asyncio
    async def test_resolve_empty_channels(self, mock_backend):
        """Test resolving with no channels specified."""
        impl = MessageReaderPushAdapterImpl(mock_backend, channels=set())

        await mock_backend.connect()
        await impl._resolve_channels(mock_backend)

        assert impl._resolved_channel_ids == set()


class TestSendMessagesThread:
    """Tests for _send_messages_thread function."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        reset_mock_tracking()
        return MockBackendForCSP()

    def test_send_messages(self, mock_backend):
        """Test sending messages through the thread."""
        queue = Queue()
        thread = threading.Thread(
            target=_send_messages_thread,
            args=(queue, mock_backend),
            daemon=True,
        )
        thread.start()

        # Send a message
        msg = Message(channel=Channel(id="C123"), content="Hello!")
        queue.put(msg)

        # Send stop signal
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        # Verify message was sent
        assert len(mock_backend.sent_messages) == 1
        assert mock_backend.sent_messages[0].content == "Hello!"
        assert mock_backend.sent_messages[0].channel_id == "C123"

    def test_send_passes_channel_named_without_id(self, mock_backend, monkeypatch):
        received = []

        async def send_message(self, channel, content, **kwargs):
            received.append(channel)
            return Message(id="sent", content=content)

        monkeypatch.setattr(MockBackendForCSP, "send_message", send_message)
        queue = Queue()
        queue.put(Message(channel=Channel(name="chatom-test"), content="Hello!"))
        queue.put(Message(channel=Channel(id="C123", name="general"), content="Hello!"))
        queue.put(None)
        _send_messages_thread(queue, mock_backend)
        assert received[0] == Channel(name="chatom-test")
        assert received[1] == "C123"

    def test_send_callback_receives_actual_platform_message_id(self, mock_backend):
        from unittest.mock import Mock

        queue = Queue()
        original = Message(channel=Channel(id="C123"), content="Hello!")
        queue.put(original)
        queue.put(None)
        callback = Mock()
        _send_messages_thread(queue, mock_backend, on_sent=callback)
        callback.assert_called_once_with(original, mock_backend.sent_messages[0])
        assert callback.call_args.args[1].id == "msg_0"

    def test_upload_callback_receives_separate_platform_id(self, mock_backend, monkeypatch):
        from unittest.mock import Mock

        from chatom.base import Attachment

        async def upload_file(self, channel, **kwargs):
            return Message(id="uploaded", channel=Channel(id=channel))

        monkeypatch.setattr(MockBackendForCSP, "upload_file", upload_file, raising=False)
        original = Message(channel=Channel(id="C123"), content="file", attachments=[Attachment(filename="file.txt", data=b"text")])
        queue = Queue()
        queue.put(original)
        queue.put(None)
        callback = Mock()
        _send_messages_thread(queue, mock_backend, on_sent=callback)
        assert callback.call_count == 2
        uploaded_original, sent = callback.call_args.args
        assert sent.id == "uploaded" and uploaded_original.channel_id == "C123"
        assert uploaded_original.attachments[0].filename == "file.txt"

    def test_legacy_publish_override_preserves_send_callback(self, mock_backend):
        from unittest.mock import Mock

        class LegacyAdapter(BackendAdapter):
            def publish(self, msg):
                return super().publish(msg)

        adapter = LegacyAdapter(mock_backend)
        callback = Mock()
        adapter.set_message_callback(callback)

        @csp.graph
        def graph():
            adapter.publish(csp.const(Message(channel=Channel(id="C123"), content="Reply")))

        csp.run(graph, starttime=datetime(2026, 1, 1, tzinfo=UTC), endtime=timedelta(milliseconds=10))
        callback.assert_called_once()
        assert callback.call_args.args[1].id == "msg_0"

    def test_send_multiple_messages(self, mock_backend):
        """Test sending multiple messages."""
        queue = Queue()
        thread = threading.Thread(
            target=_send_messages_thread,
            args=(queue, mock_backend),
            daemon=True,
        )
        thread.start()

        # Send messages
        for i in range(5):
            msg = Message(channel=Channel(id="C123"), content=f"Message {i}")
            queue.put(msg)

        # Send stop signal
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        assert len(mock_backend.sent_messages) == 5

    def test_send_message_with_attachments(self, mock_backend):
        """Test that attachments are forwarded as kwargs to send_message."""
        from chatom.base.attachment import Attachment

        queue = Queue()
        thread = threading.Thread(
            target=_send_messages_thread,
            args=(queue, mock_backend),
            daemon=True,
        )
        thread.start()

        att = Attachment(filename="report.pdf", url="https://example.com/report.pdf")
        msg = Message(
            channel=Channel(id="C123"),
            content="Here's the report",
            attachments=[att],
        )
        queue.put(msg)
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        assert len(mock_backend.sent_messages) == 1
        assert _mock_sent_kwargs[0]["attachments"] == [att]

    def test_send_message_with_embeds(self, mock_backend):
        """Test that embeds are forwarded as kwargs to send_message."""
        from chatom.base.embed import Embed

        queue = Queue()
        thread = threading.Thread(
            target=_send_messages_thread,
            args=(queue, mock_backend),
            daemon=True,
        )
        thread.start()

        embed = Embed(title="Status", description="All good")
        msg = Message(
            channel=Channel(id="C123"),
            content="Status update",
            embeds=[embed],
        )
        queue.put(msg)
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        assert len(mock_backend.sent_messages) == 1
        assert _mock_sent_kwargs[0]["embeds"] == [embed]

    def test_send_discord_message_with_its_own_components(self, mock_backend):
        """A DiscordMessage holds components as a list of Discord payloads, with or without any in it."""
        from chatom.discord import DiscordMessage

        queue = Queue()
        thread = threading.Thread(target=_send_messages_thread, args=(queue, mock_backend), daemon=True)
        thread.start()

        row = {"type": 1, "components": [{"type": 2, "custom_id": "acknowledge", "label": "Ack", "style": 1}]}
        queue.put(DiscordMessage(channel=Channel(id="C123"), content="plain"))
        queue.put(DiscordMessage(channel=Channel(id="C123"), content="with buttons", components=[row]))
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        assert [message.content for message in mock_backend.sent_messages] == ["plain", "with buttons"]
        assert "components" not in _mock_sent_kwargs[0]
        assert _mock_sent_kwargs[1]["components"] == [row]

    def test_send_message_without_attachments_no_kwargs(self, mock_backend):
        """Test that no extra kwargs are passed when there are no attachments."""
        queue = Queue()
        thread = threading.Thread(
            target=_send_messages_thread,
            args=(queue, mock_backend),
            daemon=True,
        )
        thread.start()

        msg = Message(channel=Channel(id="C123"), content="Plain message")
        queue.put(msg)
        queue.put(None)
        queue.join()
        thread.join(timeout=2.0)

        assert len(mock_backend.sent_messages) == 1
        assert _mock_sent_kwargs[0] == {}


class TestCSPGraphExecution:
    """Tests for CSP graph execution with the adapter."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        reset_mock_tracking()
        return MockBackendForCSP()

    def test_publish_single_message(self, mock_backend):
        """Test publishing a single message through CSP."""
        adapter = BackendAdapter(mock_backend)

        @csp.graph
        def test_graph():
            msg = csp.const(Message(channel=Channel(id="C123"), content="Test message"))
            adapter.publish(msg)

        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        # Give thread time to process
        import time

        time.sleep(0.2)

        assert len(mock_backend.sent_messages) >= 1
        assert mock_backend.sent_messages[0].content == "Test message"

    def test_publish_multiple_messages(self, mock_backend):
        """Test publishing multiple messages through CSP."""
        adapter = BackendAdapter(mock_backend)

        @csp.node
        def generate_messages() -> ts[Message]:
            with csp.alarms():
                a_msg = csp.alarm(Message)

            with csp.start():
                csp.schedule_alarm(
                    a_msg,
                    timedelta(milliseconds=10),
                    Message(channel=Channel(id="C1"), content="First"),
                )
                csp.schedule_alarm(
                    a_msg,
                    timedelta(milliseconds=20),
                    Message(channel=Channel(id="C2"), content="Second"),
                )

            if csp.ticked(a_msg):
                return a_msg

        @csp.graph
        def test_graph():
            messages = generate_messages()
            adapter.publish(messages)

        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        import time

        time.sleep(0.3)

        assert len(mock_backend.sent_messages) >= 2

    def test_publish_presence(self, mock_backend):
        """Test publishing presence updates."""
        adapter = BackendAdapter(mock_backend)

        @csp.graph
        def test_graph():
            presence = csp.const("available")
            adapter.publish_presence(presence)

        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        import time

        time.sleep(0.2)

        assert "available" in mock_backend.presence_updates


class TestMessageReaderFunction:
    """Tests for message_reader convenience function."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        reset_mock_tracking()
        backend = MockBackendForCSP()
        backend.add_channel("C123", "general")
        return backend

    def test_message_reader_returns_adapter(self, mock_backend):
        """Test that message_reader returns a CSP adapter."""
        # This is a CSP function, so we just verify it's callable
        # Full test requires running in a graph
        result = message_reader(mock_backend, channels={"C123"})
        # Result is a CSP wiring object
        assert result is not None


class TestMessageWriterNode:
    """Tests for message_writer CSP node."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        reset_mock_tracking()
        return MockBackendForCSP()

    def test_message_writer_sends_messages(self, mock_backend):
        """Test that message_writer sends messages."""

        @csp.graph
        def test_graph():
            msg = csp.const(Message(channel=Channel(id="C123"), content="Writer test"))
            message_writer(mock_backend, msg)

        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        import time

        time.sleep(0.2)

        assert len(mock_backend.sent_messages) >= 1
        assert mock_backend.sent_messages[0].content == "Writer test"


class TestBackendNotImplementedFetchChannel:
    """Tests for backends that don't implement fetch_channel."""

    @pytest.fixture
    def mock_backend_no_fetch(self):
        """Create a mock backend without fetch_channel."""

        class NoFetchBackend:
            connected = True

            async def fetch_channel(self, *args, **kwargs):
                raise NotImplementedError("Backend doesn't support fetch_channel")

            async def stream_messages(self, **kwargs):
                if False:
                    yield

        return NoFetchBackend()

    @pytest.mark.asyncio
    async def test_uses_channel_as_id_when_not_implemented(self, mock_backend_no_fetch):
        """Test that channels are used as IDs when fetch_channel not implemented."""
        impl = MessageReaderPushAdapterImpl(mock_backend_no_fetch, channels={"some_channel"})

        await impl._resolve_channels(mock_backend_no_fetch)

        # Should just add the channel as-is since fetch_channel raises NotImplementedError
        assert "some_channel" in impl._resolved_channel_ids


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.fixture
    def mock_backend(self):
        """Create a mock backend."""
        reset_mock_tracking()
        return MockBackendForCSP()

    def test_adapter_with_none_channels(self, mock_backend):
        """Test adapter with None channels."""
        adapter = BackendAdapter(mock_backend)

        @csp.graph
        def test_graph():
            # Should not raise
            messages = adapter.subscribe(channels=None)
            csp.add_graph_output("messages", messages)

        # Should complete without error (non-realtime to avoid event loop issues)
        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.1),
        )
        # No messages expected since backend has nothing to stream

    def test_adapter_with_empty_channels(self, mock_backend):
        """Test adapter with empty channels set."""
        adapter = BackendAdapter(mock_backend)

        @csp.graph
        def test_graph():
            messages = adapter.subscribe(channels=set())
            csp.add_graph_output("messages", messages)

        # Non-realtime to avoid event loop issues in CI
        csp.run(
            test_graph,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.1),
        )

    @pytest.mark.asyncio
    async def test_resolve_channels_with_exception(self, mock_backend):
        """Test channel resolution when backend raises exception."""

        class FailingBackend:
            connected = True
            config = MockBackendConfig()

            async def fetch_channel(self, *args, **kwargs):
                raise RuntimeError("Connection failed")

        backend = FailingBackend()
        impl = MessageReaderPushAdapterImpl(backend, channels={"failing_channel"})

        # Should not raise, should log warning and use channel as ID
        await impl._resolve_channels(backend)

        assert "failing_channel" in impl._resolved_channel_ids


class TestIntegrationScenarios:
    """Integration tests for realistic usage scenarios."""

    def test_publish_only_pattern(self):
        """Test a simple publish-only pattern (no subscription)."""
        reset_mock_tracking()
        backend = MockBackendForCSP()
        adapter = BackendAdapter(backend)

        @csp.graph
        def publish_bot():
            msg = csp.const(Message(channel=Channel(id="C123"), content="Hello from bot"))
            adapter.publish(msg)

        csp.run(
            publish_bot,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        import time

        time.sleep(0.3)

        # Check that message was published
        assert len(backend.sent_messages) >= 1
        assert backend.sent_messages[0].content == "Hello from bot"

    def test_scheduled_messages_pattern(self):
        """Test scheduling multiple messages over time."""
        reset_mock_tracking()
        backend = MockBackendForCSP()
        adapter = BackendAdapter(backend)

        @csp.node
        def schedule_messages() -> ts[Message]:
            with csp.alarms():
                alarm = csp.alarm(Message)

            with csp.start():
                for i in range(3):
                    csp.schedule_alarm(
                        alarm,
                        timedelta(milliseconds=10 * (i + 1)),
                        Message(channel=Channel(id="C123"), content=f"Scheduled {i}"),
                    )

            if csp.ticked(alarm):
                return alarm

        @csp.graph
        def scheduled_bot():
            messages = schedule_messages()
            adapter.publish(messages)

        csp.run(
            scheduled_bot,
            starttime=datetime.now(),  # noqa: DTZ005
            endtime=timedelta(seconds=0.5),
            realtime=True,
        )

        import time

        time.sleep(0.3)

        assert len(backend.sent_messages) >= 3

    def test_adapter_properties(self):
        """Test that adapter exposes backend correctly."""
        backend = MockBackendForCSP()
        adapter = BackendAdapter(backend)

        assert adapter.backend is backend
        assert adapter._backend is backend
