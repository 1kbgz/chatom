"""Tests for Symphony backend fetch_messages range + pagination logic."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chatom.base import InteractionType, Message, ReactionEventType
from chatom.symphony.backend import SymphonyBackend, _message_identifiers
from chatom.symphony.channel import SymphonyChannel
from chatom.symphony.config import SymphonyConfig


def _make_v4_message(message_id: str, timestamp_ms: int, user_id: int = 1001):
    """Create a mock V4Message-like object."""
    msg = SimpleNamespace()
    msg.message_id = message_id
    msg.message = f"<messageML>Message {message_id}</messageML>"
    msg.timestamp = timestamp_ms
    msg.user = SimpleNamespace(user_id=user_id)
    return msg


def _make_messages_in_range(start_ms: int, end_ms: int, count: int):
    """Create `count` messages evenly spaced between start_ms and end_ms."""
    if count == 0:
        return []
    step = (end_ms - start_ms) // max(count, 1)
    return [_make_v4_message(f"msg_{i}", start_ms + i * step) for i in range(count)]


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


class TestMessageIdentifiers:
    def test_returns_stream_and_message_ids(self):
        message = SimpleNamespace(
            stream=SimpleNamespace(stream_id="stream-1"),
            message_id="message-1",
        )

        assert _message_identifiers(message) == ("stream-1", "message-1")

    @pytest.mark.parametrize(
        "message",
        [
            SimpleNamespace(stream=None, message_id="message-1"),
            SimpleNamespace(stream=SimpleNamespace(stream_id=None), message_id="message-1"),
            SimpleNamespace(stream=SimpleNamespace(stream_id="stream-1"), message_id=None),
        ],
    )
    def test_returns_none_when_an_id_is_missing(self, message):
        assert _message_identifiers(message) is None


class TestMessageAuthors:
    def test_history_preserves_author_display_name(self):
        backend = SymphonyBackend()
        message = _make_v4_message("message-1", 1000, user_id=1001)
        message.user.display_name = "Taylor Example"
        message.user.username = "texample"

        converted = backend._convert_messages([message], "stream-1")[0]

        assert converted.author.id == "1001"
        assert converted.author.name == "Taylor Example"
        assert converted.author.display_name == "Taylor Example"
        assert converted.author.handle == "texample"

    def test_history_keeps_data_and_mentions(self):
        message = _make_v4_message("message-1", 1000)
        message.data = '{"0": {"type": "com.symphony.user.mention", "id": [{"type": "com.symphony.user.userId", "value": 349}]}}'

        converted = SymphonyBackend()._convert_messages([message], "stream-1")[0]

        assert converted.data == message.data
        assert [user.id for user in converted.mentions] == ["349"]


@pytest.fixture
def backend():
    """Create a SymphonyBackend with mocked internals."""
    b = object.__new__(SymphonyBackend)
    b._bdk = MagicMock()
    b._bot_user_id_int = 9999
    b._stream_cache = {}
    b._connected = True
    return b


@pytest.fixture
def mock_list_messages(backend):
    """Set up the mock for message_service.list_messages."""
    msg_service = MagicMock()
    msg_service.list_messages = AsyncMock()
    backend._bdk.messages.return_value = msg_service
    return msg_service.list_messages


def _make_side_effect(all_messages):
    """Simulate the Symphony API: messages with timestamp >= since, oldest-first,
    paginated via skip/limit."""

    async def _side_effect(stream_id, since, skip=0, limit=500):
        matching = [m for m in all_messages if m.timestamp >= since]
        return matching[skip : skip + limit]

    return _side_effect


class TestFetchRange:
    """_fetch_range: newest-first results, range bounds, full pagination."""

    def test_returns_most_recent_limit_newest_first(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(minutes=30)), _ms(now - timedelta(minutes=1)), 200)
        mock_list_messages.side_effect = _make_side_effect(all_messages)

        result = asyncio.run(backend._fetch_range("stream123", limit=50, since_ms=None, until_ms=None))

        assert len(result) == 50
        ts = [m.created_at for m in result]
        assert ts == sorted(ts, reverse=True)  # newest-first
        assert {m.id for m in result} == {m.message_id for m in all_messages[-50:]}

    def test_no_lower_bound_widens_window(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        old = _make_messages_in_range(_ms(now - timedelta(days=3, hours=12)), _ms(now - timedelta(days=3)), 20)
        mock_list_messages.side_effect = _make_side_effect(old)

        result = asyncio.run(backend._fetch_range("stream123", limit=20, since_ms=None, until_ms=None))

        assert len(result) == 20
        ts = [m.created_at for m in result]
        assert ts == sorted(ts, reverse=True)

    def test_since_lower_bound(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(hours=2)), _ms(now - timedelta(minutes=1)), 120)
        mock_list_messages.side_effect = _make_side_effect(all_messages)
        since = _ms(now - timedelta(minutes=30))

        result = asyncio.run(backend._fetch_range("stream123", limit=500, since_ms=since, until_ms=None))

        assert result
        assert all(_ms(m.created_at) >= since for m in result)

    def test_until_upper_bound(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(hours=2)), _ms(now - timedelta(minutes=1)), 120)
        mock_list_messages.side_effect = _make_side_effect(all_messages)
        until = _ms(now - timedelta(minutes=30))

        result = asyncio.run(backend._fetch_range("stream123", limit=500, since_ms=None, until_ms=until))

        assert result
        assert all(_ms(m.created_at) <= until for m in result)

    def test_range_between_bounds(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(hours=2)), _ms(now - timedelta(minutes=1)), 120)
        mock_list_messages.side_effect = _make_side_effect(all_messages)
        since = _ms(now - timedelta(minutes=90))
        until = _ms(now - timedelta(minutes=30))

        result = asyncio.run(backend._fetch_range("stream123", limit=500, since_ms=since, until_ms=until))

        assert result
        assert all(since <= _ms(m.created_at) <= until for m in result)

    def test_full_pagination_no_duplicates(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(minutes=30)), _ms(now - timedelta(minutes=1)), 800)
        mock_list_messages.side_effect = _make_side_effect(all_messages)

        result = asyncio.run(backend._fetch_range("stream123", limit=800, since_ms=None, until_ms=None))

        ids = [m.id for m in result]
        assert len(ids) == len(set(ids))
        assert mock_list_messages.call_count >= 2  # skip pagination engaged

    def test_pages_by_time_when_the_pod_ignores_skip(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(hours=2)), _ms(now - timedelta(minutes=1)), 1200)

        async def ignores_skip(stream_id, since, skip=0, limit=500):
            return [m for m in all_messages if m.timestamp >= since][:limit]

        mock_list_messages.side_effect = ignores_skip

        result = asyncio.run(backend._fetch_range("stream123", limit=2000, since_ms=_ms(now - timedelta(hours=3)), until_ms=None))

        assert [m.id for m in result] == [m.message_id for m in reversed(all_messages)]

    def test_message_without_text_is_left_out(self, backend):
        deleted = _make_v4_message("deleted", 1000)
        deleted.message = None

        converted = backend._convert_messages([deleted, _make_v4_message("kept", 2000)], "stream-1")

        assert [m.id for m in converted] == ["kept"]

    def test_empty_channel(self, backend, mock_list_messages):
        mock_list_messages.side_effect = _make_side_effect([])
        result = asyncio.run(backend._fetch_range("stream123", limit=50, since_ms=None, until_ms=None))
        assert result == []

    def test_backstop_prevents_infinite_pagination(self, backend, mock_list_messages):
        mock_list_messages.side_effect = _make_side_effect([])
        result = asyncio.run(backend._fetch_range("stream123", limit=50, since_ms=None, until_ms=None))
        assert result == []
        assert mock_list_messages.call_count <= 15


class TestToEpochMs:
    """_to_epoch_ms coerces the range bounds."""

    def test_none(self):
        assert SymphonyBackend._to_epoch_ms(None) is None

    def test_aware_datetime(self):
        dt = datetime(2026, 7, 17, 18, 51, tzinfo=UTC)
        assert SymphonyBackend._to_epoch_ms(dt) == int(dt.timestamp() * 1000)

    def test_naive_datetime_assumed_utc(self):
        dt = datetime(2026, 7, 17, 18, 51)  # noqa: DTZ001
        assert SymphonyBackend._to_epoch_ms(dt) == int(dt.replace(tzinfo=UTC).timestamp() * 1000)

    def test_message_uses_created_at(self):
        created = datetime(2026, 7, 17, 18, 51, tzinfo=UTC)
        msg = Message(id="x", content="hi", created_at=created)
        assert SymphonyBackend._to_epoch_ms(msg) == int(created.timestamp() * 1000)

    def test_string_epoch(self):
        assert SymphonyBackend._to_epoch_ms("1716850000000") == 1716850000000


class TestFetchMessagesDispatch:
    """The public fetch_messages resolves bounds and returns newest-first."""

    def test_after_datetime_sets_lower_bound(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(hours=2)), _ms(now - timedelta(minutes=1)), 60)
        mock_list_messages.side_effect = _make_side_effect(all_messages)
        cutoff = now - timedelta(minutes=30)

        with patch.object(SymphonyBackend, "_resolve_channel_id", new=AsyncMock(return_value="stream123")):
            result = asyncio.run(backend.fetch_messages("stream123", limit=500, after=cutoff))

        assert result
        assert all(_ms(m.created_at) >= _ms(cutoff) for m in result)
        ts = [m.created_at for m in result]
        assert ts == sorted(ts, reverse=True)

    def test_default_returns_recent_newest_first(self, backend, mock_list_messages):
        now = datetime.now(UTC)
        all_messages = _make_messages_in_range(_ms(now - timedelta(minutes=20)), _ms(now - timedelta(minutes=1)), 40)
        mock_list_messages.side_effect = _make_side_effect(all_messages)

        with patch.object(SymphonyBackend, "_resolve_channel_id", new=AsyncMock(return_value="stream123")):
            result = asyncio.run(backend.fetch_messages("stream123", limit=10))

        assert len(result) == 10
        ts = [m.created_at for m in result]
        assert ts == sorted(ts, reverse=True)
        assert {m.id for m in result} == {m.message_id for m in all_messages[-10:]}


class _FakeUserService:
    """Stands in for the BDK user service, recording which endpoint was used."""

    def __init__(self, *, admin_allowed: bool, by_ids_allowed: bool = True, in_pod: bool = True, account_type: str = "NORMAL"):
        self.admin_allowed = admin_allowed
        self.by_ids_allowed = by_ids_allowed
        self.in_pod = in_pod
        self.account_type = account_type
        self.calls: list[str] = []

    async def list_users_by_ids(self, ids, local=False):
        self.calls.append("list_users_by_ids")
        if not self.by_ids_allowed:
            raise RuntimeError("not permitted")
        if local and not self.in_pod:
            return {"users": []}
        return {"users": [{"id": ids[0], "display_name": "Tim Paine", "department": "Research", "account_type": self.account_type}]}

    async def get_user_detail(self, user_id):
        self.calls.append("get_user_detail")
        if not self.admin_allowed:
            raise RuntimeError("(403) Forbidden")
        return {"id": user_id, "display_name": "Tim Paine"}


@pytest.mark.asyncio
async def test_user_detail_prefers_the_non_admin_endpoint():
    """A bot without admin rights must still resolve users.

    Regression: _fetch_user_by_id called only get_user_detail, which is an admin
    endpoint and returns 403 on a shared pod, so every lookup by id came back
    None even though list_users_by_ids carries the same fields.
    """
    service = _FakeUserService(admin_allowed=False)

    detail = await SymphonyBackend._user_detail(service, 349026222366053)

    assert detail is not None
    assert service.calls == ["list_users_by_ids"]


@pytest.mark.asyncio
async def test_user_detail_falls_back_to_admin_endpoint():
    """If the non-admin endpoint is unavailable, the admin one is still tried."""
    service = _FakeUserService(admin_allowed=True, by_ids_allowed=False)

    detail = await SymphonyBackend._user_detail(service, 1)

    assert detail is not None
    assert service.calls == ["list_users_by_ids", "list_users_by_ids", "get_user_detail"]


@pytest.mark.asyncio
async def test_user_detail_searches_the_directory_for_a_user_outside_the_pod():
    service = _FakeUserService(admin_allowed=False, in_pod=False)

    detail = await SymphonyBackend._user_detail(service, 1)

    assert detail is not None
    assert service.calls == ["list_users_by_ids", "list_users_by_ids"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("account_type", "is_bot"), [("NORMAL", False), ("SYSTEM", True)])
async def test_user_fetched_by_id_has_department_and_bot_flag(account_type, is_bot):
    backend = SymphonyBackend()
    backend._bdk = MagicMock()
    backend._bdk.users.return_value = _FakeUserService(admin_allowed=False, account_type=account_type)

    user = await backend.fetch_user("349026222366053")

    assert user.department == "Research"
    assert user.account_type == account_type
    assert user.is_bot is is_bot


@pytest.mark.asyncio
async def test_user_detail_returns_none_when_both_fail():
    service = _FakeUserService(admin_allowed=False, by_ids_allowed=False)

    assert await SymphonyBackend._user_detail(service, 1) is None


class TestInternalReactions:
    """Reactions go through Symphony's internal maestro service, opt-in only."""

    def test_message_id_is_converted_to_standard_base64(self):
        """The reaction service matches on the padded, non-URL-safe alphabet."""
        assert SymphonyBackend._standard_base64_message_id("XiIv3APOCgkFmgERKMwe8n___l7sy8bgbQ") == "XiIv3APOCgkFmgERKMwe8n///l7sy8bgbQ=="
        assert SymphonyBackend._standard_base64_message_id("ab-cd_ef") == "ab+cd/ef"

    def test_character_passes_through(self):
        assert SymphonyBackend._reaction_emoji("\N{THUMBS UP SIGN}") == "\N{THUMBS UP SIGN}"

    @pytest.mark.parametrize(
        ("shortname", "expected"),
        [
            (":thumbsup:", "\N{THUMBS UP SIGN}"),
            ("thumbsup", "\N{THUMBS UP SIGN}"),
            ("+1", "\N{THUMBS UP SIGN}"),
            ("white_check_mark", "\N{WHITE HEAVY CHECK MARK}"),
            ("ROCKET", "\N{ROCKET}"),
        ],
    )
    def test_shortnames_are_translated(self, shortname, expected):
        """Reactions are named by shortname elsewhere in chatom, as Slack does.

        Symphony answers REACTIONS_INVALID_EMOJI for a shortname, so refusing
        one would make callers special-case Symphony, which is what the common
        frontend exists to avoid.
        """
        assert SymphonyBackend._reaction_emoji(shortname) == expected

    def test_blank_and_untranslatable_are_refused(self):
        for rejected in ("", "   "):
            with pytest.raises(ValueError, match="non-empty"):
                SymphonyBackend._reaction_emoji(rejected)
        with pytest.raises(ValueError, match="could not be translated"):
            SymphonyBackend._reaction_emoji("definitely_not_an_emoji")

    def test_emoji_object_needs_a_unicode_value(self):
        from chatom.base import Emoji

        assert SymphonyBackend._reaction_emoji(Emoji(name="thumbsup", unicode="\N{THUMBS UP SIGN}")) == "\N{THUMBS UP SIGN}"
        # Falls back to the name when unicode is absent but the name is known.
        assert SymphonyBackend._reaction_emoji(Emoji(name="thumbsup")) == "\N{THUMBS UP SIGN}"
        with pytest.raises(ValueError, match="no unicode value"):
            SymphonyBackend._reaction_emoji(Emoji(name="custom-company-logo"))

    def test_capability_is_declared_only_when_opted_in(self):
        from chatom.base.capabilities import Capability
        from chatom.symphony import SymphonyConfig

        base = {"host": "pod.example.com", "bot_username": "bot"}
        off = SymphonyBackend(config=SymphonyConfig(**base))
        on = SymphonyBackend(config=SymphonyConfig(**base, use_internal_reactions=True))

        assert not off.capabilities.supports(Capability.EMOJI_REACTIONS)
        assert on.capabilities.supports(Capability.EMOJI_REACTIONS)

        # The shared module-level constant must not be mutated.
        from chatom.base import SYMPHONY_CAPABILITIES

        assert not SYMPHONY_CAPABILITIES.supports(Capability.EMOJI_REACTIONS)

    @pytest.mark.asyncio
    async def test_reacting_without_the_flag_is_refused(self):
        from chatom.symphony import SymphonyConfig

        backend = SymphonyBackend(config=SymphonyConfig(host="pod.example.com", bot_username="bot"))
        with pytest.raises(NotImplementedError, match="use_internal_reactions"):
            await backend.add_reaction(message="abc", emoji="\N{THUMBS UP SIGN}")
        with pytest.raises(NotImplementedError, match="use_internal_reactions"):
            await backend.remove_reaction(message="abc", emoji="\N{THUMBS UP SIGN}")


