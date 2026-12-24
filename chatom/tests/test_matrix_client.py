"""Tests for the Matrix backend, with matrix-sdk-python's client replaced by fakes."""

import asyncio
import inspect
import json
import time

import pytest

sdk = pytest.importorskip("matrix_sdk_python")

from chatom.base import MessageReference, ReactionEventType
from chatom.matrix import MatrixBackend, MatrixChannel, MatrixConfig, MatrixMessage
from chatom.matrix.backend import _apply_diff

BOT = "@bot:example.org"
ROOM = "!room:example.org"


class FakeHandle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeContent:
    """A MSG_LIKE timeline item content carrying only its reactions."""

    def __init__(self, reactions):
        self.content = type("MsgLike", (), {"reactions": reactions})()

    def is_MSG_LIKE(self):
        return True


# matrix-sdk-python 0.21 added the send state of a reaction, which a reaction from the server has none of.
_SEND_STATE = {"send_state": None} if "send_state" in inspect.signature(sdk.ReactionSenderData).parameters else {}


def reaction(key, *senders):
    return sdk.Reaction(key=key, senders=[sdk.ReactionSenderData(sender_id=sender, timestamp=ts, **_SEND_STATE) for sender, ts in senders])


class FakeEvent:
    def __init__(self, event_id, sender, body, timestamp=None, raw=None, edit=None, reactions=()):
        self.is_remote = True
        self.content = FakeContent(list(reactions))
        self.event_or_transaction_id = sdk.EventOrTransactionId.EVENT_ID(event_id=event_id)
        self.timestamp = timestamp if timestamp is not None else int(time.time() * 1000) + 1000
        raw = raw or {
            "type": "m.room.message",
            "event_id": event_id,
            "sender": sender,
            "origin_server_ts": self.timestamp,
            "content": {"msgtype": "m.text", "body": body, "m.mentions": {"user_ids": [BOT]} if "bot" in body else {}},
        }
        info = type("Info", (), {"original_json": json.dumps(raw), "latest_edit_json": json.dumps(edit) if edit else None})()
        self.lazy_provider = type("Lazy", (), {"debug_info": lambda self: info})()


class FakeItem:
    def __init__(self, event):
        self.event = event

    def as_event(self):
        return self.event


def item(event_id, sender="@alice:example.org", body="hi bot", **kwargs):
    return FakeItem(FakeEvent(event_id, sender, body, **kwargs))


class FakeTimeline:
    def __init__(self, room):
        self.room = room
        self.listener = None
        self.sent = []
        self.history = []

    async def add_listener(self, listener):
        self.listener = listener
        return FakeHandle()

    async def send(self, message):
        self.sent.append(("send", message, None))
        self.room.queue_send()

    async def send_reply(self, message, event_id):
        self.sent.append(("reply", message, event_id))
        self.room.queue_send()

    async def paginate_backwards(self, count):
        if self.history:
            self.listener.on_update([sdk.TimelineDiff.PUSH_FRONT(value=self.history.pop())])
        return not self.history


class FakeMembers:
    def __init__(self, members):
        self.chunks = [members]

    def next_chunk(self, size):
        return self.chunks.pop() if self.chunks else None


