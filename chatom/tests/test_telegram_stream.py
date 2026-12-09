"""Tests for Telegram updates in TelegramBackend.stream_events."""

import asyncio
from datetime import UTC, datetime

import pytest
import telegram

from chatom.base import ReactionEvent, ReactionEventType
from chatom.telegram import TelegramBackend, TelegramConfig, TelegramMessage

NOW = datetime(2026, 12, 9, tzinfo=UTC)
CHAT = telegram.Chat(id=5, type="group", title="team")
ALICE = telegram.User(id=9, first_name="Alice", is_bot=False)
BOT = telegram.User(id=1, first_name="Bot", is_bot=True)


class FakeBot:
    """Serves one batch of updates, then stops the polling loop."""

    def __init__(self, updates):
        self.updates = updates
        self.allowed_updates = None

    async def get_updates(self, offset, timeout, allowed_updates=None):
        if self.updates is None:
            raise asyncio.CancelledError
        self.allowed_updates = allowed_updates
        updates, self.updates = self.updates, None
        return updates


def _reaction(update_id, old=(), new=(), user=ALICE, chat=CHAT):
    reacted = telegram.MessageReactionUpdated(chat=chat, message_id=10, date=NOW, old_reaction=list(old), new_reaction=list(new), user=user)
    return telegram.Update(update_id, message_reaction=reacted)


async def _events(updates, **kwargs):
    backend = TelegramBackend(config=TelegramConfig(bot_token="token"))
    backend.connected = True
    backend._bot = FakeBot(updates)
    backend._bot_user_id = "1"
    events = [event async for event in backend.stream_events(skip_history=False, **kwargs)]
    return backend, events


@pytest.mark.asyncio
async def test_reaction_updates_become_added_and_removed_events():
    thumbs, heart, custom = telegram.ReactionTypeEmoji("👍"), telegram.ReactionTypeEmoji("❤"), telegram.ReactionTypeCustomEmoji("99")
    backend, events = await _events([_reaction(1, old=[thumbs, heart], new=[heart, custom])])
    assert backend._bot.allowed_updates == ["message", "message_reaction"]
    added, removed = events
    assert isinstance(added, ReactionEvent)
    assert (added.event_type, added.emoji.id, added.emoji.is_custom) == (ReactionEventType.ADDED, "99", True)
    assert (removed.event_type, removed.emoji.unicode) == (ReactionEventType.REMOVED, "👍")
    assert (added.user_id, added.message_id, added.channel_id, added.backend, added.timestamp) == ("9", "10", "5", "telegram", NOW)


@pytest.mark.asyncio
async def test_own_other_chat_and_anonymous_reactions():
    thumbs = telegram.ReactionTypeEmoji("👍")
    other = telegram.Chat(id=6, type="group")
    updates = [_reaction(1, new=[thumbs], user=BOT), _reaction(2, new=[thumbs], chat=other), _reaction(3, new=[thumbs], user=None)]
    _, events = await _events(updates, channel="5")
    [anonymous] = events
    assert anonymous.user is None


@pytest.mark.asyncio
async def test_stream_messages_still_yields_only_messages():
    message = telegram.Message(message_id=11, date=NOW, chat=CHAT, text="hi", from_user=ALICE)
    backend = TelegramBackend(config=TelegramConfig(bot_token="token"))
    backend.connected = True
    backend._bot = FakeBot([_reaction(1, new=[telegram.ReactionTypeEmoji("👍")]), telegram.Update(2, message=message)])
    backend._bot_user_id = "1"
    messages = [m async for m in backend.stream_messages(skip_history=False)]
    assert [(type(m), m.id) for m in messages] == [(TelegramMessage, "11")]
