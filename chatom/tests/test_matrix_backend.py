"""Focused tests for the Matrix backend."""

import asyncio
import types
from datetime import UTC, datetime

import pytest

from chatom.base import Channel, Presence, PresenceStatus, User, get_backend_type, mention_channel, mention_user
from chatom.format import Format, FormattedMessage
from chatom.matrix import (
    MatrixBackend,
    MatrixChannel,
    MatrixConfig,
    MatrixPresence,
    MatrixPresenceState,
    MatrixUser,
    MockMatrixBackend,
)


def test_config_loads_token_file(tmp_path):
    token_file = tmp_path / "matrix-token"
    token_file.write_text("secret-token\n")

    config = MatrixConfig(access_token=str(token_file), password="secret-password")

    assert config.access_token_str == "secret-token"
    assert config.password_str == "secret-password"
    assert "secret-token" not in repr(config)


def test_matrix_mentions_and_conversion_registration():
    user = MatrixUser(id="@alice:example.org", name="Alice")
    room = MatrixChannel(
        id="!room:example.org",
        name="General",
        canonical_alias="#general:example.org",
    )

    assert mention_user(user) == '<a href="https://matrix.to/#/@alice:example.org">Alice</a>'
    assert mention_channel(room) == '<a href="https://matrix.to/#/#general:example.org">General</a>'
    assert get_backend_type(User, "matrix") is MatrixUser
    assert get_backend_type(Channel, "matrix") is MatrixChannel
    assert get_backend_type(Presence, "matrix") is MatrixPresence


def test_parse_matrix_reply_event():
    backend = MatrixBackend()
    event = {
        "type": "m.room.message",
        "event_id": "$reply",
        "sender": "@alice:example.org",
        "origin_server_ts": 1_700_000_000_000,
        "content": {
            "msgtype": "m.text",
            "body": "reply",
            "format": "org.matrix.custom.html",
            "formatted_body": "<b>reply</b>",
            "m.relates_to": {"m.in_reply_to": {"event_id": "$parent"}},
        },
    }

    message = backend._parse_message_event(event, "!room:example.org")

    assert message is not None
    assert message.id == "$reply"
    assert message.author_id == "@alice:example.org"
    assert message.reference is not None
    assert message.reference.message_id == "$parent"
    assert message.formatted_content == "<b>reply</b>"
    assert message.created_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)


def test_formatted_message_mentions_become_matrix_links():
    backend = MatrixBackend()
    formatted = (
        FormattedMessage()
        .add_mention("@alice:example.org", "Alice")
        .channel_mention(MatrixChannel(id="!room:example.org", name="General"))
        .render(Format.HTML)
    )

    content = backend._message_content(formatted)

    assert 'href="https://matrix.to/#/@alice:example.org"' in content["formatted_body"]
    assert 'href="https://matrix.to/#/!room:example.org"' in content["formatted_body"]
    assert content["m.mentions"] == {"user_ids": ["@alice:example.org"]}


def test_html_body_fallback_keeps_line_and_paragraph_breaks():
    content = MatrixBackend()._message_content("<div><p>one,<br/>two</p><ul><li>a</li><li>b</li></ul><p>&amp; three</p></div>")

    assert content["body"] == "one,\ntwo\n\n- a\n- b\n\n& three"
    assert "m.mentions" not in content


def test_html_body_fallback_numbers_nests_and_separates_lists():
    content = MatrixBackend()._message_content("<b>Steps</b><ol><li>one<ul><li>a</li><li>b</li></ul></li><li>two</li></ol><b>After</b>")

    assert content["body"] == "Steps\n1. one\n  - a\n  - b\n2. two\n\nAfter"


def test_html_body_fallback_keeps_table_cells_apart():
    content = MatrixBackend()._message_content(
        "<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
    )

    assert content["body"] == "A | B\n1 | 2"


@pytest.fixture
def backend():
    result = MockMatrixBackend(
        config=MatrixConfig(
            homeserver="https://matrix.example.org",
            user_id="@bot:example.org",
            access_token="test-token",
            device_id="DEVICE",
        )
    )
    result.add_mock_user("@bot:example.org", "Bot", is_bot=True)
    result.add_mock_user("@alice:example.org", "Alice")
    result.add_mock_channel(
        "!general:example.org",
        "General",
        canonical_alias="#general:example.org",
    )
    return result


