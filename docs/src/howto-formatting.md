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

The builder supports text, bold, italic, strikethrough, inline code, code blocks, links, quotes, headings, paragraphs, line breaks, lists, tables, images, attachments, embeds, and arbitrary nodes.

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

components = message.get_components("slack_markdown")
embeds = message.get_embeds_for("discord")
```

Send rendered text and structured payloads using the keyword arguments expected by the selected backend.
