# Handle buttons and menus

Create components with stable action IDs, send their backend payloads, then dispatch incoming interactions with {class}`chatom.InteractionRegistry`.

## Build components

```python
from chatom import FormattedMessage
from chatom.format import ButtonStyle, SelectOption

message = FormattedMessage().add_text("Deploy release 2.4?")
message.add_button(
    "Deploy",
    action_id="deploy_release",
    style=ButtonStyle.SUCCESS,
    value="2.4",
)
message.add_select(
    "target_environment",
    [
        SelectOption(label="Staging", value="staging"),
        SelectOption(label="Production", value="production"),
    ],
)

text = message.render_for(backend.name)
components = message.get_components(backend.get_format())
await backend.send_message(channel, text, components=components)
```

Backend SDKs use different payload keyword names. Consult the concrete backend's send method when passing structured components.

## Register handlers

```python
from chatom import InteractionRegistry

registry = InteractionRegistry()

@registry.on("deploy_release")
async def deploy(event):
    release = event.value
    await backend.send_message(event.channel, f"Deploying {release}")

@registry.on("target_environment")
def select_environment(event):
    return event.value
```

Handlers may be synchronous or asynchronous. Multiple handlers for an action run in registration order.

## Dispatch interactions

No built-in backend implements {meth}`chatom.BackendBase.stream_interactions` yet; it raises `NotImplementedError`. Build a {class}`chatom.Interaction` from the event your platform delivers, such as a Slack `block_actions` payload or a Discord component interaction, and dispatch it:

```python
await registry.dispatch(event)
```

Use {meth}`chatom.InteractionRegistry.register_default` for unmatched action IDs and {meth}`chatom.InteractionRegistry.unregister` when a handler is no longer active.
