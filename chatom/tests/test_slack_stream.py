"""Tests for Slack Socket Mode events in SlackBackend.stream_messages and stream_events."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from chatom.base import ReactionEvent, ReactionEventType, User
from chatom.slack import SlackBackend, SlackConfig


class FakeSocketModeClient:
    """Stands in for slack_sdk's client and exposes the registered listener."""

    instance: "FakeSocketModeClient | None" = None

    def __init__(self, app_token, web_client):
        self.socket_mode_request_listeners = []
        self.send_socket_mode_response = AsyncMock()
        FakeSocketModeClient.instance = self

    async def connect(self):
        return None

    async def close(self):
        return None


def _request(event_type: str, ts: str, channel: str = "C1", text: str = "<@UBOT> /perms") -> SimpleNamespace:
    event = {"type": event_type, "user": "U1", "channel": channel, "text": text, "ts": ts}
    return SimpleNamespace(type="events_api", envelope_id=f"{event_type}-{ts}", payload={"event": event})


def _reaction(event_type: str, user: str = "U1", channel: str = "C1", item_type: str = "message", event_ts: str = "2.000100") -> SimpleNamespace:
    event = {
        "type": event_type,
        "user": user,
        "reaction": "thumbsup",
        "item_user": "UBOT",
        "item": {"type": item_type, "channel": channel, "ts": "1.000100"},
        "event_ts": event_ts,
    }
    return SimpleNamespace(type="events_api", envelope_id=f"{event_type}-{user}-{channel}", payload={"event": event})


async def _stream(requests: list[SimpleNamespace], key=lambda message: message.id, method: str = "stream_messages", **kwargs) -> list:
    """Feed ``requests`` to the stream's listener and return ``key`` of each event yielded."""
    real_sleep = asyncio.sleep

    async def no_wait(delay, *args, **kwargs):
        return await real_sleep(0)

    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-test", app_token="xapp-test"))
    backend.connected = True
    backend._async_client = SimpleNamespace()
    FakeSocketModeClient.instance = None
    yielded = []
    with (
        patch("slack_sdk.socket_mode.aiohttp.SocketModeClient", FakeSocketModeClient),
        patch.object(SlackBackend, "get_bot_info", AsyncMock(return_value=User(id="UBOT"))),
        patch.object(SlackBackend, "_fetch_user_by_id", AsyncMock(return_value=None)),
        patch.object(SlackBackend, "_fetch_channel_by_id", AsyncMock(return_value=None)),
        patch.object(SlackBackend, "_resolve_channel_id", AsyncMock(side_effect=lambda channel: channel)),
        patch("chatom.slack.backend.asyncio.sleep", no_wait),
    ):
        stream = getattr(backend, method)(**{"skip_history": False, **kwargs})
        first = asyncio.ensure_future(stream.__anext__())
        while FakeSocketModeClient.instance is None or not FakeSocketModeClient.instance.socket_mode_request_listeners:
            await real_sleep(0)
        client = FakeSocketModeClient.instance
        for request in requests:
            await client.socket_mode_request_listeners[0](client, request)
        yielded.append(key(await first))
        while True:
            try:
                yielded.append(key(await asyncio.wait_for(stream.__anext__(), timeout=0.2)))
            except (TimeoutError, StopAsyncIteration):
                break
        await stream.aclose()
    return yielded


@pytest.mark.asyncio
async def test_a_mention_is_yielded_once_for_its_message_and_app_mention_events():
    assert await _stream([_request("message", "1.000100"), _request("app_mention", "1.000100")]) == ["1.000100"]


@pytest.mark.asyncio
async def test_a_retried_event_is_yielded_once():
    assert await _stream([_request("app_mention", "1.000100"), _request("app_mention", "1.000100")]) == ["1.000100"]


@pytest.mark.asyncio
async def test_distinct_messages_are_all_yielded():
    requests = [_request("message", "1.000100"), _request("message", "1.000200"), _request("message", "1.000100", channel="C2")]
    assert await _stream(requests) == ["1.000100", "1.000200", "1.000100"]


@pytest.mark.asyncio
async def test_streamed_text_is_unescaped_and_typed_markup_is_not_a_mention():
    request = _request("message", "1.000100", text="&lt;@U9&gt; a &lt; b <@U2>")
    [message] = await _stream([request], key=lambda message: message)
    assert message.content == "<@U9> a < b <@U2>"
    assert [user.id for user in message.mentions] == ["U2"]


@pytest.mark.asyncio
async def test_reactions_and_messages_share_the_event_stream():
    events = await _stream(
        [_request("message", "1.000100"), _reaction("reaction_added"), _reaction("reaction_removed")], key=lambda event: event, method="stream_events"
    )
    message, added, removed = events
    assert message.id == "1.000100"
    assert isinstance(added, ReactionEvent)
    assert added.event_type == ReactionEventType.ADDED
    assert removed.event_type == ReactionEventType.REMOVED
    assert (added.user_id, added.emoji.name, added.message_id, added.channel_id, added.backend) == ("U1", "thumbsup", "1.000100", "C1", "slack")
    assert added.message.author_id == "UBOT"


@pytest.mark.asyncio
async def test_reactions_are_filtered_like_messages():
    requests = [
        _reaction("reaction_added", user="UBOT"),
        _reaction("reaction_added", channel="C2"),
        _reaction("reaction_added", item_type="file"),
        _reaction("reaction_added", user="U2"),
    ]
    events = await _stream(requests, key=lambda event: event.user_id, method="stream_events", channel="C1")
    assert events == ["U2"]


@pytest.mark.asyncio
async def test_reactions_from_before_the_stream_are_skipped_with_history():
    events = await _stream(
        [_reaction("reaction_added", event_ts="1.0"), _request("message", "9999999999.000100")], method="stream_events", skip_history=True
    )
    assert events == ["9999999999.000100"]


@pytest.mark.asyncio
async def test_stream_messages_ignores_reactions():
    assert await _stream([_reaction("reaction_added"), _request("message", "1.000100")]) == ["1.000100"]