@pytest.mark.asyncio
async def test_mock_message_lifecycle_and_history(backend):
    await backend.connect()
    older = backend.add_mock_message(
        "!general:example.org",
        "@alice:example.org",
        "older",
        event_id="$older",
    )
    sent = await backend.send_message(
        "!general:example.org",
        "<b>Hello</b>",
        reply_to=older,
    )

    assert sent.content == "Hello"
    assert sent.formatted_content == "<b>Hello</b>"
    assert sent.reference.message_id == "$older"
    assert (await backend.fetch_messages("!general:example.org"))[0] == sent

    edited = await backend.edit_message(sent, "<i>Updated</i>")
    assert edited.content == "Updated"
    assert edited.is_edited
    assert backend.edited_messages == [edited]

    await backend.delete_message(sent)
    assert backend.deleted_messages == [("!general:example.org", sent.id)]
    assert await backend.fetch_messages("!general:example.org") == [older]


@pytest.mark.asyncio
async def test_mock_presence_and_streaming(backend):
    await backend.connect()
    backend.set_mock_presence(
        "@alice:example.org",
        MatrixPresenceState.UNAVAILABLE,
        "Lunch",
    )

    presence = await backend.get_presence("@alice:example.org")
    assert presence.status == PresenceStatus.IDLE
    assert presence.status_text == "Lunch"

    stream = backend.stream_messages("!general:example.org")
    backend.add_mock_message(
        "!general:example.org",
        "@alice:example.org",
        "Incoming",
        queue=True,
    )
    incoming = await asyncio.wait_for(anext(stream), timeout=1)
    await stream.aclose()
    assert incoming.content == "Incoming"


def test_bot_identity_properties() -> None:
    backend = MatrixBackend()
    assert backend.bot_user_id is None
    assert backend.bot_user_name is None

    backend._bot_user_id = "@bot:example.org"
    assert backend.bot_user_id == "@bot:example.org"
    assert backend.bot_user_name == "bot"


@pytest.mark.asyncio
async def test_operations_require_connection() -> None:
    backend = MatrixBackend()

    with pytest.raises(ConnectionError, match="Not connected to Matrix"):
        await backend.fetch_user("@alice:example.org")
    with pytest.raises(ConnectionError, match="Not connected to Matrix"):
        await backend.send_message("!room:example.org", "hi")

    backend.connected = True
    with pytest.raises(ConnectionError, match="Not connected to Matrix"):
        await backend.get_presence("@alice:example.org")


def test_parse_event_ignores_non_message_events() -> None:
    backend = MatrixBackend()
    member_event = {"type": "m.room.member", "event_id": "$m", "sender": "@alice:example.org", "content": {}}

    assert backend._parse_message_event(member_event, "!room:example.org") is None


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"body": "chatom-bot: /help", "m.mentions": {"user_ids": ["@bot:example.org", "@bot:example.org"]}}, ["@bot:example.org"]),
        (
            {"body": "bot: hi", "formatted_body": '<a href="https://matrix.to/#/@bot:example.org">bot</a>: hi'},
            ["@bot:example.org"],
        ),
        ({"body": "no one", "m.mentions": {}}, []),
    ],
)
def test_parse_event_reads_mentions(content, expected) -> None:
    backend = MatrixBackend()
    event = {"type": "m.room.message", "event_id": "$m", "sender": "@alice:example.org", "content": {"msgtype": "m.text", **content}}

    message = backend._parse_message_event(event, "!room:example.org")

    assert [user.id for user in message.mentions] == expected


def test_parse_event_reads_attribute_style_events() -> None:
    backend = MatrixBackend()
    event = types.SimpleNamespace(
        event_id="$attr",
        sender="@alice:example.org",
        body="plain text",
        server_timestamp=1_700_000_000_000,
    )

    message = backend._parse_message_event(event, "!room:example.org")

    assert message.id == "$attr"
    assert message.content == "plain text"
    assert message.author_id == "@alice:example.org"
    assert message.created_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)
    assert message.channel_id == "!room:example.org"
    assert message.reference is None


