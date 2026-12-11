"""Tests that TelegramConfig's timeouts and API URL reach the Bot API client."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

telegram = pytest.importorskip("telegram")

from chatom.telegram import TelegramBackend, TelegramConfig


async def connect(**config):
    bot = MagicMock()
    bot.initialize = AsyncMock()
    bot.get_me = AsyncMock(return_value=MagicMock(id=1, username="bot"))
    with patch.object(telegram, "Bot", return_value=bot) as bot_class:
        await TelegramBackend(config=TelegramConfig(bot_token="123:abc", **config)).connect()
    return bot_class.call_args.kwargs


@pytest.mark.asyncio
async def test_timeouts_reach_the_request():
    kwargs = await connect(read_timeout=12, connect_timeout=3)
    request = kwargs["request"]
    assert request.read_timeout == 12
    assert request._client_kwargs["timeout"].connect == 3
    assert "base_url" not in kwargs


@pytest.mark.asyncio
async def test_api_url_points_at_a_local_bot_api_server():
    kwargs = await connect(api_url="http://localhost:8081/")
    assert (kwargs["base_url"], kwargs["base_file_url"]) == ("http://localhost:8081/bot", "http://localhost:8081/file/bot")


def test_backend_declares_editing_deleting_and_message_length():
    from chatom import Capability

    capabilities = TelegramBackend(config=TelegramConfig(bot_token="123:abc")).capabilities
    assert capabilities.supports(Capability.EDITING) and capabilities.supports(Capability.DELETING)
    assert capabilities.max_message_length == 4096