class FakeRoom:
    def __init__(self, room_id=ROOM, encrypted=True, direct=False):
        self.room_id = room_id
        self.encrypted = encrypted
        self.direct = direct
        self.timeline_obj = FakeTimeline(self)
        self.thread_timelines = []
        self.send_queue = None
        self.count = 0
        self.edits = []
        self.redactions = []
        self.memberships = {BOT: sdk.MembershipState.JOIN(), "@left:example.org": sdk.MembershipState.LEAVE()}

    def id(self):
        return self.room_id

    def display_name(self):
        return "general"

    def topic(self):
        return None

    def canonical_alias(self):
        return None

    async def is_direct(self):
        return self.direct

    async def members_no_sync(self):
        return FakeMembers([type("Member", (), {"membership": state})() for state in self.memberships.values()])

    async def members(self):
        return FakeMembers(
            [
                type("Member", (), {"user_id": user_id, "display_name": user_id[1:].split(":")[0].title(), "avatar_url": None, "membership": state})()
                for user_id, state in self.memberships.items()
            ]
        )

    async def is_encrypted(self):
        return self.encrypted

    async def timeline(self):
        return self.timeline_obj

    async def timeline_with_configuration(self, configuration):
        thread = FakeTimeline(self)
        thread.root = configuration.focus.root_event_id
        self.thread_timelines.append(thread)
        return thread

    async def subscribe_to_send_queue_updates(self, listener):
        self.send_queue = listener
        return FakeHandle()

    def queue_send(self):
        self.count += 1
        txn = f"txn{self.count}"
        self.send_queue.on_update(sdk.RoomSendQueueUpdate.NEW_LOCAL_EVENT(transaction_id=txn))
        self.send_queue.on_update(sdk.RoomSendQueueUpdate.SENT_EVENT(transaction_id=txn, event_id=f"$sent{self.count}"))

    async def edit(self, event_id, content):
        self.edits.append(event_id)
        self.queue_send()

    async def redact(self, event_id, reason):
        self.redactions.append(event_id)

    async def member(self, user_id):
        if user_id not in self.memberships:
            raise RuntimeError("unknown member")
        return type("Member", (), {"membership": self.memberships[user_id]})()


class FakeEncryption:
    def __init__(self, verified):
        self.verified = verified
        self.recovered_with = None

    async def wait_for_e2ee_initialization_tasks(self):
        pass

    def verification_state(self):
        return sdk.VerificationState.VERIFIED if self.verified else sdk.VerificationState.UNVERIFIED

    async def recover(self, key):
        self.recovered_with = key
        self.verified = True


class FakeClient:
    def __init__(self, rooms, verified=True):
        self._rooms = {room.id(): room for room in rooms}
        self.encryption_obj = FakeEncryption(verified)
        self.dm_rooms = {}
        self.created = []
        self.logins = []
        self.restored = None
        self.sync_handle = FakeHandle()
        self.sync_listener = None

    async def login(self, user, password, device_name, device_id):
        self.logins.append((user, device_id))

    async def restore_session(self, session):
        self.restored = session

    def session(self):
        return sdk.Session(
            access_token="token",
            refresh_token=None,
            user_id=BOT,
            device_id="DEV",
            homeserver_url="https://example.org",
            oauth_data=None,
            sliding_sync_version=sdk.SlidingSyncVersion.NONE,
        )

    async def sync_once_v2(self, settings):
        pass

    def sync_v2(self, settings, listener):
        self.sync_listener = listener
        return self.sync_handle

    def encryption(self):
        return self.encryption_obj

    def user_id(self):
        return BOT

    def device_id(self):
        return "DEV"

    def rooms(self):
        return list(self._rooms.values())

    def get_room(self, room_id):
        return self._rooms.get(room_id)

    async def get_profile(self, user_id):
        return type("Profile", (), {"display_name": "Alice", "avatar_url": None})()

    def get_dm_room(self, user_id):
        return self.dm_rooms.get(user_id)

    async def create_room(self, request):
        self.created.append(request)
        room = FakeRoom(f"!dm{len(self.created)}:example.org", direct=True)
        self._rooms[room.id()] = room
        return room.id()

    async def resolve_room_alias(self, alias):
        return type("Resolved", (), {"room_id": ROOM})() if alias == "#general:example.org" else None


class FakeBuilder:
    client = None

    def __getattr__(self, name):
        return lambda *args: self

    async def build(self):
        return FakeBuilder.client


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient([FakeRoom()])
    FakeBuilder.client = fake
    monkeypatch.setattr(sdk, "ClientBuilder", FakeBuilder)
    return fake


def backend_for(tmp_path, **config):
    return MatrixBackend(
        config=MatrixConfig(homeserver="https://example.org", user_id=BOT, store_path=str(tmp_path / "store"), **config),
    )