def test_parse_event_maps_thread_relation_and_transaction_id() -> None:
    backend = MatrixBackend()
    event = {
        "type": "m.room.message",
        "event_id": "$in-thread",
        "sender": "@alice:example.org",
        "content": {
            "msgtype": "m.notice",
            "body": "in thread",
            "m.relates_to": {"rel_type": "m.thread", "event_id": "$root"},
        },
        "unsigned": {"transaction_id": "txn-1"},
    }

    message = backend._parse_message_event(event, "!room:example.org")

    assert message.thread_id == "$root"
    assert message.reference is None
    assert message.msgtype == "m.notice"
    assert message.transaction_id == "txn-1"
    assert message.created_at is None
    assert message.raw is event


def test_parse_event_applies_replacement_content() -> None:
    backend = MatrixBackend()
    event = {
        "type": "m.room.message",
        "event_id": "$edit",
        "sender": "@alice:example.org",
        "content": {
            "msgtype": "m.text",
            "body": "* fixed",
            "m.new_content": {"msgtype": "m.text", "body": "fixed", "formatted_body": "<b>fixed</b>"},
            "m.relates_to": {"rel_type": "m.replace", "event_id": "$orig"},
        },
    }

    message = backend._parse_message_event(event, "!room:example.org")

    assert message.content == "fixed"
    assert message.formatted_content == "<b>fixed</b>"
    assert message.is_edited


def test_parse_event_without_sender_has_no_author() -> None:
    backend = MatrixBackend()
    event = {"type": "m.room.message", "event_id": "$anon", "content": {"body": "hi"}}

    message = backend._parse_message_event(event, "!room:example.org")

    assert message.author is None


def _event(event_id: str, ts: int) -> dict:
    return {
        "type": "m.room.message",
        "event_id": event_id,
        "sender": "@alice:example.org",
        "origin_server_ts": ts,
        "content": {"msgtype": "m.text", "body": event_id},
    }


def test_filter_message_bounds_accepts_message_objects() -> None:
    backend = MatrixBackend()
    first = backend._parse_message_event(_event("$a", 1_700_000_003_000), "!r:example.org")
    second = backend._parse_message_event(_event("$b", 1_700_000_002_000), "!r:example.org")
    third = backend._parse_message_event(_event("$c", 1_700_000_001_000), "!r:example.org")
    messages = [first, second, third]

    assert backend._filter_message_bounds(messages, second, None) == [second, third]
    assert backend._filter_message_bounds(messages, None, second) == [first, second]
    assert backend._filter_message_bounds(messages, "$unknown", "$also-unknown") == messages
    assert backend._filter_message_bounds(messages, None, None) == messages


def test_message_content_plain_text_skips_html() -> None:
    backend = MatrixBackend()

    assert backend._message_content("a <b>literal</b>", formatted=False) == {"msgtype": "m.text", "body": "a <b>literal</b>"}
    assert backend._message_content("a &amp; <b>b</b>") == {
        "msgtype": "m.text",
        "body": "a & b",
        "format": "org.matrix.custom.html",
        "formatted_body": "a &amp; <b>b</b>",
    }


def test_message_content_without_markup_is_sent_as_plain_text() -> None:
    backend = MatrixBackend()

    # HTML would collapse these newlines, and clients render formatted_body when present
    assert backend._message_content("> !ping\n\nPong! 1 < 2") == {"msgtype": "m.text", "body": "> !ping\n\nPong! 1 < 2"}


@pytest.mark.asyncio
async def test_mock_disconnect_clears_connection_state(backend) -> None:
    with pytest.raises(ConnectionError, match="Not connected to Matrix"):
        await backend.fetch_user("@alice:example.org")

    await backend.connect()
    assert backend.bot_user_id == "@bot:example.org"

    await backend.disconnect()
    assert not backend.connected
    assert backend.bot_user_id is None
    assert await backend.get_bot_info() is None


@pytest.mark.asyncio
async def test_mock_fetch_user_resolves_by_id_name_and_handle(backend) -> None:
    await backend.connect()
    alice = backend._mock_users["@alice:example.org"]

    assert await backend.fetch_user("@alice:example.org") is alice
    assert await backend.fetch_user(id="@alice:example.org") is alice
    assert await backend.fetch_user(User(id="@alice:example.org", name="x")) is alice
    assert await backend.fetch_user(alice) is alice
    assert await backend.fetch_user(name="ALICE") is alice
    assert await backend.fetch_user(handle="@ALICE:example.org") is alice
    assert await backend.fetch_user(name="nobody") is None
    assert await backend.fetch_user() is None


