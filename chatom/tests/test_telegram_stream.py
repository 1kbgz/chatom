"""Tests for Telegram updates in TelegramBackend.stream_events."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import telegram

from chatom.base import InteractionType, ReactionEvent, ReactionEventType
from chatom.format import ComponentContainer, SelectOption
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
    assert backend._bot.allowed_updates == ["message", "message_reaction", "callback_query"]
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


def _press(update_id, data="acknowledge", chat=CHAT):
    message = telegram.Message(message_id=10, date=NOW, chat=chat)
    return telegram.Update(update_id, callback_query=telegram.CallbackQuery(id="77", from_user=ALICE, chat_instance="1", data=data, message=message))


@pytest.mark.asyncio
async def test_button_presses_become_interactions():
    backend = TelegramBackend(config=TelegramConfig(bot_token="token"))
    backend.connected = True

    class LiveBot(FakeBot):
        """Has no updates from before the stream started, which is what offset -1 asks for."""

        async def get_updates(self, offset, timeout, allowed_updates=None):
            return [] if offset == -1 else await super().get_updates(offset, timeout, allowed_updates)

    backend._bot = LiveBot([_press(1, chat=telegram.Chat(id=6, type="group")), _press(2)])
    backend._bot.answer_callback_query = AsyncMock()

    [pressed] = [interaction async for interaction in backend.stream_interactions(channel="5")]

    assert (pressed.id, pressed.type, pressed.action_id) == ("77", InteractionType.BUTTON, "acknowledge")
    assert (pressed.user_id, pressed.user.name, pressed.channel_id, pressed.message_id, pressed.backend) == ("9", "Alice", "5", "10", "telegram")
    assert pressed.channel.name == "team"
    assert backend._bot.answer_callback_query.await_count == 2
    assert backend._update_task is None


@pytest.mark.asyncio
async def test_event_and_interaction_streams_share_one_poller():
    backend = TelegramBackend(config=TelegramConfig(bot_token="token"))
    backend.connected = True
    backend._bot_user_id = "1"
    released = asyncio.Event()

    class HeldBot(FakeBot):
        async def get_updates(self, offset, timeout, allowed_updates=None):
            await released.wait()
            return await super().get_updates(offset, timeout, allowed_updates)

    backend._bot = HeldBot([_reaction(1, new=[telegram.ReactionTypeEmoji("👍")]), _press(2)])
    backend._bot.answer_callback_query = AsyncMock()
    events, interactions = backend.stream_events(skip_history=False), backend.stream_interactions()
    event, interaction = asyncio.ensure_future(events.__anext__()), asyncio.ensure_future(interactions.__anext__())
    for _ in range(5):
        await asyncio.sleep(0)
    released.set()

    assert isinstance(await event, ReactionEvent)
    assert (await interaction).action_id == "acknowledge"
    await events.aclose()
    await interactions.aclose()


@pytest.mark.asyncio
async def test_send_message_sends_buttons_as_an_inline_keyboard():
    backend = TelegramBackend(config=TelegramConfig(bot_token="token"))
    backend.connected = True
    sent = telegram.Message(message_id=10, date=NOW, chat=CHAT, text="hi")
    backend._bot = SimpleNamespace(send_message=AsyncMock(return_value=sent))
    components = ComponentContainer().add_button("Ack", "acknowledge").add_button("Docs", url="https://example.com")
    components.add_select("pick", [SelectOption(label="Production", value="prod")])

    await backend.send_message("5", "hi", components=components)

    [row] = backend._bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    assert [(button.text, button.callback_data, button.url) for button in row] == [
        ("Ack", "acknowledge", None),
        ("Docs", None, "https://example.com"),
    ]
