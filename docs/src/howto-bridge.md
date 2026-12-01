# Bridge messages between platforms

Use {class}`chatom.MessageBridge` to forward messages while translating formatting, channel IDs, attachments, attribution, and linked user mentions.

## Link identities

```python
from chatom import IdentityMapper

mapper = IdentityMapper()
mapper.register_backend("slack", slack_backend)
mapper.register_backend("symphony", symphony_backend)

await mapper.link_by_email("alice@example.com")
```

For users without a shared email address, link known user objects manually:

```python
mapper.link(
    slack_user,
    symphony_user,
    backends=["slack", "symphony"],
)
```

Identities that are already known, for example from configuration, can be built directly and indexed. An account can be written as a `"backend:user_id"` string, a `(backend, user_id)` pair, a mapping, or an {class}`chatom.Account`, and the forms can be mixed:

```python
from chatom import Account, LinkedIdentity

mapper.add_identity(
    LinkedIdentity.model_validate(
        {
            "name": "alice",
            "email": "alice@example.com",
            "refs": [
                "slack:U0123",
                ("irc", "alice"),
                {"backend": "discord", "id": "123456789012345678"},
                Account(backend="matrix", id="@alice:example.org"),
            ],
        }
    )
)
mapper.identity_for("discord", "123456789012345678").name  # "alice"
```

{class}`chatom.LinkedIdentity` and {class}`chatom.Account` serialize to plain values, so identities can be stored and loaded again. Every account serializes as `"backend:user_id"`, whichever form it was given in. `identity_for`, `identity_named`, and `identity_for_email` look only at the local index and make no backend calls.

## Map channels and forward

```python
from chatom import MessageBridge

bridge = MessageBridge(
    source=slack_backend,
    dest=symphony_backend,
    source_name="slack",
    dest_name="symphony",
    identity_mapper=mapper,
    channels={"C0123": "symphony-stream-id"},
)

forwarded = await bridge.forward(incoming_message)
```

Pass `to_channel` to override the channel map for one call:

```python
forwarded = await bridge.forward(
    incoming_message,
    to_channel="incident-room-id",
    include_attachments=False,
)
```

Use {meth}`chatom.MessageBridge.forward_many` when an ordered batch should use the same destination rules.
