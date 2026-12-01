"""Tests for Account and for building, serializing, and indexing LinkedIdentity."""

import pytest
from pydantic import ValidationError

from chatom import Account, IdentityMapper, LinkedIdentity, User


class TestAccount:
    @pytest.mark.parametrize("value", ["slack:U1", ("slack", "U1"), {"backend": "slack", "id": "U1"}])
    def test_validates_from_common_forms(self, value):
        assert Account.model_validate(value) == Account(backend="slack", id="U1")

    def test_user_id_may_contain_colons(self):
        assert Account.model_validate("matrix:@alice:example.org").id == "@alice:example.org"

    @pytest.mark.parametrize("value", ["slack", ":U1", "slack:"])
    def test_rejects_incomplete_strings(self, value):
        with pytest.raises(ValidationError):
            Account.model_validate(value)

    def test_serializes_as_a_string(self):
        assert Account(backend="slack", id="U1").model_dump() == "slack:U1"
        assert str(Account(backend="slack", id="U1")) == "slack:U1"

    def test_is_hashable(self):
        assert len({Account.model_validate("slack:U1"), Account(backend="slack", id="U1")}) == 1


class TestLinkedIdentitySerialization:
    def test_round_trips_without_cached_users(self):
        identity = LinkedIdentity.model_validate({"name": "alice", "email": "alice@co.com", "refs": ["slack:U1", "discord:123"]})
        identity.add("irc", "alice", User(id="alice"))
        dumped = identity.model_dump(mode="json")
        assert "users" not in dumped
        assert sorted(dumped["refs"]) == ["discord:123", "irc:alice", "slack:U1"]
        assert LinkedIdentity.model_validate(dumped).refs == identity.refs

    def test_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            LinkedIdentity.model_validate({"name": "alice", "accounts": ["slack:U1"]})


class TestMapperIndex:
    def test_add_identity_indexes_accounts_name_and_email(self):
        mapper = IdentityMapper()
        identity = LinkedIdentity.model_validate({"name": "alice", "email": "alice@co.com", "refs": ["slack:U1", "discord:123"]})
        mapper.add_identity(identity)
        assert mapper.identity_for("discord", "123") is identity
        assert mapper.identity_named("alice") is identity
        assert mapper.identity_for_email("alice@co.com") is identity
        assert mapper.identity_for("discord", "999") is None
        assert mapper.resolve_id("U1", source="slack", target="discord") == "123"

    def test_add_identity_is_idempotent(self):
        mapper = IdentityMapper()
        identity = LinkedIdentity.model_validate({"name": "alice", "refs": ["slack:U1"]})
        mapper.add_identity(identity)
        mapper.add_identity(identity)
        assert mapper.identities == [identity]

    @pytest.mark.parametrize("other", [LinkedIdentity(name="alice"), LinkedIdentity.model_validate({"name": "bob", "refs": ["slack:U1"]})])
    def test_add_identity_rejects_conflicts(self, other):
        mapper = IdentityMapper()
        mapper.add_identity(LinkedIdentity.model_validate({"name": "alice", "refs": ["slack:U1"]}))
        with pytest.raises(ValueError, match="already"):
            mapper.add_identity(other)

    def test_clear_forgets_names(self):
        mapper = IdentityMapper()
        mapper.add_identity(LinkedIdentity(name="alice"))
        mapper.clear()
        assert mapper.identity_named("alice") is None
