"""Tests for Symphony channel lookups."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from symphony.bdk.gen.pod_model.v2_room_specific_stream_attributes import V2RoomSpecificStreamAttributes
from symphony.bdk.gen.pod_model.v2_stream_attributes import V2StreamAttributes

from chatom.symphony.backend import SymphonyBackend


def _backend(stream: V2StreamAttributes) -> SymphonyBackend:
    backend = SymphonyBackend()
    streams = MagicMock()
    streams.get_stream = AsyncMock(return_value=stream)
    backend._bdk = MagicMock()
    backend._bdk.streams.return_value = streams
    return backend


def test_fetch_channel_by_id_uses_the_room_name():
    stream = V2StreamAttributes(id="S1", room_attributes=V2RoomSpecificStreamAttributes(name="Deploys"))
    channel = asyncio.run(_backend(stream).fetch_channel(id="S1"))
    assert (channel.id, channel.name) == ("S1", "Deploys")


def test_fetch_channel_by_id_names_an_im_by_its_stream_id():
    channel = asyncio.run(_backend(V2StreamAttributes(id="IM1")).fetch_channel(id="IM1"))
    assert (channel.id, channel.name) == ("IM1", "IM1")