@pytest.mark.asyncio
async def test_mock_fetch_channel_resolves_by_id_alias_and_name(backend) -> None:
    await backend.connect()
    general = backend._mock_channels["!general:example.org"]

    assert await backend.fetch_channel("!general:example.org") is general
    assert await backend.fetch_channel(id="!general:example.org") is general
    assert await backend.fetch_channel("#general:example.org") is general
    assert await backend.fetch_channel(Channel(id="!general:example.org", name="x")) is general
    assert await backend.fetch_channel(general) is general
    assert await backend.fetch_channel(name="general") is general
    assert await backend.fetch_channel("#missing:example.org") is None
    assert await backend.fetch_channel(name="missing") is None
    assert await backend.fetch_channel() is None


@pytest.mark.asyncio
async def test_mock_send_records_thread_and_plain_content(backend) -> None:
    await backend.connect()

    sent = await backend.send_message("!general:example.org", "<b>raw</b>", thread="$root", formatted=False)

    assert sent.thread_id == "$root"
    assert sent.content == "<b>raw</b>"
    assert sent.formatted_content == ""
    assert backend.sent_messages == [sent]
    assert backend.sent_messages is not backend._sent_messages


@pytest.mark.asyncio
async def test_mock_edit_unformatted_and_unknown_event(backend) -> None:
    await backend.connect()
    message = backend.add_mock_message("!general:example.org", "@alice:example.org", "orig", event_id="$orig")

    edited = await backend.edit_message("$orig", "<i>raw</i>", channel="!general:example.org", formatted=False)

    assert edited is message
    assert edited.content == "<i>raw</i>"
    with pytest.raises(ValueError, match="Unknown Matrix event: \\$missing"):
        await backend.edit_message("$missing", "x", channel="!general:example.org")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("online", MatrixPresenceState.ONLINE),
        ("idle", MatrixPresenceState.UNAVAILABLE),
        ("away", MatrixPresenceState.UNAVAILABLE),
        ("offline", MatrixPresenceState.OFFLINE),
    ],
)
async def test_mock_set_presence_updates_bot_presence(backend, status, state) -> None:
    await backend.connect()

    await backend.set_presence(status, "note")

    presence = await backend.get_presence("@bot:example.org")
    assert presence.matrix_presence == state
    assert presence.status_text == "note"


@pytest.mark.asyncio
async def test_mock_set_presence_rejects_unknown_status(backend) -> None:
    await backend.connect()

    with pytest.raises(ValueError, match="Unsupported Matrix presence: dnd"):
        await backend.set_presence("dnd")


@pytest.mark.asyncio
async def test_mock_get_bot_info_returns_profile_or_placeholder(backend) -> None:
    await backend.connect()
    assert (await backend.get_bot_info()).name == "Bot"

    backend._bot_user_id = "@unknown:example.org"
    placeholder = await backend.get_bot_info()
    assert placeholder.id == "@unknown:example.org"
    assert placeholder.is_bot


@pytest.mark.asyncio
async def test_mock_stream_filters_channel_and_own_messages(backend) -> None:
    await backend.connect()
    backend.add_mock_channel("!other:example.org", "Other")
    backend.add_mock_message("!other:example.org", "@alice:example.org", "elsewhere", queue=True)
    backend.add_mock_message("!general:example.org", "@bot:example.org", "mine", queue=True)
    backend.add_mock_message("!general:example.org", "@alice:example.org", "wanted", queue=True)

    stream = backend.stream_messages("!general:example.org")
    first = await asyncio.wait_for(anext(stream), timeout=1)
    await stream.aclose()

    assert first.content == "wanted"


@pytest.mark.asyncio
async def test_mock_stream_can_include_own_messages(backend) -> None:
    await backend.connect()
    backend.add_mock_message("!general:example.org", "@bot:example.org", "mine", queue=True)

    stream = backend.stream_messages(skip_own=False)
    first = await asyncio.wait_for(anext(stream), timeout=1)
    await stream.aclose()

    assert first.content == "mine"
