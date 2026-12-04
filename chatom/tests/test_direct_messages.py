"""Tests for creating direct messages on backends where a DM is an address rather than a created room."""

from unittest.mock import MagicMock

import pytest

from chatom.base import User


@pytest.mark.asyncio
async def test_zulip_dm_id_lists_the_other_users_in_order():
    pytest.importorskip("zulip")
    from chatom.zulip import ZulipBackend, ZulipConfig

    backend = ZulipBackend(config=ZulipConfig(site="https://chat.example.com", email="bot@example.com", api_key="x"))
    backend.connected = True
    backend._client = MagicMock()
    backend._bot_user_id = "1"
    assert await backend.create_dm(["9", User(id="12"), "1"]) == "dm:12,9"


@pytest.mark.asyncio
async def test_irc_dm_is_the_nick():
    from chatom.tests.test_irc_backend import attached_backend

    backend, _ = attached_backend()
    assert await backend.create_dm([User(id="Tim")]) == "Tim"
    with pytest.raises(ValueError, match="exactly one"):
        await backend.create_dm(["tim", "alice"])
