"""Tests for mapping Telegram chat types to chatom channel types."""

from types import SimpleNamespace

import pytest

from chatom.base import ChannelType
from chatom.telegram.channel import TelegramChannel
from chatom.telegram.message import TelegramMessage


@pytest.mark.parametrize(
    "chat_type,channel_type,is_dm",
    [
        ("private", ChannelType.DIRECT, True),
        ("group", ChannelType.PRIVATE, False),
        ("supergroup", ChannelType.PUBLIC, False),
        ("channel", ChannelType.ANNOUNCEMENT, False),
    ],
)
def test_chat_types(chat_type, channel_type, is_dm):
    channel = TelegramChannel.from_telegram_chat(SimpleNamespace(id=-1, type=chat_type, title="room"))
    assert channel.channel_type == channel_type
    assert channel.is_dm is is_dm
    message = TelegramMessage.from_api_response({"message_id": 1, "chat": {"id": -1, "type": chat_type, "title": "room"}, "text": "hi"})
    assert message.channel is not None and message.channel.channel_type == channel_type


def test_a_basic_group_is_still_a_group_chat():
    assert TelegramChannel.from_telegram_chat(SimpleNamespace(id=-1, type="group", title="room")).is_group_chat