async def settle():
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_password_login_saves_session_and_restart_restores_it(client, tmp_path):
    backend = backend_for(tmp_path, password="pw", device_id="DEV")
    await backend.connect()
    assert client.logins == [(BOT, "DEV")]
    session_file = tmp_path / "store" / "session.json"
    assert session_file.stat().st_mode & 0o777 == 0o600
    assert json.loads(session_file.read_text())["sliding_sync_version"] == "NONE"
    await backend.disconnect()
    assert client.sync_handle.cancelled

    restarted = backend_for(tmp_path, password="pw", device_id="DEV")
    await restarted.connect()
    assert client.logins == [(BOT, "DEV")]
    assert client.restored.access_token == "token"
    await restarted.disconnect()


@pytest.mark.asyncio
async def test_connect_requires_store_path(client):
    backend = MatrixBackend(config=MatrixConfig(homeserver="https://example.org", user_id=BOT, password="pw"))
    with pytest.raises(ValueError, match="store_path"):
        await backend.connect()


@pytest.mark.asyncio
async def test_unverified_device_recovers_with_key(client, tmp_path):
    client.encryption_obj.verified = False
    backend = backend_for(tmp_path, password="pw", recovery_key="key words")
    await backend.connect()
    assert client.encryption_obj.recovered_with == "key words"
    await backend.disconnect()


