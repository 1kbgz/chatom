"""Tests for recovering a Symphony session that stopped working, as seen in prod on 2026-12-10."""

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from symphony.bdk.gen.exceptions import ApiException

from chatom import BackendSessionError
from chatom.symphony import SymphonyBackend


def _api_error(status: int, body: str) -> ApiException:
    error = ApiException(status=status)
    error.body = body
    return error


LOOKUP_FAILED = _api_error(400, '{"code":400,"message":"Failed to parse MessageML: Failed to lookup user \\"75179107553587\\""}')
SENT = SimpleNamespace(message_id="m1", timestamp=1_765_000_000_000)


def _backend(*outcomes, refresh=None, active_users=("75179107553587",)) -> SymphonyBackend:
    backend = SymphonyBackend()
    backend._bdk = MagicMock()
    backend._bdk.messages.return_value.send_message = AsyncMock(side_effect=list(outcomes))
    backend._bdk.bot_session.return_value.refresh = refresh or AsyncMock()
    backend._bdk.users.return_value.list_users_by_ids = AsyncMock(return_value={"users": [SimpleNamespace(id=int(uid)) for uid in active_users]})
    return backend


def _sends(backend: SymphonyBackend) -> int:
    return backend._bdk.messages.return_value.send_message.await_count


def _refreshes(backend: SymphonyBackend) -> int:
    return backend._bdk.bot_session.return_value.refresh.await_count


@pytest.mark.asyncio
async def test_a_user_lookup_failure_signs_in_again_and_retries():
    backend = _backend(LOOKUP_FAILED, SENT)

    assert await backend._send_bdk_message(stream_id="s1", message="<messageML>hi</messageML>") is SENT
    assert (_refreshes(backend), _sends(backend)) == (1, 2)


@pytest.mark.asyncio
async def test_a_401_that_outlasts_the_bdk_retry_is_retried_once_more():
    backend = _backend(_api_error(401, '{"code":401,"message":"Failed to encrypt message in stream s1"}'), SENT)

    assert await backend._send_bdk_message(stream_id="s1", message="hi") is SENT
    assert _refreshes(backend) == 1


@pytest.mark.asyncio
async def test_other_errors_are_not_retried():
    invalid = _api_error(400, '{"code":400,"message":"Failed to parse MessageML: Element \\"foo\\" is not allowed"}')
    backend = _backend(invalid)

    with pytest.raises(ApiException):
        await backend._send_bdk_message(stream_id="s1", message="<foo/>")
    assert (_refreshes(backend), _sends(backend)) == (0, 1)


@pytest.mark.asyncio
async def test_a_session_that_still_fails_after_signing_in_is_lost():
    backend = _backend(LOOKUP_FAILED, LOOKUP_FAILED)

    with pytest.raises(BackendSessionError, match="still failing"):
        await backend._send_bdk_message(stream_id="s1", message="hi")
    assert (_refreshes(backend), _sends(backend)) == (1, 2)


@pytest.mark.asyncio
async def test_a_mention_of_a_missing_or_deactivated_user_is_an_ordinary_failure():
    backend = _backend(LOOKUP_FAILED, LOOKUP_FAILED, active_users=())

    with pytest.raises(ApiException) as raised:
        await backend._send_bdk_message(stream_id="s1", message="hi")

    assert raised.value is LOOKUP_FAILED
    backend._bdk.users.return_value.list_users_by_ids.assert_awaited_once_with([75179107553587], active=True)


@pytest.mark.asyncio
async def test_a_session_whose_user_lookup_also_fails_is_lost():
    backend = _backend(LOOKUP_FAILED, LOOKUP_FAILED)
    backend._bdk.users.return_value.list_users_by_ids = AsyncMock(side_effect=_api_error(401, "{}"))

    with pytest.raises(BackendSessionError):
        await backend._send_bdk_message(stream_id="s1", message="hi")


@pytest.mark.asyncio
async def test_a_failed_sign_in_is_lost():
    backend = _backend(LOOKUP_FAILED, refresh=AsyncMock(side_effect=OSError("auth host unreachable")))

    with pytest.raises(BackendSessionError, match="sign-in failed"):
        await backend._send_bdk_message(stream_id="s1", message="hi")
    assert _sends(backend) == 1


@pytest.mark.asyncio
async def test_a_non_session_error_after_signing_in_is_raised_as_is():
    invalid = _api_error(400, '{"code":400,"message":"Failed to parse MessageML"}')
    backend = _backend(LOOKUP_FAILED, invalid)

    with pytest.raises(ApiException) as raised:
        await backend._send_bdk_message(stream_id="s1", message="hi")
    assert raised.value is invalid


@pytest.mark.asyncio
async def test_the_retry_rewinds_attachments():
    attachment = io.BytesIO(b"GIF89a")
    seen = []

    async def send_message(**kwargs):
        seen.append(kwargs["attachment"][0].read())
        if len(seen) == 1:
            raise LOOKUP_FAILED
        return SENT

    backend = _backend()
    backend._bdk.messages.return_value.send_message = send_message

    await backend._send_bdk_message(stream_id="s1", message="hi", attachment=[attachment])

    assert seen == [b"GIF89a", b"GIF89a"]


@pytest.mark.asyncio
async def test_send_message_raises_a_lost_session_unwrapped(monkeypatch):
    backend = _backend(LOOKUP_FAILED, LOOKUP_FAILED)
    monkeypatch.setattr(SymphonyBackend, "_resolve_channel_id", AsyncMock(return_value="s1"))

    with pytest.raises(BackendSessionError):
        await backend._send_message("s1", "hi")
