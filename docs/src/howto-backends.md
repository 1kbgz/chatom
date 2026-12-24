# Connect and send through a backend

Install Chatom and the SDKs for the platforms you use:

```bash
pip install chatom
pip install slack-sdk discord.py matrix-sdk-python symphony-bdk-python python-telegram-bot zulip
```

## Create a backend

Each adapter accepts its own configuration model:

```python
from chatom.discord import DiscordBackend, DiscordConfig
from chatom.irc import IRCBackend, IRCConfig
from chatom.matrix import MatrixBackend, MatrixConfig
from chatom.slack import SlackBackend, SlackConfig
from chatom.symphony import SymphonyBackend, SymphonyConfig
from chatom.telegram import TelegramBackend, TelegramConfig
from chatom.zulip import ZulipBackend, ZulipConfig

slack = SlackBackend(config=SlackConfig(bot_token="xoxb-..."))
discord = DiscordBackend(config=DiscordConfig(token="..."))
irc = IRCBackend(config=IRCConfig(server="irc.example.org", channels=["#operations"]))
matrix = MatrixBackend(
    config=MatrixConfig(
        homeserver="https://matrix.example.org",
        user_id="@chatom:example.org",
        access_token="...",
        device_id="CHATOM",
        store_path="/var/lib/chatom/matrix",
    )
)
symphony = SymphonyBackend(
    config=SymphonyConfig(
        host="company.symphony.com",
        bot_username="chatom-bot",
        bot_private_key_path="bot-private-key.pem",
    )
)
telegram = TelegramBackend(config=TelegramConfig(bot_token="..."))
zulip = ZulipBackend(
    config=ZulipConfig(site="https://example.zulipchat.com", email="chatom@example.com", api_key="...")
)
```

Pass secrets from environment variables or a secret manager in production.

## Matrix devices and encrypted rooms

