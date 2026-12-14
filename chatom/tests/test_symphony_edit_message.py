"""Tests for how Symphony message edits report failures."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from symphony.bdk.gen.exceptions import ApiException

from chatom.symphony import SymphonyBackend


def _api_error(status: int, body: str) -> ApiException:
    error = ApiException(status=status)
    error.body = body
    return error


def _backend(outcome) -> SymphonyBackend:
    backend = SymphonyBackend()
    backend._bdk = MagicMock()
    backend._bdk.messages.return_value.update_message = AsyncMock(side_effect=[outcome])
    return backend


# What Symphony returned on dev for an edit to the text `<removed>`
UNCLOSED = _api_error(
    400,
    '{"code":400,"message":"Failed to parse MessageML: Invalid messageML: The element type \\"removed\\" '
    'must be terminated by the matching end-tag \\"</removed>\\"."}',
)


@pytest.mark.asyncio
async def test_edit_returns_the_new_message():
    backend = _backend(SimpleNamespace(message_id="m2"))

    edited = await backend.edit_message("m1", "<b>hi</b>", channel="s1")

    assert edited.id == "m2"
    backend._bdk.messages.return_value.update_message.assert_awaited_once_with(
        stream_id="s1", message_id="m1", message="<messageML><b>hi</b></messageML>", data=None
    )


@pytest.mark.asyncio
async def test_rejected_messageml_raises_value_error_with_symphonys_reason():
    backend = _backend(UNCLOSED)

    with pytest.raises(ValueError, match="Symphony rejected the message") as raised:
        await backend.edit_message("m1", "<removed>", channel="s1")

    assert str(raised.value) == (
        'Symphony rejected the message: Failed to parse MessageML: Invalid messageML: The element type "removed" '
        'must be terminated by the matching end-tag "</removed>".'
    )
    assert raised.value.__cause__ is UNCLOSED


@pytest.mark.asyncio
async def test_rejection_without_a_json_body_uses_the_body():
    backend = _backend(_api_error(400, "Bad MessageML"))

    with pytest.raises(ValueError, match="Symphony rejected the message: Bad MessageML"):
        await backend.edit_message("m1", "<x>", channel="s1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        _api_error(400, '{"code":400,"message":"Failed to parse MessageML: Failed to lookup user \\"75179107553587\\""}'),
        _api_error(401, '{"code":401,"message":"Invalid session"}'),
        _api_error(500, '{"code":500,"message":"Internal error"}'),
        TimeoutError("timed out"),
    ],
    ids=["session-400", "401", "500", "timeout"],
)
async def test_other_failures_stay_runtime_errors(error):
    backend = _backend(error)

    with pytest.raises(RuntimeError, match="Failed to edit message"):
        await backend.edit_message("m1", "hi", channel="s1")
