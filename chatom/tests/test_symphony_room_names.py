"""Tests that Symphony rooms are found by exact name only."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from chatom.symphony import SymphonyBackend, SymphonyChannel
from chatom.symphony.config import SymphonyRoomMapper, find_room_id


def _room(name: str, stream_id: str) -> SimpleNamespace:
    return SimpleNamespace(room_attributes=SimpleNamespace(name=name), room_system_info=SimpleNamespace(id=stream_id))


class FakeStreams:
    """Serves search results the way Symphony does: every room whose name contains the query."""

    def __init__(self, *rooms: SimpleNamespace):
        self.rooms = rooms
        self.queries: list[str] = []

    async def search_all_rooms(self, query, chunk_size=50, max_number=None, include_non_discoverable=False):
        # The BDK's search_all_rooms is a coroutine that returns the async generator
        self.queries.append(query.query)

        async def rooms():
            for room in self.rooms:
                if query.query.lower() in room.room_attributes.name.lower():
                    yield room

        return rooms()


@pytest.mark.asyncio
async def test_a_partial_match_is_not_used_when_the_named_room_is_missing():
    # The bot is not in the room called "CCRT", so search only finds others containing it.
    streams = FakeStreams(_room("CCRT Dev", "dev"), _room("CCRT Ops", "ops"))

    assert await find_room_id(streams, "CCRT") is None


@pytest.mark.asyncio
async def test_only_the_exact_name_matches_even_past_the_first_page():
    rooms = [_room(f"CCRT {n}", f"s{n}") for n in range(150)] + [_room("CCRT", "ccrt")]

    assert await find_room_id(FakeStreams(*rooms), "CCRT") == "ccrt"


@pytest.mark.asyncio
async def test_case_must_match():
    assert await find_room_id(FakeStreams(_room("Tim X Bot", "tim")), "Tim x Bot") is None
    assert await find_room_id(FakeStreams(_room("Tim X Bot", "tim")), "Tim X Bot") == "tim"


@pytest.mark.asyncio
async def test_two_rooms_with_the_same_name_match_neither():
    assert await find_room_id(FakeStreams(_room("CCRT", "a"), _room("CCRT", "b")), "CCRT") is None


@pytest.mark.asyncio
async def test_backend_fetch_channel_by_name_uses_the_exact_room(monkeypatch):
    backend = SymphonyBackend()
    backend._bdk = MagicMock()
    backend._bdk.streams.return_value = FakeStreams(_room("CCRT Dev", "dev"), _room("CCRT", "ccrt"))
    monkeypatch.setattr(SymphonyBackend, "_fetch_channel_by_id", AsyncMock(side_effect=lambda stream_id: SymphonyChannel(id=stream_id)))

    assert (await backend.fetch_channel(name="CCRT")).id == "ccrt"
    assert await backend.fetch_channel(name="CCR") is None


@pytest.mark.asyncio
async def test_room_mapper_uses_the_exact_room():
    mapper = SymphonyRoomMapper()
    mapper._stream_service = FakeStreams(_room("CCRT Dev", "dev"))

    assert await mapper.get_room_id_async("CCRT") is None
    mapper._stream_service = FakeStreams(_room("CCRT Dev", "dev"), _room("CCRT", "ccrt"))
    assert await mapper.get_room_id_async("CCRT") == "ccrt"