class TestFetchReactions:
    @pytest.mark.asyncio
    async def test_refused_without_the_flag(self):
        with pytest.raises(NotImplementedError, match="use_internal_reactions"):
            await SymphonyBackend().fetch_reactions("message-1")

    @pytest.mark.asyncio
    async def test_returns_each_reaction_oldest_first(self):
        backend = SymphonyBackend(config=SymphonyConfig(host="pod.example.com", use_internal_reactions=True))
        backend._bdk = MagicMock()
        backend._bdk._bot_session.session_token = asyncio.sleep(0, "token")
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"reactions": {"\N{EYES}": [{"userId": 2, "ts": 2000}], "\N{THUMBS UP SIGN}": [{"userId": 1, "ts": 1000}, {"userId": 2, "ts": 3000}]}}
        ).encode()

        with patch("chatom.symphony.backend.urlopen", return_value=response) as opened:
            reactions = await backend.fetch_reactions("ab-cd_ef")

        request = opened.call_args.args[0]
        assert request.full_url.endswith("/maestro/reactions/v1/message?initialMessageId=ab%2Bcd%2Fef")
        assert request.get_method() == "GET"
        assert request.get_header("Sessiontoken") == "token"
        assert [(r.user_id, r.emoji.unicode, r.timestamp.timestamp()) for r in reactions] == [
            ("1", "\N{THUMBS UP SIGN}", 1.0),
            ("2", "\N{EYES}", 2.0),
            ("2", "\N{THUMBS UP SIGN}", 3.0),
        ]
        assert all(r.event_type == ReactionEventType.ADDED and r.backend == "symphony" for r in reactions)


