# Format rich messages

Use {class}`chatom.MessageBuilder` for fluent construction and formatting nodes when you need exact tree structure.

## Build common text structures

```python
from chatom import MessageBuilder

message = (
    MessageBuilder()
    .heading("Incident update", level=2)
    .paragraph("Database latency has returned to normal.")
    .bold("Status: ")
    .text("resolved")
    .line_break()
    .link("Runbook", "https://example.com/runbook")
    .build()
)

content = message.render_for("slack")
```

The builder supports text, bold, italic, strikethrough, inline code, code blocks, links, quotes, callouts, headings, paragraphs, line breaks, lists, tables, images, attachments, embeds, and arbitrary nodes.

## Add a table

```python
message = (
    MessageBuilder()
    .table(
        [["api", "healthy"], ["workers", "degraded"]],
        headers=["service", "state"],
        caption="Service health",
    )
    .build()
)
```

{class}`chatom.Table` also provides {meth}`chatom.Table.from_data` and {meth}`chatom.Table.from_dict_list` when a table is built separately.

## Compose nodes directly

```python
from chatom import Bold, Document, Paragraph, Text

content = Document(
    children=[
        Paragraph(
            children=[
                Text(content="Hello "),
                Bold(child=Text(content="team")),
            ]
        )
    ]
)

print(content.render("markdown"))
```

A callout sets content apart as a note, tip, important point, warning, or caution:

```python
from chatom.format import Callout, CalloutKind, Text

warning = Callout(child=Text(content="The disk is almost full."), kind=CalloutKind.WARNING)
```

Symphony shows it as a card with a colored edge, and the other backends show it as a quote. The text has no color of its own, so it follows the reader's light or dark theme. Each kind starts with an emoji and its name in bold. Pass `emoji` or `title` to replace either one, or an empty string to leave it out. `accent` replaces the kind's color with red, orange, yellow, green, blue, purple, cyan, or grey.

`Message.from_formatted` sends a callout at the top level of a message to Slack and Discord as an embed, which they show after the text with the callout's color on its edge. `Callout.to_embed` returns that embed if you send messages another way.

A callout can have its own buttons and menus in `components`. Symphony renders them inside the card, and Slack shows them inside the embed. On the other backends `Message.from_formatted` adds them to the components of the message.

Direct nodes support nested styles, spans, lists, headings, quotes, code, user and channel mentions, emoji, and raw platform markup.

`Text`, code, link text, and table cells are escaped for the target format: `&`, `<`, and `>` become entities in HTML, Telegram HTML, Symphony MessageML, and Slack mrkdwn, so user-supplied text cannot turn into markup. Use `Raw` for markup you mean to send. Incoming Slack messages are unescaped, so `Message.content` shows what the user typed while Slack's own markup, such as `<@U123>`, stays as sent.

## Mention a user or channel

```python
from chatom import Channel, FormattedMessage, User

alice = User(id="U123", name="Alice")
operations = Channel(id="C123", name="operations")

message = (
    FormattedMessage()
    .mention(alice)
    .add_text(" posted an update in ")
    .channel_mention(operations)
)
```

## Convert existing Markdown

```python
from chatom.format import convert_format, parse_markdown

parsed = parse_markdown("**Ready** for [release](https://example.com)")
message_ml = parsed.render("symphony_messageml")
plain_text = convert_format("**Ready**", "markdown", "plaintext")
```

## Show a message in a web page

`parse_markup` reads text in any backend's own markup: Slack mrkdwn, Discord and Zulip Markdown, Matrix and Telegram HTML, Symphony MessageML, and IRC formatting codes. Mentions, channel references, custom emoji, and spoilers become their own nodes.

`render_safe_html` writes a node tree as HTML that can go straight into a page. It uses only the tags in `SAFE_HTML_TAGS`, escapes all text, keeps links only for `http`, `https`, and `mailto` URLs, and marks mentions, channels, emoji, and spoilers with the `chatom-mention`, `chatom-channel`, `chatom-emoji`, and `chatom-spoiler` classes. `message_to_safe_html` does the same for a whole `Message`, adding its attachments and embeds and using the names in `message.mentions`.

```python
from chatom import Message
from chatom.format import message_to_safe_html, parse_markup, render_safe_html

html = render_safe_html(parse_markup("*Ready* for <https://example.com|release>, <@U123>", "slack-markdown"))
preview = message_to_safe_html(Message(backend="discord", content="**Ready** ||soon||"))
```

`message_to_safe_html` renders `message.content`, which is what backends send, and ignores `formatted_content`.

## Add embeds and interactive components

```python
from chatom import FormattedMessage
from chatom.format import ButtonStyle, SelectOption

message = FormattedMessage().add_text("Deploy this release?")
message.add_button("Deploy", action_id="deploy", style=ButtonStyle.SUCCESS)
message.add_select(
    "environment",
    [
        SelectOption(label="Staging", value="staging"),
        SelectOption(label="Production", value="production"),
    ],
)
message.add_embed(title="Release 2.4", description="All checks passed", color=0x2E7D32)

components = message.get_components("slack-markdown")
embeds = message.get_embeds_for("discord")
```

`send_message` takes both as they are: `components=message.components` and `embeds=[item.embed for item in message.embeds]`. Slack and Discord show an embed themselves, and the other backends get it as text after the content. `Message.from_formatted` keeps the embeds and components of the formatted message.
