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
async def test_matrix_checks_joined_members():
    pytest.importorskip("nio")
    from chatom.matrix import MatrixBackend, MatrixConfig

    backend = MatrixBackend(config=MatrixConfig(homeserver="https://matrix.example.com", user_id="@bot:example.com", access_token="x"))
    backend.connected = True
    backend._client = MagicMock()
    backend._client.joined_members = AsyncMock(return_value=SimpleNamespace(members=[SimpleNamespace(user_id="@tim:example.com")]))
    assert await backend.is_channel_member("!room:example.com", User(id="@tim:example.com"))
    assert not await backend.is_channel_member("!room:example.com", "@eve:example.com")
    backend._client.joined_members.assert_called_with("!room:example.com")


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