`MatrixBackend` uses [matrix-sdk-python](https://pypi.org/project/matrix-sdk-python/), which wraps matrix-rust-sdk, and reads and posts in both encrypted and unencrypted rooms:

```python
from chatom.matrix import MatrixBackend, MatrixConfig

matrix = MatrixBackend(
    config=MatrixConfig(
        homeserver="https://matrix.example.org",
        user_id="@chatom:example.org",
        password="...",
        device_id="CHATOM",
        store_path="/var/lib/chatom/matrix",
        recovery_key="...",
    )
)
```

`store_path` holds the device's encryption keys and the login session, so keep it on persistent local storage; the store is a SQLite database, which does not work reliably over NFS. The first connect logs in with the password or access token and saves the session there; later connects restore it and keep the same device. Two processes must not share a store, and each machine that runs the bot needs its own device.

Clients that exclude insecure devices only share room keys with devices their owner has cross-signed. If the account already has a cross-signing identity, for example from signing in with Element, `recovery_key` lets a new device restore that identity and sign itself. matrix-sdk-python has no presence API, so presence goes through the homeserver's REST endpoints with the session's access token.

## Symphony emoji reactions

Symphony users react to messages with emoji, but no public Agent or Pod REST
endpoint exposes reactions to a bot, so `SYMPHONY_CAPABILITIES` leaves
`EMOJI_REACTIONS` out and `add_reaction` refuses by default.

The web client reacts through an internal service, `POST /maestro/reactions/v1/message`, which accepts a bot's session token.
`use_internal_reactions` opts in to it:

```python
symphony = SymphonyBackend(
    config=SymphonyConfig(
        host="develop2.symphony.com",
        bot_username="my-bot",
        bot_private_key_path="/path/to/key.pem",
        use_internal_reactions=True,
    )
)
await symphony.add_reaction(message=sent, emoji="\N{THUMBS UP SIGN}")
await symphony.remove_reaction(message=sent, emoji="\N{THUMBS UP SIGN}")
reactions = await symphony.fetch_reactions(sent)
```

`fetch_reactions` reads the same service and returns one `ReactionEvent` per user and emoji, oldest first.

That service is not part of Symphony's published API specification and may
change without notice, which is why the flag defaults to off. An instance with
the flag set declares `Capability.EMOJI_REACTIONS` so capability-gated callers
see the truth, while the shared module constant stays unchanged.

Symphony itself answers `REACTIONS_INVALID_EMOJI` for a shortname, so common
shortnames are translated: `":thumbsup:"`, `"thumbsup"`, and `"+1"` all become
👍, matching how reactions are named for the other backends. Install the
optional `emoji` package to cover every shortname; without it a small built-in
set is translated and anything else has to arrive as the character or as an
`Emoji` carrying `unicode`.

## Use the common lifecycle

The rest of the workflow is backend-independent:

```python
async def announce(backend, channel_name: str, content: str):
    await backend.connect()
    try:
        channel = await backend.fetch_channel(name=channel_name)
        return await backend.send_message(channel, content)
    finally:
        await backend.disconnect()
```

{meth}`chatom.BackendBase.fetch_channel` accepts an identifier or named keyword. Methods that accept a channel generally accept either a channel ID or a {class}`chatom.Channel`.

{meth}`chatom.BackendBase.list_channels` returns the channels the bot is in. Slack leaves out archived channels, Discord lists the text channels the bot can view, and IRC and Matrix list the channels and rooms the bot has joined since it connected. Telegram's Bot API cannot list chats, so it raises `NotImplementedError`.

Content longer than the backend's `max_message_length` is sent as several messages, split at line breaks. A code block cut by a split is closed and reopened so each message renders on its own. The first message is the reply when `reply_to` is set, the last carries any attachments or embeds, and `send_message` returns the first. IRC and Symphony send content whole: IRC splits into lines itself, and a Symphony MessageML document cannot be divided. A backend changes this by overriding {meth}`chatom.BackendBase.split_content`.

## Use the synchronous facade

For a synchronous caller, use {attr}`chatom.BackendBase.sync` and close it when finished:

```python
backend.sync.connect()
try:
    channel = backend.sync.fetch_channel(name="operations")
    backend.sync.send_message(channel, "Deployment complete")
finally:
    backend.sync.disconnect()
    backend.sync.close()
```

## Check an optional operation

```python
from chatom import Capability

if backend.capabilities.supports(Capability.EMOJI_REACTIONS):
    await backend.add_reaction(message, "thumbsup")
```

Consult the backend's {class}`chatom.BackendCapabilities` before relying on reactions, presence, editing, files, threads, or interactions.

## Read and search messages

```python
from datetime import datetime, timedelta, timezone

since = datetime.now(timezone.utc) - timedelta(hours=1)
messages = await backend.fetch_messages(channel, limit=100, after=since)

async for message in backend.read_messages(channel, limit=20):
    print(message.author_name, message.content)

if backend.capabilities.supports(Capability.MESSAGE_SEARCH):
    matches = await backend.search_messages("deployment", channel=channel)
```

History is returned newest-first. Bounds accept message IDs, {class}`chatom.Message` objects, or timezone-aware datetimes.

## Reply and work with threads

```python
parent = await backend.send_message(channel, "Deployment discussion")
reply = await backend.send_message(channel, "All checks passed", reply_to=parent)
thread_reply = await backend.reply_in_thread(parent, "Following up in the thread")
```

Use {meth}`chatom.BackendBase.create_thread` for platforms where a thread is a named object and {meth}`chatom.BackendBase.read_thread` to iterate its messages.

### Find what a message replies to

```python
replied = await backend.fetch_replied_message(message)
if replied is not None:
    print(replied.author_id, replied.content)

text, quote = message.split_reply_quote(message.content)
```

`fetch_replied_message` returns `message.reply_to` when the platform sent the replied-to message with the reply: Symphony, Zulip, Telegram, Discord, and Matrix replies that include a fallback quote. Slack sends a thread reply without its root, so the Slack backend reads the root with `conversations.replies`. Matrix looks a reply without a fallback up in the room's loaded timeline.

Symphony, Zulip's "Quote and reply", and some Matrix clients also put the quoted message at the start of the reply's text. `split_reply_quote` returns the author's text and that quote separately; it returns the text unchanged on other platforms. Symphony's text and quote come back as plain text, since the quote ends at a rule of em dashes rather than at a tag. The split does not depend on the language of the quote's header.

## Edit, delete, and react

```python
if backend.capabilities.supports(Capability.EDITING):
    message = await backend.edit_message(message, "Corrected content")

if backend.capabilities.supports(Capability.EMOJI_REACTIONS):
    await backend.add_reaction(message, "thumbsup")
    await backend.remove_reaction(message, "thumbsup")

if backend.capabilities.supports(Capability.DELETING):
    await backend.delete_message(message)
```

## Upload and download files

```python
uploaded = await backend.upload_file(
    channel,
    report_bytes,
    filename="report.csv",
    content_type="text/csv",
    content="Latest report",
)

for attachment in incoming_message.attachments:
    data = await backend.download_attachment(attachment, message=incoming_message)
```

## Send a direct message

```python
user = await backend.fetch_user(email="alice@example.com")
message = await backend.send_dm(user, "The report is ready")
```

## Listen for events

```python
async for message in backend.listen(channel=channel):
    if message.content == "ping":
        await backend.reply_in_thread(message, "pong")
```

`message.mentions` lists the users a message mentions, and `message.mention_texts` maps each of their IDs to the text that mentions them in `message.content`, such as `<@U123>` on Slack, `@**Alice Smith**` on Zulip, or the display name shown for a Matrix or Telegram mention. Use it to find or remove mentions in the text. Telegram cannot look up a user by `@username`, so those mentions resolve only for users the bot has already seen send a message.

### Receive reactions

{meth}`chatom.BackendBase.stream_events` yields each new message and each {class}`chatom.base.ReactionEvent` from one connection. It takes the same `channel`, `skip_own`, and `skip_history` filters as `listen`. Read reactions from this stream rather than opening a second one: Slack spreads events across open connections, and Telegram allows only one poller.

```python
from chatom.base import ReactionEvent, ReactionEventType

async for event in backend.stream_events(channel=channel):
    if isinstance(event, ReactionEvent) and event.event_type == ReactionEventType.ADDED:
        print(event.user_id, "reacted", event.emoji, "to", event.message_id)
```

A reaction event's `message` carries only the message ID, its channel, and the author where the platform reports one. Fetch the message for its content.

| Backend       | Setup                                                                                                |
| ------------- | ---------------------------------------------------------------------------------------------------- |
| Slack         | Subscribe the app to `reaction_added` and `reaction_removed`, which need the `reactions:read` scope. |
| Discord       | Keep the `guild_reactions` and `dm_reactions` intents, which `discord.Intents.default()` enables.    |
| Telegram      | Make the bot an administrator in group chats. An anonymous reaction has no `user`.                   |
| Zulip         | None.                                                                                                |
| Matrix        | None. Reactions made before the stream started are not reported as added.                            |
| Symphony, IRC | Not supported: `stream_events` yields messages only.                                                 |

Button, menu, and modal events are not streamed yet: {meth}`chatom.BackendBase.stream_interactions` raises `NotImplementedError` on every built-in backend. See [Handle buttons and menus](howto-interactions.md) for dispatching events your application receives itself.

## Manage presence

```python
if backend.capabilities.supports(Capability.PRESENCE):
    await backend.set_presence("online", "Ready")
    presence = await backend.get_presence(user)
```
