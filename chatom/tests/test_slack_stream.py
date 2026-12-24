"""Tests for Slack Socket Mode events in SlackBackend.stream_messages and stream_events."""

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from chatom.base import Attachment, AttachmentType, Embed, InteractionType, ReactionEvent, ReactionEventType, User
from chatom.format import ComponentContainer
from chatom.slack import SlackBackend, SlackChannel, SlackConfig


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


@pytest.mark.asyncio
async def test_send_message_sends_embeds_as_attachments():
    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-test"))
    backend.connected = True
    post = AsyncMock(return_value={"ok": True, "ts": "1.0", "message": {"text": "hi"}})
    backend._async_client = SimpleNamespace(chat_postMessage=post)

    await backend.send_message("C1", "hi", embeds=[Embed(title="Warning", description="Disk full", color=0xD29922)])

    assert "embeds" not in post.await_args.kwargs
    (attachment,) = post.await_args.kwargs["attachments"]
    assert attachment["color"] == "#d29922"
    assert [block["text"]["text"] for block in attachment["blocks"]] == ["*Warning*", "Disk full"]


def _press(action_id: str = "acknowledge", channel: str = "C1", **action) -> SimpleNamespace:
    payload = {
        "type": "block_actions",
        "user": {"id": "U1", "username": "alice"},
        "channel": {"id": channel},
        "container": {"message_ts": "1.000100", "channel_id": channel},
        "response_url": "https://hooks.example/1",
        "actions": [{"type": "button", "action_id": action_id, "value": "7", "action_ts": "2.5", **action}],
    }
    return SimpleNamespace(type="interactive", envelope_id=f"press-{action_id}", payload=payload)


@contextlib.asynccontextmanager
async def _socket_backend():
    """A connected backend whose Socket Mode client is the fake, with no waiting for the connection."""
    real_sleep = asyncio.sleep

    async def no_wait(delay, *args, **kwargs):
        return await real_sleep(0)

    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-test", app_token="xapp-test"))
    backend.connected = True
    backend._async_client = SimpleNamespace()
    FakeSocketModeClient.instance = None
    with (
        patch("slack_sdk.socket_mode.aiohttp.SocketModeClient", FakeSocketModeClient),
        patch.object(SlackBackend, "get_bot_info", AsyncMock(return_value=User(id="UBOT"))),
        patch.object(SlackBackend, "_fetch_user_by_id", AsyncMock(return_value=None)),
        patch.object(SlackBackend, "_fetch_channel_by_id", AsyncMock(return_value=None)),
        patch.object(SlackBackend, "_resolve_channel_id", AsyncMock(side_effect=lambda channel: channel)),
        patch("chatom.slack.backend.asyncio.sleep", no_wait),
    ):
        yield backend


async def _next(stream):
    """Start waiting for the stream's next event, once its listener is registered."""
    pending = asyncio.ensure_future(stream.__anext__())
    for _ in range(20):
        await asyncio.sleep(0)
    return pending


@pytest.mark.asyncio
async def test_presses_and_choices_become_interactions():
    async with _socket_backend() as backend:
        SlackBackend._fetch_channel_by_id.return_value = SlackChannel(id="C1", name="general")
        stream = backend.stream_interactions(channel="C1")
        pending = await _next(stream)
        client = FakeSocketModeClient.instance
        for request in (_press("other", channel="C2"), _press(), _press("pick", type="static_select", value=None, selected_option={"value": "prod"})):
            await client.socket_mode_request_listeners[0](client, request)
        pressed, picked = await pending, await stream.__anext__()
        await stream.aclose()

    assert (pressed.type, pressed.action_id, pressed.values) == (InteractionType.BUTTON, "acknowledge", ["7"])
    assert (pressed.user_id, pressed.user.name, pressed.channel_id, pressed.message_id) == ("U1", "alice", "C1", "1.000100")
    assert pressed.channel.name == "general"
    assert (pressed.response_token, pressed.backend, pressed.created_at.timestamp()) == ("https://hooks.example/1", "slack", 2.5)
    assert (picked.type, picked.action_id, picked.values) == (InteractionType.SELECT, "pick", ["prod"])


@pytest.mark.asyncio
async def test_event_and_interaction_streams_share_one_connection():
    async with _socket_backend() as backend:
        messages, interactions = backend.stream_messages(skip_history=False), backend.stream_interactions()
        message, interaction = await _next(messages), await _next(interactions)
        client = FakeSocketModeClient.instance
        client.close = AsyncMock()

        assert len(client.socket_mode_request_listeners) == 1
        for request in (_request("message", "1.000100"), _press()):
            await client.socket_mode_request_listeners[0](client, request)
        assert ((await message).id, (await interaction).action_id) == ("1.000100", "acknowledge")
        assert client.send_socket_mode_response.await_count == 2

        await messages.aclose()
        client.close.assert_not_awaited()
        await interactions.aclose()
        client.close.assert_awaited_once()
        assert backend._socket_client is None


@pytest.mark.asyncio
async def test_send_message_links_chatom_attachments_and_puts_text_before_components():
    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-test"))
    backend.connected = True
    post = AsyncMock(return_value={"ok": True, "ts": "1.0", "message": {"text": "hi"}})
    backend._async_client = SimpleNamespace(chat_postMessage=post)
    photo = Attachment(filename="chart.png", url="https://files.example/chart.png", attachment_type=AttachmentType.IMAGE)

    await backend.send_message("C1", "Deploy?", attachments=[photo], components=ComponentContainer().add_button("Go", "go"))

    sent = post.await_args.kwargs
    assert sent["attachments"] == [
        {
            "fallback": "chart.png",
            "title": "chart.png",
            "title_link": "https://files.example/chart.png",
            "image_url": "https://files.example/chart.png",
        }
    ]
    assert [block["type"] for block in sent["blocks"]] == ["section", "actions"]
    assert "components" not in sent