class _FakeDatafeed:
    """Stands in for the BDK's datafeed loop, which runs until it is stopped."""

    def __init__(self):
        self.listeners = []
        self.starts = 0
        self.stops = 0
        self._stopped = asyncio.Event()

    def subscribe(self, listener):
        self.listeners.append(listener)

    def unsubscribe(self, listener):
        self.listeners.remove(listener)

    async def start(self):
        self.starts += 1
        await self._stopped.wait()

    async def stop(self):
        self.stops += 1
        self._stopped.set()

    async def press(self, stream_id, action, form_id="issue-7"):
        initiator = SimpleNamespace(user=SimpleNamespace(user_id=42, display_name="Taylor Example"))
        event = SimpleNamespace(
            stream=SimpleNamespace(stream_id=stream_id), form_message_id="form-message", form_id=form_id, form_values={"action": action}
        )
        for listener in list(self.listeners):
            await listener.on_symphony_elements_action(initiator, event)


@pytest.fixture
def streaming_backend():
    backend = SymphonyBackend()
    backend._bdk = MagicMock()
    return backend


class TestStreamInteractions:
    @pytest.mark.asyncio
    async def test_button_press_becomes_an_interaction(self, streaming_backend):
        datafeed = _FakeDatafeed()
        streaming_backend._bdk.datafeed.return_value = datafeed
        stream = streaming_backend.stream_interactions()
        pending = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0)

        with patch.object(SymphonyBackend, "_fetch_channel_by_id", AsyncMock(return_value=SymphonyChannel(id="stream-1", name="Support"))):
            await datafeed.press("stream-1", "acknowledge")
        interaction = await pending
        assert interaction.channel.name == "Support"

        assert interaction.type == InteractionType.BUTTON
        assert interaction.action_id == "acknowledge"
        assert interaction.user_id == "42"
        assert interaction.channel_id == "stream-1"
        assert interaction.message_id == "form-message"
        assert interaction.backend == "symphony"
        assert interaction.metadata == {"form_id": "issue-7", "form_values": {"action": "acknowledge"}}

        await stream.aclose()
        assert datafeed.listeners == []
        assert (datafeed.starts, datafeed.stops) == (1, 1)

    @pytest.mark.asyncio
    async def test_channel_filter_ignores_the_form_of_the_stream_id(self, streaming_backend):
        datafeed = _FakeDatafeed()
        streaming_backend._bdk.datafeed.return_value = datafeed
        stream = streaming_backend.stream_interactions(channel="ab-cd_ef")
        pending = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0)

        await datafeed.press("other", "ignored")
        await datafeed.press("ab+cd/ef==", "kept")

        assert (await pending).action_id == "kept"
        await stream.aclose()

    @pytest.mark.asyncio
    async def test_datafeed_is_shared_with_another_listener(self, streaming_backend):
        datafeed = _FakeDatafeed()
        streaming_backend._bdk.datafeed.return_value = datafeed

        async with streaming_backend._datafeed_listener(AsyncMock()):
            stream = streaming_backend.stream_interactions()
            pending = asyncio.ensure_future(anext(stream))
            await asyncio.sleep(0)
            await datafeed.press("stream-1", "acknowledge")
            await pending
            await stream.aclose()
            assert (datafeed.starts, datafeed.stops) == (1, 0)

        assert (datafeed.starts, datafeed.stops) == (1, 1)
