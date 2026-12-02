"""Tests for Message.mention_texts: the text in content that mentions each user."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chatom.base import User
from chatom.discord.message import DiscordMessage, mention_texts_in
from chatom.irc import IRCBackend, IRCConfig
from chatom.matrix import MatrixBackend
from chatom.telegram.message import TelegramMessage
from chatom.zulip import ZulipBackend, ZulipConfig
from chatom.zulip.user import ZulipUser


def test_discord_mention_texts():
    users = [User(id="1"), User(id="2"), User(id="3")]
    assert mention_texts_in("hi <@1> and <@!2>", users) == {"1": "<@1>", "2": "<@!2>"}
    message = DiscordMessage.from_api_response(
        {"id": "9", "content": "thanks <@5>", "author": {"id": "4", "username": "a"}, "mentions": [{"id": "5", "username": "b"}]}
    )
    assert message.mention_texts == {"5": "<@5>"}


@pytest.mark.asyncio
async def test_discord_history_includes_mentions():
    pytest.importorskip("discord")
    from chatom.discord import DiscordBackend, DiscordConfig

    backend = DiscordBackend(config=DiscordConfig(token="x"))
    tim = SimpleNamespace(id=7, name="tim", bot=False, discriminator="0", __str__=lambda self: "tim")
    native_message = SimpleNamespace(
        id=1,
        content="hi <@7>",
        created_at=datetime.now(UTC),
        author=SimpleNamespace(id=2),
        channel=SimpleNamespace(id=3),
        guild=None,
        edited_at=None,
        mentions=[tim],
        attachments=[],
    )

    async def history(**_):
        yield native_message

    backend._client = MagicMock()
    backend._client.fetch_channel = AsyncMock(return_value=SimpleNamespace(history=history))
    [message] = await backend.fetch_messages("3", limit=1)
    assert [user.id for user in message.mentions] == ["7"]
    assert message.mention_texts == {"7": "<@7>"}


class TestTelegram:
    def test_member_mentions_use_utf16_offsets(self):
        # "👋 " is three UTF-16 code units, so Alice starts at offset 3.
        message = TelegramMessage.from_api_response(
            {
                "message_id": 1,
                "chat": {"id": 1},
                "text": "👋 Alice /logs",
                "entities": [{"type": "text_mention", "offset": 3, "length": 5, "user": {"id": 42, "first_name": "Alice"}}],
            }
        )
        assert [user.id for user in message.mentions] == ["42"]
        assert message.mention_texts == {"42": "Alice"}

    def test_username_mentions_resolve_through_a_lookup(self):
        message = TelegramMessage.from_api_response(
            {
                "message_id": 1,
                "chat": {"id": 1},
                "text": "/logs --from @alice @nobody",
                "entities": [{"type": "mention", "offset": 13, "length": 6}, {"type": "mention", "offset": 20, "length": 7}],
            }
        )
        known = {"alice": User(id="42", handle="alice")}
        message.resolve_username_mentions(known.get)
        assert [user.id for user in message.mentions] == ["42"]
        assert message.mention_texts == {"42": "@alice"}


class TestZulip:
    @pytest.fixture
    def backend(self):
        instance = ZulipBackend(config=ZulipConfig(site="https://example.zulipchat.com", email="chatom@example.com", api_key="secret"))
        instance.users.add(ZulipUser(id="3", name="Cordelia Lear"))
        return instance

    def _message(self, backend, content):
        return backend._message_from_api({"id": 1, "type": "stream", "stream_id": 7, "sender_id": 2, "content": content, "flags": []})

    def test_mentions_with_ids_or_known_names(self, backend):
        message = self._message(backend, "/logs --from @**Iago|2** --to @**Cordelia Lear** @**all**")
        assert [user.id for user in message.mentions] == ["2", "3"]
        assert message.mention_texts == {"2": "@**Iago|2**", "3": "@**Cordelia Lear**"}

    @pytest.mark.asyncio
    async def test_unknown_names_are_looked_up(self, backend):
        async def fetch_user(name=None, **_):
            return ZulipUser(id="9", name=name) if name == "Hamlet" else None

        message = self._message(backend, "hi @_**Hamlet** and @**Nobody**")
        with patch.object(ZulipBackend, "fetch_user", side_effect=fetch_user):
            await backend._resolve_named_mentions(message)
        assert message.mention_texts == {"9": "@_**Hamlet**"}


def test_matrix_mention_texts_come_from_pills():
    event = {
        "type": "m.room.message",
        "event_id": "$1",
        "sender": "@bob:hs",
        "origin_server_ts": 1_700_000_000_000,
        "content": {
            "msgtype": "m.text",
            "body": "chatom-bot: /logs --from Alice &amp; Co",
            "format": "org.matrix.custom.html",
            "formatted_body": '<a href="https://matrix.to/#/@bot:hs">chatom-bot</a>: /logs --from <a href="https://matrix.to/#/@alice:hs">Alice &amp; Co</a>',
        },
    }
    message = MatrixBackend()._parse_message_event(event, "!room:hs")
    assert message is not None
    assert message.mention_texts == {"@bot:hs": "chatom-bot", "@alice:hs": "Alice & Co"}


@pytest.mark.asyncio
async def test_irc_at_nick_is_a_mention():
    backend = IRCBackend(config=IRCConfig(nickname="bot"))
    message = backend._make_message({}, "alice!u@h", "PRIVMSG", "#chatom", "bot: /logs --from @carol, ask @bot or mail x@y")
    assert [user.id for user in message.mentions] == ["bot", "carol"]
    assert message.mention_texts == {"bot": "bot", "carol": "@carol"}
