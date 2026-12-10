"""Tests for finding what a reply replies to, and separating quotes platforms put in a reply's text."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest
import telegram

from chatom.base import Channel, Message, MessageReference, Thread
from chatom.discord.backend import DiscordChannel, _discord_reply
from chatom.matrix import MatrixBackend
from chatom.slack import SlackBackend, SlackConfig, SlackMessage
from chatom.symphony import SymphonyMessage
from chatom.symphony.backend import _attach_reply
from chatom.telegram import TelegramMessage
from chatom.zulip import ZulipBackend, ZulipUser

RULE = "—" * 11


def _symphony_reply(header: str, quoted: str, reply: str) -> str:
    # Starts as logged by a dev bot on 2026-12-09; the rest follows the text it extracted.
    return f'<div data-format="PresentationML" data-version="2.0"><b>{header}</b><b>CCRT Bot Dev 09/12/26 @ 13:20</b><i>{quoted}</i><b>{RULE}</b>{reply}</div>'


def test_base_message_has_no_quote():
    assert Message(content="> quoted\n\nhello").split_reply_quote("> quoted\n\nhello") == ("> quoted\n\nhello", "")


@pytest.mark.parametrize("header", ["In reply to:", "En réponse à :"])
def test_symphony_reply_records_parent_and_quote_in_any_language(header):
    content = _symphony_reply(header, "i don't want to do this anymore :-(", "@CCRT Bot Dev /ask hey")
    message = _attach_reply(SymphonyMessage(id="m2", content=content, channel=Channel(id="room1")), "m1")

    assert message.reference == MessageReference(message_id="m1", channel_id="room1")
    assert message.reply_to.id == "m1"
    assert message.reply_to.content == f"{header}CCRT Bot Dev 09/12/26 @ 13:20i don't want to do this anymore :-("
    assert message.split_reply_quote(content) == ("@CCRT Bot Dev /ask hey", message.reply_to.content)
    assert message.split_reply_quote(message._parse_symphony_content(content)) == ("@CCRT Bot Dev /ask hey", message.reply_to.content)


def test_symphony_reply_to_a_reply_keeps_the_nested_quote_in_the_quote():
    nested = f"In reply to:Someone 09/12/26 @ 13:00earlier{RULE}@CCRT Bot Dev /ask old"
    message = _attach_reply(SymphonyMessage(id="m3", content=_symphony_reply("In reply to:", nested, "/ask new"), channel=Channel(id="room1")), "m2")

    body, quote = message.split_reply_quote(message.content)

    assert body == "/ask new"
    assert quote.endswith("@CCRT Bot Dev /ask old")


def test_symphony_message_without_parent_is_not_split():
    text = f"a{RULE}b"
    message = _attach_reply(SymphonyMessage(id="m1", content=text), None)

    assert message.reference is None and message.reply_to is None
    assert message.split_reply_quote(text) == (text, "")


def test_symphony_forward_has_a_parent_but_no_quote():
    message = _attach_reply(SymphonyMessage(id="m2", content="<div>forwarded</div>", channel=Channel(id="room1")), "m1")

    assert message.reply_to.id == "m1"
    assert message.reply_to.content == ""


ZULIP_QUOTE = "@_**Iago|5** [said](https://zulip.example.com/#narrow/channel/7-Denmark/topic/Castle/near/40):\n```quote\nFirst\n```\n"


@pytest.mark.parametrize("said", ["said", "a dit"])
def test_zulip_quote_and_reply_records_the_quoted_message(said):
    backend = ZulipBackend()
    backend.users.add(ZulipUser(id="5", name="Iago"))
    content = ZULIP_QUOTE.replace("[said]", f"[{said}]") + "@**Chatom Bot|1** /ask why"

    message = backend._message_from_api({"id": 41, "type": "stream", "stream_id": 7, "display_recipient": "Denmark", "content": content})

    assert message.reference == MessageReference(message_id="40", channel_id="7")
    assert (message.reply_to.id, message.reply_to.content, message.reply_to.author.name) == ("40", "First", "Iago")
    assert message.split_reply_quote(content) == ("@**Chatom Bot|1** /ask why", ZULIP_QUOTE.replace("[said]", f"[{said}]").strip())


def test_zulip_quoted_authors_silent_mention_is_not_a_mention():
    backend = ZulipBackend()
    content = ZULIP_QUOTE.replace("Iago|5", "Chatom Bot|1") + "thanks"

    message = backend._message_from_api({"id": 41, "type": "stream", "stream_id": 7, "display_recipient": "Denmark", "content": content})

    assert message.mentions == []
    assert message.reply_to.author.id == "1"


def test_zulip_longer_fence_and_plain_messages():
    backend = ZulipBackend()
    quote = "@_**Iago|5** [said](https://zulip.example.com/#narrow/dm/5-Iago/near/40):\n````quote\nuse ```code```\n````\n"

    quoted = backend._message_from_api({"id": 41, "type": "private", "content": quote + "ok"})
    plain = backend._message_from_api({"id": 42, "type": "stream", "stream_id": 7, "content": "```quote\nnot a reply\n```\nok"})

    assert quoted.reply_to.content == "use ```code```"
    assert quoted.split_reply_quote(quote + "ok")[0] == "ok"
    assert plain.reply_to is None and plain.reference is None


def _matrix_event(body: str, reply_to: str | None = "$parent") -> dict:
    content = {"msgtype": "m.text", "body": body}
    if reply_to:
        content["m.relates_to"] = {"m.in_reply_to": {"event_id": reply_to}}
    return {"type": "m.room.message", "event_id": "$reply", "sender": "@bob:example.org", "origin_server_ts": 1_700_000_000_000, "content": content}


def test_matrix_reply_fallback_becomes_the_replied_to_message():
    body = "> <@alice:example.org> first line\n> second line\n\n@bot:example.org /ask why"
    message = MatrixBackend()._parse_message_event(_matrix_event(body), "!room:example.org")

    assert (message.reply_to.id, message.reply_to.author_id, message.reply_to.content) == ("$parent", "@alice:example.org", "first line\nsecond line")
    assert message.split_reply_quote(body) == ("@bot:example.org /ask why", "> <@alice:example.org> first line\n> second line")


def test_matrix_quote_in_a_message_that_is_not_a_reply_is_kept():
    body = "> a quote I typed\n\nmy answer"
    message = MatrixBackend()._parse_message_event(_matrix_event(body, reply_to=None), "!room:example.org")

    assert message.reply_to is None
    assert message.split_reply_quote(body) == (body, "")


def test_matrix_reply_without_fallback_has_no_quote():
    message = MatrixBackend()._parse_message_event(_matrix_event("just the reply"), "!room:example.org")

    assert message.reply_to is None
    assert message.reference.message_id == "$parent"
    assert message.split_reply_quote("just the reply") == ("just the reply", "")


def test_telegram_reply_carries_the_replied_to_message():
    chat = telegram.Chat(id=5, type="group")
    alice = telegram.User(id=9, first_name="Alice", is_bot=False)
    original = telegram.Message(message_id=10, date=datetime(2026, 12, 10, tzinfo=UTC), chat=chat, text="original", from_user=alice)
    reply = telegram.Message(
        message_id=11, date=datetime(2026, 12, 10, tzinfo=UTC), chat=chat, text="/ask why", from_user=alice, reply_to_message=original
    )

    message = TelegramMessage.from_telegram_message(reply)

    assert (message.reply_to_id, message.reply_to.content, message.reply_to.author_id) == ("10", "original", "9")
    assert message.split_reply_quote("/ask why") == ("/ask why", "")


def test_discord_resolved_reply_carries_the_replied_to_message():
    replied = MagicMock(spec=discord.Message, id=10, content="original", author=SimpleNamespace(id=9))
    msg = SimpleNamespace(reference=SimpleNamespace(message_id=10, channel_id=7, resolved=replied))
    channel = DiscordChannel(id="7")

    reference, reply_to = _discord_reply(msg, channel)

    assert reference == MessageReference(message_id="10", channel_id="7")
    assert (reply_to.id, reply_to.content, reply_to.author_id) == ("10", "original", "9")


def test_discord_unresolved_reply_keeps_only_the_reference():
    msg = SimpleNamespace(reference=SimpleNamespace(message_id=10, channel_id=7, resolved=None))

    reference, reply_to = _discord_reply(msg, DiscordChannel(id="7"))

    assert reference.message_id == "10" and reply_to is None
    assert _discord_reply(SimpleNamespace(reference=None), DiscordChannel(id="7")) == (None, None)


@pytest.mark.asyncio
async def test_slack_thread_reply_fetches_the_thread_root(monkeypatch):
    calls = []

    async def read_thread(self, channel, thread_id, limit=100):
        calls.append((channel, thread_id, limit))
        yield SlackMessage(id=thread_id, content="root")

    monkeypatch.setattr(SlackBackend, "read_thread", read_thread)
    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-test"))
    reply = SlackMessage(id="2.0", content="/ask why", channel=Channel(id="C1"), thread=Thread(id="1.0"))
    root = SlackMessage(id="1.0", content="root", channel=Channel(id="C1"))

    assert (await backend.fetch_replied_message(reply)).content == "root"
    assert await backend.fetch_replied_message(root) is None
    assert calls == [("C1", "1.0", 1)]


@pytest.mark.asyncio
async def test_default_fetch_returns_what_the_platform_sent():
    reply_to = TelegramMessage(id="10", content="original")

    assert await ZulipBackend().fetch_replied_message(TelegramMessage(id="11", reply_to=reply_to)) is reply_to
    assert await ZulipBackend().fetch_replied_message(TelegramMessage(id="12")) is None
