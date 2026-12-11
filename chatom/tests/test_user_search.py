"""Finding a user by name or handle on backends whose APIs have no general user search."""

from types import SimpleNamespace

import pytest

from chatom.discord import DiscordBackend
from chatom.matrix import MatrixBackend, MatrixConfig


def _matrix() -> MatrixBackend:
    backend = MatrixBackend(config=MatrixConfig(homeserver="https://matrix.example.org", user_id="@bot:example.org", access_token="token"))
    profiles = {"@alice:example.org": SimpleNamespace(display_name="Alice", avatar_url=None)}

    async def get_profile(user_id):
        if user_id not in profiles:
            raise ValueError(f"no profile for {user_id}")
        return profiles[user_id]

    backend.connected = True
    backend._bot_user_id = "@bot:example.org"
    backend._client = SimpleNamespace(get_profile=get_profile)
    return backend


@pytest.mark.asyncio
async def test_matrix_handle_without_a_server_uses_the_bots_homeserver():
    backend = _matrix()
    assert (await backend.fetch_user(handle="alice")).id == "@alice:example.org"
    assert (await backend.fetch_user(handle="@alice")).id == "@alice:example.org"
    assert await backend.fetch_user(handle="nobody") is None
    assert await backend.fetch_user(handle="Alice Smith") is None


def _member(id: int, name: str, display_name: str, global_name: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=id, name=name, display_name=display_name, global_name=global_name, display_avatar=None, discriminator="0", bot=False, system=False
    )


class FakeGuild:
    """Searches members the way Discord does: by username or nickname prefix."""

    def __init__(self, *members: SimpleNamespace):
        self.members = members

    async def query_members(self, query=None, *, limit=5, **kwargs):
        return [m for m in self.members if m.name.lower().startswith(query.lower()) or m.display_name.lower().startswith(query.lower())][:limit]


@pytest.mark.asyncio
async def test_discord_searches_guild_members_by_exact_name_or_handle():
    backend = DiscordBackend()
    backend._client = SimpleNamespace(guilds=[FakeGuild(_member(1, "timkpaine", "Tim P", "Tim Paine"), _member(2, "timothy", "Timothy"))])
    assert (await backend.fetch_user(handle="TimKPaine")).id == "1"
    assert (await backend.fetch_user(name="Tim P")).id == "1"
    # A prefix of someone's name is not a match
    assert await backend.fetch_user(handle="tim") is None


class SlowGuild:
    async def query_members(self, query=None, *, limit=5, **kwargs):
        raise TimeoutError


@pytest.mark.asyncio
async def test_discord_member_search_skips_a_guild_that_times_out():
    backend = DiscordBackend()
    backend._client = SimpleNamespace(guilds=[SlowGuild(), FakeGuild(_member(1, "timkpaine", "Tim P"))])
    assert (await backend.fetch_user(handle="timkpaine")).id == "1"
