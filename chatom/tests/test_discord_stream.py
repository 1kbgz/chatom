"""Tests for Discord gateway events in DiscordBackend.stream_events."""

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from chatom.base import InteractionType, ReactionEvent, ReactionEventType
from chatom.discord import DiscordBackend, DiscordConfig


class FakeClient:
    """Records the event handlers stream_events registers."""

    def __init__(self):
        self.user = SimpleNamespace(id=1)
        self.handlers = {}

    def event(self, coro):
        self.handlers[coro.__name__] = coro
        return coro

    def is_ready(self):
        return True


def _payload(event_type: str = "REACTION_ADD", user_id: int = 9, channel_id: int = 7, emoji: discord.PartialEmoji | None = None):
    data = {
        "message_id": "5",
        "channel_id": str(channel_id),
        "user_id": str(user_id),
        "guild_id": "3",
        "message_author_id": "1",
        "burst": False,
        "type": 0,
    }
    return discord.RawReactionActionEvent(data, emoji or discord.PartialEmoji(name="👍"), event_type)


async def _events(payloads, **kwargs) -> list[ReactionEvent]:
    backend = DiscordBackend(config=DiscordConfig(bot_token="token"))
    client = FakeClient()
    backend._client = client
    stream = backend.stream_events(**kwargs)
    first = asyncio.ensure_future(stream.__anext__())
    while "on_raw_reaction_remove" not in client.handlers:
        await asyncio.sleep(0)
    for payload in payloads:
        name = "on_raw_reaction_add" if payload.event_type == "REACTION_ADD" else "on_raw_reaction_remove"
        await client.handlers[name](payload)
    events = [await first]
    while True:
        try:
            events.append(await asyncio.wait_for(stream.__anext__(), timeout=0.2))
        except TimeoutError:
            break
    await stream.aclose()
    return events


@pytest.mark.asyncio
async def test_raw_reaction_events_are_yielded():
    added, removed = await _events([_payload(), _payload("REACTION_REMOVE")])
    assert added.event_type == ReactionEventType.ADDED
    assert removed.event_type == ReactionEventType.REMOVED
    assert (added.user_id, added.message_id, added.channel_id, added.backend) == ("9", "5", "7", "discord")
    assert added.message.author_id == "1"
    assert (added.emoji.unicode, added.emoji.is_custom) == ("👍", False)


@pytest.mark.asyncio
async def test_custom_emoji_keeps_its_id_and_url():
    [event] = await _events([_payload(emoji=discord.PartialEmoji(name="party", id=123))])
    assert (event.emoji.name, event.emoji.id, event.emoji.unicode, event.emoji.is_custom) == ("party", "123", "", True)
    assert event.emoji.url == "https://cdn.discordapp.com/emojis/123.png"


@pytest.mark.asyncio
async def test_own_and_other_channel_reactions_are_skipped():
    events = await _events([_payload(user_id=1), _payload(channel_id=8), _payload(user_id=4)], channel="7")
    assert [event.user_id for event in events] == ["4"]


@pytest.mark.asyncio
async def test_registering_reactions_keeps_the_message_handler():
    backend = DiscordBackend(config=DiscordConfig(bot_token="token"))
    backend._client = FakeClient()
    stream = backend.stream_messages()
    pending = asyncio.ensure_future(stream.__anext__())
    while "on_raw_reaction_remove" not in backend._client.handlers:
        await asyncio.sleep(0)
    assert "on_message" in backend._client.handlers
    await backend._client.handlers["on_raw_reaction_add"](_payload())
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(asyncio.shield(pending), timeout=0.2)
    pending.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pending
    await stream.aclose()


def _interaction(custom_id: str = "acknowledge", channel_id: int = 7, component_type: int = 2, values=None, kind=discord.InteractionType.component):
    return SimpleNamespace(
        id=11,
        type=kind,
        data={"custom_id": custom_id, "component_type": component_type, "values": values or []},
        user=SimpleNamespace(id=9, name="alice"),
        channel_id=channel_id,
        channel=SimpleNamespace(name="ops"),
        message=SimpleNamespace(id=5),
        token="token-1",
        created_at=None,
        response=SimpleNamespace(is_done=lambda: False, defer=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_presses_and_choices_become_interactions():
    backend = DiscordBackend(config=DiscordConfig(bot_token="token"))
    backend._client = FakeClient()
    stream = backend.stream_interactions(channel="7")
    pending = asyncio.ensure_future(stream.__anext__())
    while "on_interaction" not in backend._client.handlers:
        await asyncio.sleep(0)

    other, command = _interaction(channel_id=8), _interaction(kind=discord.InteractionType.application_command)
    press, choice = _interaction(), _interaction("pick", component_type=3, values=["prod"])
    for interaction in (other, command, press, choice):
        await backend._client.handlers["on_interaction"](interaction)
    pressed, picked = await pending, await stream.__anext__()
    await stream.aclose()

    assert (pressed.type, pressed.action_id, pressed.user_id, pressed.channel_id) == (InteractionType.BUTTON, "acknowledge", "9", "7")
    assert (pressed.message_id, pressed.response_token, pressed.backend, pressed.channel.name) == ("5", "token-1", "discord", "ops")
    assert (picked.type, picked.action_id, picked.values) == (InteractionType.SELECT, "pick", ["prod"])
    # An interaction in another channel is still acknowledged, and one that is not from a component is left alone
    other.response.defer.assert_awaited_once()
    press.response.defer.assert_awaited_once()
    command.response.defer.assert_not_awaited()
