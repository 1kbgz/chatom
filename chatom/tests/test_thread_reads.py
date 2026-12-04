"""Tests for reading a thread on Slack and Zulip."""

from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
async def test_slack_reads_every_page_of_replies():
    pytest.importorskip("slack_sdk")
    from chatom.slack import SlackBackend, SlackConfig

    backend = SlackBackend(config=SlackConfig(bot_token="xoxb-x"))
    backend.connected = True
    backend._async_client = MagicMock()
    backend._async_client.conversations_replies = AsyncMock(
        side_effect=[
            {
                "ok": True,
                "messages": [{"ts": "1.0", "text": "root"}, {"ts": "1.1", "text": "one"}],
                "has_more": True,
                "response_metadata": {"next_cursor": "c"},
            },
            {"ok": True, "messages": [{"ts": "1.2", "text": "two"}], "has_more": False},
        ]
    )
    thread = [message async for message in backend.read_thread("C1", "1.0")]
    assert [message.content for message in thread] == ["root", "one", "two"]
    assert backend._async_client.conversations_replies.call_args_list[1].kwargs == {"channel": "C1", "ts": "1.0", "limit": 98, "cursor": "c"}


@pytest.mark.asyncio
async def test_zulip_reads_a_topic_oldest_first():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._client = MagicMock()

    def message(message_id, content):
        return {
            "id": message_id,
            "content": content,
            "sender_id": 7,
            "sender_full_name": "Seven",
            "stream_id": 12,
            "subject": "deploys",
            "type": "stream",
            "timestamp": 1,
        }

    backend._client.get_messages.side_effect = [
        {"result": "success", "messages": [message(1, "first"), message(2, "second")], "found_newest": False},
        {"result": "success", "messages": [message(3, "third")], "found_newest": True},
    ]
    # The thread ID on Zulip messages is channel_id:topic.
    thread = [message async for message in backend.read_thread("12", "12:deploys")]
    assert [message.content for message in thread] == ["first", "second", "third"]
    first, second = (call.args[0] for call in backend._client.get_messages.call_args_list)
    assert first["narrow"] == [{"operator": "channel", "operand": 12}, {"operator": "topic", "operand": "deploys"}]
    assert (first["anchor"], first["include_anchor"], second["anchor"], second["include_anchor"]) == ("oldest", True, 2, False)
