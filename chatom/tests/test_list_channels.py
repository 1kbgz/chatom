"""Tests for listing the rooms a bot is in."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from chatom.backend import BackendBase
from chatom.base import ChannelType


@pytest.mark.asyncio
async def test_base_backend_cannot_list():
    class Minimal(BackendBase):
        name = "minimal"

        async def connect(self): ...
        async def disconnect(self): ...
        async def fetch_user(self, identifier=None, **kwargs): ...
        async def fetch_channel(self, identifier=None, **kwargs): ...
        async def fetch_messages(self, *args, **kwargs): ...
        async def send_message(self, *args, **kwargs): ...

    with pytest.raises(NotImplementedError):
        await Minimal().list_channels()


@pytest.mark.asyncio
async def test_slack_lists_conversations_across_pages():
    pytest.importorskip("slack_sdk")
    from chatom.slack import SlackBackend, SlackConfig

    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-x"))
    backend.connected = True
    backend._async_client = MagicMock()
    backend._async_client.users_conversations = AsyncMock(
        side_effect=[
            {
                "ok": True,
                "channels": [{"id": "C1", "name": "general", "is_channel": True}, {"id": "G1", "name": "ops", "is_private": True}],
                "response_metadata": {"next_cursor": "c2"},
            },
            {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U9"}], "response_metadata": {"next_cursor": ""}},
        ]
    )
    channels = await backend.list_channels()
    assert [channel.id for channel in channels] == ["C1", "G1", "D1"]
    assert [channel.channel_type for channel in channels] == [ChannelType.PUBLIC, ChannelType.PRIVATE, ChannelType.DIRECT]
    first = backend._async_client.users_conversations.call_args_list[0]
    assert first.kwargs["types"] == "public_channel,private_channel,mpim,im"
    assert first.kwargs["limit"] == 200
    assert first.kwargs["exclude_archived"] is True
    assert backend._async_client.users_conversations.call_args_list[1].kwargs["cursor"] == "c2"


@pytest.mark.asyncio
async def test_discord_lists_viewable_text_channels():
    pytest.importorskip("discord")
    from chatom.discord import DiscordBackend, DiscordConfig

    def text_channel(channel_id: int, name: str, viewable: bool, guild):
        channel = MagicMock(id=channel_id, guild=guild, topic="", position=0, nsfw=False, category_id=None)
        channel.name = name
        channel.type = SimpleNamespace(value=0)
        channel.permissions_for.return_value = SimpleNamespace(view_channel=viewable)
        return channel

    backend = DiscordBackend(config=DiscordConfig(token="x"))
    backend._client = MagicMock()
    guild_a, guild_b = MagicMock(id=1), MagicMock(id=2)
    guild_a.text_channels = [text_channel(10, "general", True, guild_a), text_channel(11, "secret", False, guild_a)]
    guild_b.text_channels = [text_channel(20, "ops", True, guild_b)]
    backend._client.guilds = [guild_a, guild_b]
    channels = await backend.list_channels()
    assert [(channel.id, channel.name) for channel in channels] == [("10", "general"), ("20", "ops")]


@pytest.mark.asyncio
async def test_zulip_lists_subscriptions():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._client = MagicMock()
    backend._client.get_subscriptions.return_value = {
        "result": "success",
        "subscriptions": [{"stream_id": 7, "name": "ops", "description": "Ops", "invite_only": True}],
    }
    (channel,) = await backend.list_channels()
    assert (channel.id, channel.name, channel.topic, channel.channel_type) == ("7", "ops", "Ops", ChannelType.PRIVATE)


@pytest.mark.asyncio
async def test_zulip_fetch_user_with_non_numeric_id_finds_nothing():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._client = MagicMock()
    assert await backend.fetch_user(id="alice") is None
    backend._client.get_user_by_id.assert_not_called()


def test_slack_private_flag_sets_private_type():
    pytest.importorskip("slack_sdk")
    from chatom.slack import SlackChannel

    assert SlackChannel(id="G1", is_private=True).channel_type == ChannelType.PRIVATE


@pytest.mark.asyncio
async def test_matrix_lists_joined_rooms():
    from chatom.matrix import MatrixBackend
    from chatom.matrix.channel import MatrixChannel

    backend = MatrixBackend()
    known = MatrixChannel(id="!a:example.org", name="ops", channel_type=ChannelType.PRIVATE)
    backend.channels.add(known)
    fresh = MatrixChannel(id="!b:example.org", name="tim", channel_type=ChannelType.DIRECT)
    backend._rooms = {"!a:example.org": MagicMock(), "!b:example.org": MagicMock()}
    backend._describe = AsyncMock(return_value=fresh)
    channels = await backend.list_channels()
    assert [(channel.id, channel.channel_type) for channel in channels] == [
        ("!a:example.org", ChannelType.PRIVATE),
        ("!b:example.org", ChannelType.DIRECT),
    ]
    # The cached room is not described again
    backend._describe.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [True, False], ids=["bdk-2-stream-list", "bdk-3-list"])
async def test_symphony_lists_bot_streams(wrapped):
    pytest.importorskip("symphony.bdk")
    from symphony.bdk.gen.pod_model.room_specific_stream_attributes import RoomSpecificStreamAttributes
    from symphony.bdk.gen.pod_model.stream_attributes import StreamAttributes
    from symphony.bdk.gen.pod_model.stream_type import StreamType

    # StreamList exists only in symphony-bdk-python 2.x; 3.x returns plain lists.
    wrap = pytest.importorskip("symphony.bdk.gen.pod_model.stream_list").StreamList if wrapped else list

    from chatom.symphony import SymphonyBackend, SymphonyConfig

    def stream(stream_id: str, kind: str, name: str | None = None):
        room = {"room_attributes": RoomSpecificStreamAttributes(name=name)} if name else {}
        return StreamAttributes(id=stream_id, stream_type=StreamType(type=kind), **room)

    backend = SymphonyBackend(config=SymphonyConfig())
    streams = MagicMock()
    pages = [[stream(f"r{n}", "ROOM", f"room {n}") for n in range(100)], [stream("i1", "IM"), stream("w1", "POST")]]
    # symphony-bdk-python 2.x, which the bots run, wraps each page in a StreamList that is not iterable.
    streams.list_streams = AsyncMock(side_effect=[wrap(page) for page in pages])
    backend._bdk = MagicMock()
    backend._bdk.streams.return_value = streams
    channels = await backend.list_channels()
    assert len(channels) == 101
    assert (channels[0].id, channels[0].name, channels[0].channel_type) == ("r0", "room 0", ChannelType.PRIVATE)
    assert (channels[-1].id, channels[-1].channel_type) == ("i1", ChannelType.DIRECT)
    assert [call.kwargs["skip"] for call in streams.list_streams.call_args_list] == [0, 100]
    assert streams.list_streams.call_args_list[0].kwargs["limit"] == 100


@pytest.mark.asyncio
async def test_irc_lists_joined_channels():
    from chatom.irc import IRCBackend, IRCConfig

    backend = IRCBackend(config=IRCConfig(nickname="bot"))
    await backend._handle_line(":bot!b@example.org JOIN #ops")
    await backend._handle_line(":bot!b@example.org JOIN #dev")
    await backend._handle_line(":bot!b@example.org JOIN #gone")
    await backend._handle_line(":alice!a@example.org JOIN #other")
    await backend._handle_line(":bot!b@example.org PART #dev :bye")
    await backend._handle_line(":op!o@example.org KICK #gone bot :out")
    assert [channel.id for channel in await backend.list_channels()] == ["#ops"]


@pytest.mark.asyncio
async def test_irc_forgets_joined_channels_on_disconnect():
    from chatom.irc import IRCBackend, IRCConfig

    backend = IRCBackend(config=IRCConfig(nickname="bot"))
    await backend._handle_line(":bot!b@example.org JOIN #ops")
    await backend.disconnect()
    assert await backend.list_channels() == []


@pytest.mark.asyncio
async def test_matrix_drops_rooms_the_bot_left():
    from chatom.matrix import MatrixBackend

    backend = MatrixBackend()
    handle = MagicMock()
    left = MagicMock(handles=[handle])
    backend._rooms = {"!a:example.org": MagicMock(handles=[]), "!b:example.org": left}
    backend._describe = AsyncMock(side_effect=lambda state: state)
    backend._on_sync(SimpleNamespace(rooms=SimpleNamespace(joined=[], left=["!b:example.org"])))
    assert list(backend._rooms) == ["!a:example.org"]
    handle.cancel.assert_called_once()
