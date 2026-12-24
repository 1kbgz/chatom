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
await backend.send_message(channel, text, components=message.components)
```

`send_message` takes the components as a `ComponentContainer` or as the list `get_components` returns, and gives them to the platform in its own form: Slack blocks, a Discord view, a Telegram inline keyboard, or a Symphony form in the message. Telegram has buttons only, so a menu is left out there. Matrix, Zulip, and IRC have no components and ignore them.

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

The Slack, Discord, Telegram, and Symphony backends implement {meth}`chatom.BackendBase.stream_interactions`, which yields an {class}`chatom.Interaction` for each press of a button or choice from a menu:

```python
async for event in backend.stream_interactions():
    await registry.dispatch(event)
```

`event.action_id` is the component's action ID on every backend. The interaction stream uses the same connection as `stream_messages`, so both can run at once.

- Slack needs an app token and interactivity enabled. `event.response_token` is the payload's `response_url`.
- Discord and Telegram expect an answer to each interaction, so the stream acknowledges it without changing the message.
- Symphony accepts elements only inside a form, so components are rendered in one. Set `form_id` on the {class}`chatom.format.ComponentContainer` to tell the forms of different messages apart. It comes back as `event.metadata["form_id"]`, with the form's values in `event.metadata["form_values"]`.

On Matrix, Zulip, and IRC `stream_interactions` raises `NotImplementedError`.

Use {meth}`chatom.InteractionRegistry.register_default` for unmatched action IDs and {meth}`chatom.InteractionRegistry.unregister` when a handler is no longer active.