@pytest.mark.asyncio
async def test_stream_yields_decrypted_messages(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    received = []

    async def consume():
        async for message in backend.stream_messages():
            received.append(message)

    task = asyncio.ensure_future(consume())
    await settle()
    undecrypted = item("$late", raw={"type": "m.room.encrypted", "event_id": "$late", "sender": "@alice:example.org", "content": {}})
    timeline.listener.on_update(
        [
            sdk.TimelineDiff.RESET(values=[item("$old", timestamp=0)]),
            sdk.TimelineDiff.PUSH_BACK(value=item("$own", sender=BOT)),
            sdk.TimelineDiff.PUSH_BACK(value=undecrypted),
            sdk.TimelineDiff.PUSH_BACK(value=item("$new", body="hello bot")),
            sdk.TimelineDiff.SET(index=3, value=item("$new", body="hello bot")),
        ]
    )
    await settle()
    timeline.listener.on_update([sdk.TimelineDiff.SET(index=2, value=item("$late", body="decrypted later"))])
    await settle()
    task.cancel()
    await settle()

    assert [message.id for message in received] == ["$new", "$late"]
    assert received[0].content == "hello bot"
    assert [user.id for user in received[0].mentions] == [BOT]
    assert received[0].channel_id == ROOM
    await backend.disconnect()


@pytest.mark.asyncio
async def test_stream_events_reports_reaction_changes(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    received = []

    async def consume():
        async for event in backend.stream_events():
            received.append(event)

    task = asyncio.ensure_future(consume())
    await settle()
    later = int(time.time() * 1000) + 1000
    before = reaction("👍", ("@alice:example.org", 0))
    timeline.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$old", sender=BOT, timestamp=0, reactions=[before])])])
    await settle()
    both = [reaction("👍", ("@alice:example.org", 0), ("@carol:example.org", later), (BOT, later))]
    timeline.listener.on_update([sdk.TimelineDiff.SET(index=0, value=item("$old", sender=BOT, timestamp=0, reactions=both))])
    await settle()
    after = [reaction("👍", ("@carol:example.org", later), (BOT, later))]
    timeline.listener.on_update([sdk.TimelineDiff.SET(index=0, value=item("$old", sender=BOT, timestamp=0, reactions=after))])
    await settle()
    task.cancel()
    await settle()

    added, removed = received
    assert (added.event_type, added.user_id, added.emoji.unicode, added.message_id, added.channel_id) == (
        ReactionEventType.ADDED,
        "@carol:example.org",
        "👍",
        "$old",
        ROOM,
    )
    assert added.message.author_id == BOT
    assert (removed.event_type, removed.user_id) == (ReactionEventType.REMOVED, "@alice:example.org")
    await backend.disconnect()


@pytest.mark.asyncio
async def test_stream_messages_ignores_reactions(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    received = []

    async def consume():
        async for message in backend.stream_messages():
            received.append(message)

    task = asyncio.ensure_future(consume())
    await settle()
    later = int(time.time() * 1000) + 1000
    timeline.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$old", timestamp=0)])])
    timeline.listener.on_update(
        [sdk.TimelineDiff.SET(index=0, value=item("$old", timestamp=0, reactions=[reaction("👍", ("@carol:example.org", later))]))]
    )
    timeline.listener.on_update([sdk.TimelineDiff.PUSH_BACK(value=item("$new", body="hello bot"))])
    await settle()
    task.cancel()
    await settle()

    assert [message.id for message in received] == ["$new"]
    await backend.disconnect()


@pytest.mark.asyncio
async def test_replied_message_without_fallback_comes_from_the_timeline(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    timeline.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$parent", body="original", timestamp=0)])])
    await settle()
    reply = MatrixMessage(id="$reply", reference=MessageReference(message_id="$parent", channel_id=ROOM), channel=MatrixChannel(id=ROOM))
    missing = MatrixMessage(id="$other", reference=MessageReference(message_id="$gone", channel_id=ROOM), channel=MatrixChannel(id=ROOM))

    replied = await backend.fetch_replied_message(reply)

    assert (replied.id, replied.content, replied.author_id) == ("$parent", "original", "@alice:example.org")
    assert await backend.fetch_replied_message(missing) is None
    await backend.disconnect()


@pytest.mark.asyncio
async def test_send_reply_edit_and_delete_use_event_ids(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    room = client.get_room(ROOM)

    sent = await backend.send_message(ROOM, 'hi <span class="mention" data-user-id="@alice:example.org">Alice</span>')
    assert sent.id == "$sent1"
    assert sent.content == "hi Alice"
    assert "matrix.to/#/@alice:example.org" in sent.formatted_content

    reply = await backend.send_message(ROOM, "plain", reply_to="$question", formatted=False)
    assert reply.id == "$sent2"
    assert reply.reference.message_id == "$question"
    assert room.timeline_obj.sent[1][0] == "reply"
    assert room.timeline_obj.sent[1][2] == "$question"

    edited = await backend.edit_message(sent, "changed")
    assert edited.id == "$sent1"
    assert edited.replacement_event_id == "$sent3"
    assert room.edits == ["$sent1"]

    await backend.delete_message(sent)
    assert room.redactions == ["$sent1"]
    await backend.disconnect()


@pytest.mark.asyncio
async def test_fetch_messages_paginates_back(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    timeline.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$3", body="three", timestamp=3)])])
    timeline.history = [item("$1", body="one", timestamp=1), item("$2", body="two", timestamp=2)]
    await settle()

    messages = await backend.fetch_messages(ROOM, limit=3)
    assert [message.content for message in messages] == ["three", "two", "one"]
    channel = await backend.fetch_channel(ROOM)
    assert channel.encrypted
    user = await backend.fetch_user("@alice:example.org")
    assert user.display_name == "Alice"
    await backend.disconnect()


@pytest.mark.asyncio
async def test_rooms_joined_later_are_attached(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    client._rooms["!new:example.org"] = FakeRoom("!new:example.org", encrypted=False)
    rooms = sdk.SyncResponseRoomsV2(invited=[], joined=["!new:example.org"], left=[], knocked=[])
    client.sync_listener.on_update(sdk.SyncResponseV2(next_batch="b", rooms=rooms))
    await settle()
    channel = await backend.fetch_channel("!new:example.org")
    assert channel is not None and not channel.encrypted
    await backend.disconnect()


def test_apply_diff_tracks_timeline():
    items = []
    for diff in [
        sdk.TimelineDiff.RESET(values=["b"]),
        sdk.TimelineDiff.APPEND(values=["c", "d"]),
        sdk.TimelineDiff.PUSH_FRONT(value="a"),
        sdk.TimelineDiff.PUSH_BACK(value="e"),
        sdk.TimelineDiff.INSERT(index=1, value="x"),
        sdk.TimelineDiff.SET(index=1, value="y"),
        sdk.TimelineDiff.REMOVE(index=1),
        sdk.TimelineDiff.POP_FRONT(),
        sdk.TimelineDiff.POP_BACK(),
    ]:
        _apply_diff(items, diff)
    assert items == ["b", "c", "d"]
    _apply_diff(items, sdk.TimelineDiff.TRUNCATE(length=1))
    assert items == ["b"]
    _apply_diff(items, sdk.TimelineDiff.CLEAR())
    assert items == []


@pytest.mark.asyncio
async def test_access_token_login_restores_the_given_device(client, tmp_path):
    await backend_for(tmp_path, access_token="tok", device_id="DEV").connect()
    assert client.logins == []
    assert (client.restored.access_token, client.restored.device_id) == ("tok", "DEV")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"homeserver": ""}, "homeserver"),
        ({"user_id": ""}, "user_id"),
        ({"store_path": ""}, "store_path"),
        ({"access_token": "tok"}, "device_id"),
        ({}, "access_token or password"),
    ],
)
async def test_connect_validates_config(client, tmp_path, overrides, message):
    fields = {"homeserver": "https://example.org", "user_id": BOT, "store_path": str(tmp_path / "store"), **overrides}
    with pytest.raises(ValueError, match=message):
        await MatrixBackend(config=MatrixConfig(**fields)).connect()


@pytest.mark.asyncio
async def test_operations_require_connection():
    with pytest.raises(ConnectionError):
        await MatrixBackend().send_message(ROOM, "hi")


@pytest.mark.asyncio
async def test_plain_text_is_sent_without_html(client, tmp_path):
    # As HTML, the newline would collapse into a space.
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    sent = await backend.send_message(ROOM, "line one\nline two")
    assert (sent.content, sent.formatted_content) == ("line one\nline two", "")


@pytest.mark.asyncio
async def test_thread_message_replies_to_the_thread(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    room = client.get_room(ROOM)
    sent = await backend.send_message(ROOM, "in thread", thread_id="$root")
    await backend.send_message(ROOM, "answer", thread_id="$root", reply_to="$question")
    # Both go on the thread's own timeline, created once, so they carry the m.thread relation.
    [thread] = room.thread_timelines
    assert (thread.root, [entry[0] for entry in thread.sent], thread.sent[1][2]) == ("$root", ["send", "reply"], "$question")
    assert room.timeline_obj.sent == []
    assert sent.thread.id == "$root"


@pytest.mark.asyncio
async def test_rooms_resolve_by_alias_and_name(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    assert (await backend.fetch_channel("#general:example.org")).id == ROOM
    assert (await backend.fetch_channel(name="general")).id == ROOM
    assert await backend.fetch_channel("#missing:example.org") is None


@pytest.mark.asyncio
async def test_membership_comes_from_the_room(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    assert await backend.is_channel_member(ROOM, BOT)
    assert not await backend.is_channel_member(ROOM, "@left:example.org")
    assert not await backend.is_channel_member(ROOM, "@stranger:example.org")


@pytest.mark.asyncio
async def test_bot_info_is_the_own_profile(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    assert (await backend.get_bot_info()).id == BOT


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.body).encode()


@pytest.mark.asyncio
async def test_presence_uses_the_rest_api_with_the_session_token(client, tmp_path, monkeypatch):
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        return FakeResponse({"presence": "unavailable", "status_msg": "lunch", "currently_active": False, "last_active_ago": 5})

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()

    presence = await backend.get_presence("@alice:example.org")
    assert requests[0].full_url == "https://example.org/_matrix/client/v3/presence/%40alice%3Aexample.org/status"
    assert requests[0].get_method() == "GET"
    assert requests[0].get_header("Authorization") == "Bearer token"
    assert (presence.status_text, presence.matrix_presence.value, presence.last_active_ago) == ("lunch", "unavailable", 5)

    await backend.set_presence("idle", "away for a bit")
    assert requests[1].get_method() == "PUT"
    assert json.loads(requests[1].data) == {"presence": "unavailable", "status_msg": "away for a bit"}
    with pytest.raises(ValueError, match="Unsupported"):
        await backend.set_presence("sleeping")


@pytest.mark.asyncio
async def test_presence_errors(client, tmp_path, monkeypatch):
    import urllib.error

    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    assert await backend.get_presence("@alice:example.org") is None
    with pytest.raises(RuntimeError, match="presence update failed"):
        await backend.set_presence("online")


@pytest.mark.asyncio
async def test_history_shows_the_latest_edit_under_the_original_id(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    edit = {
        "type": "m.room.message",
        "event_id": "$edit",
        "content": {
            "body": "* fixed",
            "m.new_content": {"msgtype": "m.text", "body": "fixed"},
            "m.relates_to": {"rel_type": "m.replace", "event_id": "$1"},
        },
    }
    timeline = client.get_room(ROOM).timeline_obj
    timeline.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$1", body="typo", timestamp=1, edit=edit)])])
    await settle()

    [message] = await backend.fetch_messages(ROOM, limit=1)
    assert (message.id, message.content, message.is_edited) == ("$1", "fixed", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "direct, extra_members, channel_type",
    [(False, 0, "private"), (True, 0, "direct"), (True, 1, "group")],
)
async def test_rooms_in_m_direct_are_dms(client, tmp_path, direct, extra_members, channel_type):
    room = client.get_room(ROOM)
    room.direct = direct
    room.memberships.update({f"@guest{index}:example.org": sdk.MembershipState.JOIN() for index in range(extra_members)})
    room.memberships["@alice:example.org"] = sdk.MembershipState.JOIN()
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()

    channel = await backend.fetch_channel(ROOM)
    # Joined members only: the bot, Alice, and any guests, not the member who left.
    assert (channel.channel_type.value, channel.member_count) == (channel_type, 2 + extra_members)

    room.timeline_obj.listener.on_update([sdk.TimelineDiff.RESET(values=[item("$dm", body="/help")])])
    await settle()
    [message] = await backend.fetch_messages(ROOM, limit=1)
    assert message.is_dm == direct


def threaded(event_id, root, body):
    raw = {
        "type": "m.room.message",
        "event_id": event_id,
        "sender": "@alice:example.org",
        "origin_server_ts": int(time.time() * 1000) + 1000,
        "content": {"msgtype": "m.text", "body": body, "m.relates_to": {"rel_type": "m.thread", "event_id": root}},
    }
    return FakeItem(FakeEvent(event_id, "@alice:example.org", body, raw=raw))


@pytest.mark.asyncio
async def test_read_thread_pages_back_to_the_root(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    timeline = client.get_room(ROOM).timeline_obj
    timeline.listener.on_update(
        [sdk.TimelineDiff.RESET(values=[threaded("$r1", "$root", "first"), item("$other", body="unrelated"), threaded("$r2", "$root", "second")])]
    )
    timeline.history = [item("$root", body="question")]
    await settle()

    thread = [message async for message in backend.read_thread(ROOM, "$root")]
    assert [message.content for message in thread] == ["question", "first", "second"]
    assert [message.content async for message in backend.read_thread(ROOM, "$root", limit=2)] == ["question", "first"]


@pytest.mark.asyncio
async def test_channel_members_are_the_joined_members(client, tmp_path):
    client.get_room(ROOM).memberships["@alice:example.org"] = sdk.MembershipState.JOIN()
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    members = await backend.fetch_channel_members(ROOM)
    assert sorted((user.id, user.display_name) for user in members) == [("@alice:example.org", "Alice"), (BOT, "Bot")]
    assert await backend.fetch_channel_members("#missing:example.org") == []


@pytest.mark.asyncio
async def test_create_dm_reuses_the_direct_room_or_creates_one(client, tmp_path):
    backend = backend_for(tmp_path, password="pw")
    await backend.connect()
    client.dm_rooms["@alice:example.org"] = client.get_room(ROOM)
    assert await backend.create_dm(["@alice:example.org"]) == ROOM
    assert client.created == []

    room_id = await backend.create_dm(["@bob:example.org"])
    [request] = client.created
    assert (request.is_direct, request.is_encrypted, request.invite) == (True, True, ["@bob:example.org"])
    assert (await backend.fetch_channel(room_id)).is_dm

    group_id = await backend.create_dm(["@bob:example.org", "@carol:example.org"])
    assert backend.channels.get_by_id(group_id).channel_type.value == "group"
