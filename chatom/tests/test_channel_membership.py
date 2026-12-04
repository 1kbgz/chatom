"""Tests for checking whether one user is in a channel."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chatom.base import Channel, User


class TestDiscord:
    @pytest.fixture
    def setup(self):
        discord = pytest.importorskip("discord")
        from chatom.discord import DiscordBackend, DiscordConfig

        backend = DiscordBackend(config=DiscordConfig(token="x"))
        native = MagicMock()
        native.permissions_for.return_value = SimpleNamespace(view_channel=True)
        guild = MagicMock(id=5)
        guild.get_channel.return_value = native
        guild.fetch_member = AsyncMock(return_value=MagicMock())
        backend._client = MagicMock()
        backend._client.fetch_channel = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=5)))
        backend._client.get_guild.return_value = guild
        return discord, backend, native, guild

    @pytest.mark.asyncio
    async def test_a_member_who_can_view_the_channel(self, setup):
        _, backend, native, _ = setup
        assert await backend.is_channel_member("10", User(id="20"))
        native.permissions_for.return_value = SimpleNamespace(view_channel=False)
        assert not await backend.is_channel_member("10", "20")

    @pytest.mark.asyncio
    async def test_a_user_outside_the_server(self, setup):
        discord, backend, _, guild = setup
        guild.fetch_member.side_effect = discord.NotFound(MagicMock(status=404), "Unknown Member")
        assert not await backend.is_channel_member("10", "20")

    @pytest.mark.asyncio
    async def test_a_direct_message(self, setup):
        _, backend, _, _ = setup
        backend._client.fetch_channel.return_value = SimpleNamespace(recipient=SimpleNamespace(id=20))
        assert await backend.is_channel_member("10", "20")
        assert not await backend.is_channel_member("10", "21")

    @pytest.mark.asyncio
    async def test_members_are_everyone_who_can_view_the_channel(self, setup, monkeypatch):
        discord, backend, native, _ = setup

        def member(data, guild, state):
            user_id = int(data["user"]["id"])
            return SimpleNamespace(
                id=user_id,
                display_name=f"user{user_id}",
                name=f"user{user_id}",
                display_avatar=None,
                discriminator="0",
                global_name=None,
                bot=False,
                system=False,
            )

        monkeypatch.setattr(discord, "Member", member)
        full_page = [{"user": {"id": str(user_id)}} for user_id in range(1000)]
        backend._client.http.get_members = AsyncMock(side_effect=[full_page, [{"user": {"id": "1000"}}]])
        native.permissions_for.side_effect = lambda user: SimpleNamespace(view_channel=user.id % 2 == 0)
        with patch.object(type(backend), "fetch_channel", AsyncMock(return_value=Channel(id="10"))):
            members = await backend.fetch_channel_members("10")
        assert (len(members), members[-1].id, members[-1].name) == (501, "1000", "user1000")
        assert backend._client.http.get_members.call_args_list[1].args == (5, 1000, 999)

    @pytest.mark.asyncio
    async def test_direct_message_members_are_the_recipient_and_the_bot(self, setup):
        _, backend, _, _ = setup
        person = SimpleNamespace(
            id=20, display_name="Tim", name="tim", display_avatar=None, discriminator="0", global_name=None, bot=False, system=False
        )
        backend._client.user = SimpleNamespace(**{**vars(person), "id": 1, "display_name": "Bot", "name": "bot", "bot": True})
        backend._client.fetch_channel.return_value = SimpleNamespace(recipient=person)
        with patch.object(type(backend), "fetch_channel", AsyncMock(return_value=Channel(id="10"))):
            assert [user.id for user in await backend.fetch_channel_members("10")] == ["20", "1"]

    @pytest.mark.asyncio
    async def test_a_channel_name_is_found_in_any_server_without_a_configured_guild(self, setup):
        _, backend, _, _ = setup
        found = SimpleNamespace(id=30, name="bot-test", type=SimpleNamespace(value=0))
        servers = [MagicMock(id=1, fetch_channels=AsyncMock(return_value=[])), MagicMock(id=2, fetch_channels=AsyncMock(return_value=[found]))]

        async def fetch_guilds():
            for server in servers:
                yield server

        backend._client.fetch_guilds = fetch_guilds
        channel = await backend.fetch_channel_by_name("bot-test")
        assert (channel.id, channel.guild.id) == ("30", "2")


class TestTelegram:
    @pytest.fixture
    def backend(self):
        pytest.importorskip("telegram")
        from chatom.telegram import TelegramBackend, TelegramConfig

        instance = TelegramBackend(config=TelegramConfig(bot_token="x"))
        instance.connected = True
        instance._bot = MagicMock()
        return instance

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("status", "expected"), [("member", True), ("administrator", True), ("left", False), ("kicked", False)])
    async def test_chat_member_status(self, backend, status, expected):
        backend._bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=status))
        assert await backend.is_channel_member("-100", "42") is expected

    @pytest.mark.asyncio
    async def test_unknown_user_and_private_chat(self, backend):
        from telegram.error import BadRequest

        backend._bot.get_chat_member = AsyncMock(side_effect=BadRequest("User not found"))
        assert not await backend.is_channel_member("-100", "42")
        assert await backend.is_channel_member("42", "42")


@pytest.mark.asyncio
async def test_slack_lists_every_page_of_members():
    pytest.importorskip("slack_sdk")
    from chatom.slack import SlackBackend, SlackConfig

    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-x"))
    backend.connected = True
    backend._async_client = MagicMock()
    backend._async_client.conversations_members = AsyncMock(
        side_effect=[
            {"members": ["U1"], "response_metadata": {"next_cursor": "next"}},
            {"members": ["U2"], "response_metadata": {"next_cursor": ""}},
        ]
    )
    with patch.object(SlackBackend, "fetch_channel", AsyncMock(return_value=Channel(id="C1"))):
        assert [user.id for user in await backend.fetch_channel_members("C1")] == ["U1", "U2"]
        backend._async_client.conversations_members = AsyncMock(return_value={"members": ["U2"]})
        assert await backend.is_channel_member("C1", "U2")
        assert not await backend.is_channel_member("C1", "U3")


@pytest.mark.asyncio
async def test_zulip_checks_stream_subscribers_and_dm_recipients():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._client = MagicMock()
    backend._client.call_endpoint.return_value = {"result": "success", "subscribers": [7, 8]}
    assert await backend.is_channel_member("12", User(id="8"))
    assert not await backend.is_channel_member("12", "9")
    backend._client.call_endpoint.assert_called_with("streams/12/members", "GET")
    assert await backend.is_channel_member("dm:8,9", "9")
    assert not await backend.is_channel_member("dm:8,9", "7")


@pytest.mark.asyncio
async def test_zulip_lists_subscribers_and_dm_recipients():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._bot_user_id = "1"
    backend._client = MagicMock()
    backend._client.call_endpoint.return_value = {"result": "success", "subscribers": [7, 8]}
    backend._client.get_users.return_value = {
        "result": "success",
        "members": [{"user_id": user_id, "full_name": name} for user_id, name in [(1, "Bot"), (7, "Seven"), (8, "Eight"), (9, "Nine")]],
    }
    with patch.object(ZulipBackend, "fetch_channel", AsyncMock(return_value=Channel(id="12"))):
        assert [(user.id, user.name) for user in await backend.fetch_channel_members("12")] == [("7", "Seven"), ("8", "Eight")]
    assert [user.name for user in await backend.fetch_channel_members("dm:8,9")] == ["Eight", "Nine", "Bot"]
    # The first call loaded every user, so the DM needed no second one.
    assert backend._client.get_users.call_count == 1


@pytest.mark.asyncio
async def test_irc_lists_names_as_the_server_sent_them():
    import asyncio

    from chatom.tests.test_irc_backend import attached_backend

    backend, writer = attached_backend()
    listing = asyncio.create_task(backend.fetch_channel_members("#chatom"))
    await asyncio.sleep(0)
    assert writer.lines[-1] == "NAMES #chatom"
    await backend._handle_line(":srv 353 bot = #chatom :@Tim +alice bot")
    await backend._handle_line(":srv 366 bot #chatom :End of /NAMES list.")
    assert [user.id for user in await listing] == ["alice", "bot", "Tim"]
    assert [user.id for user in await backend.fetch_channel_members("Tim")] == ["bot", "Tim"]


@pytest.mark.asyncio
async def test_irc_asks_the_server_for_names():
    import asyncio

    from chatom.tests.test_irc_backend import attached_backend

    backend, writer = attached_backend()
    check = asyncio.create_task(backend.is_channel_member("#chatom", "Tim"))
    await asyncio.sleep(0)
    assert writer.lines[-1] == "NAMES #chatom"
    await backend._handle_line(":srv 353 bot = #chatom :@tim +alice bot")
    await backend._handle_line(":srv 366 bot #chatom :End of /NAMES list.")
    assert await check
    check = asyncio.create_task(backend.is_channel_member("#chatom", "eve"))
    await asyncio.sleep(0)
    await backend._handle_line(":srv 366 bot #chatom :End of /NAMES list.")
    assert not await check
    assert await backend.is_channel_member("tim", "Tim")
