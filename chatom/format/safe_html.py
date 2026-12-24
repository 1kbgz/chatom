"""Render chatom text nodes as HTML that is safe to put straight into a web page.

The output uses only the tags in ``SAFE_HTML_TAGS``, escapes all text, and keeps
links only for http, https, and mailto URLs. It walks the node tree itself
instead of calling ``render(Format.HTML)``, which writes link text, URLs, and
mention names without escaping them.
"""

from html import escape
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .message import get_format_for_backend
from .parse import _TableNode, parse_markup
from .table import Table
from .text import (
    Bold,
    Callout,
    ChannelMention,
    Code,
    CodeBlock,
    Document,
    Emoji,
    Heading,
    HorizontalRule,
    Italic,
    LineBreak,
    Link,
    ListItem,
    OrderedList,
    Paragraph,
    Quote,
    Span,
    Spoiler,
    Strikethrough,
    Text,
    TextNode,
    Underline,
    UnorderedList,
    UserMention,
)
from .variant import Format

if TYPE_CHECKING:
    from chatom.base import Message

__all__ = ("SAFE_HTML_CLASSES", "SAFE_HTML_TAGS", "message_to_safe_html", "render_safe_html")

SAFE_HTML_TAGS = frozenset(
    [
        "p",
        "br",
        "strong",
        "em",
        "u",
        "s",
        "code",
        "pre",
        "blockquote",
        "ul",
        "ol",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "a",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "span",
        "div",
    ]
)
SAFE_HTML_CLASSES = frozenset(("chatom-mention", "chatom-channel", "chatom-emoji", "chatom-spoiler", "chatom-attachment", "chatom-embed"))
_SAFE_SCHEMES = {"http", "https", "mailto"}
_WRAPPERS = {Bold: "strong", Italic: "em", Underline: "u", Strikethrough: "s", Quote: "blockquote", ListItem: "li"}


def _escape(text: str) -> str:
    return escape(text, quote=True)


def safe_url(url: str) -> str | None:
    """``url`` stripped, or None unless it is an http, https, or mailto URL."""
    url = url.strip()
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return None
    return url if scheme in _SAFE_SCHEMES else None


def _span(css_class: str, inner: str) -> str:
    return f'<span class="{css_class}">{inner}</span>'


def _table(table: Table) -> str:
    def row(cells, tag: str) -> str:
        return "<tr>" + "".join(f"<{tag}>{_escape(str(cell.content))}</{tag}>" for cell in cells) + "</tr>"

    head = f"<thead>{row(table.headers.cells, 'th')}</thead>" if table.headers else ""
    body = "".join(row(r.cells, "td") for r in table.rows)
    return f"<table>{head}<tbody>{body}</tbody></table>" if body else f"<table>{head}</table>"


def render_safe_html(node: TextNode) -> str:
    """``node`` as HTML built only from ``SAFE_HTML_TAGS``, with all text escaped."""
    if isinstance(node, Text):
        # A lone newline separates Markdown blocks; HTML blocks are already separate.
        return "" if node.content == "\n" else _escape(node.content)
    if isinstance(node, (Span, Document)):
        return "".join(render_safe_html(child) for child in node.children)
    if isinstance(node, Paragraph):
        return "<p>" + "".join(render_safe_html(child) for child in node.children) + "</p>"
    for node_type, tag in _WRAPPERS.items():
        if isinstance(node, node_type):
            return f"<{tag}>{render_safe_html(node.child)}</{tag}>"
    if isinstance(node, Callout):
        emoji = f"{_escape(node.shown_emoji)} " if node.shown_emoji else ""
        title = f"<strong>{_escape(node.shown_title)}</strong><br>" if node.shown_title else ""
        return f"<blockquote>{emoji}{title}{render_safe_html(node.child)}</blockquote>"
    if isinstance(node, Spoiler):
        return _span("chatom-spoiler", render_safe_html(node.child))
    if isinstance(node, Heading):
        level = min(max(int(node.level), 1), 6)
        return f"<h{level}>{render_safe_html(node.child)}</h{level}>"
    if isinstance(node, Code):
        return f"<code>{_escape(node.content)}</code>"
    if isinstance(node, CodeBlock):
        return f"<pre><code>{_escape(node.content)}</code></pre>"
    if isinstance(node, Link):
        url = safe_url(node.url)
        text = _escape(node.text or node.url)
        return f'<a href="{_escape(url)}">{text}</a>' if url else text
    if isinstance(node, LineBreak):
        return "<br>"
    if isinstance(node, HorizontalRule):
        return "<hr>"
    if isinstance(node, (UnorderedList, OrderedList)):
        tag = "ul" if isinstance(node, UnorderedList) else "ol"
        return f"<{tag}>" + "".join(render_safe_html(item) for item in node.items) + f"</{tag}>"
    if isinstance(node, UserMention):
        return _span("chatom-mention", "@" + _escape(node.display_name or node.user_id))
    if isinstance(node, ChannelMention):
        label = node.display_name or node.channel_id
        return _span("chatom-channel", _escape(label if label.startswith("#") else f"#{label}"))
    if isinstance(node, Emoji):
        return _escape(node.unicode) if node.unicode else _span("chatom-emoji", _escape(f":{node.name}:"))
    if isinstance(node, _TableNode):
        return _table(node.table)
    return _escape(node.render(Format.PLAINTEXT))


def _name_mentions(node: TextNode, names: dict[str, str]) -> None:
    """Give each unnamed ``UserMention`` under ``node`` its name from ``names``."""
    if isinstance(node, UserMention) and not node.display_name and node.user_id in names:
        node.display_name = names[node.user_id]
    for attr in ("child", "children", "items"):
        value = getattr(node, attr, None)
        for child in value if isinstance(value, list) else [value] if value is not None else []:
            if isinstance(child, TextNode):
                _name_mentions(child, names)


def _linked(text: str, url: str) -> str:
    safe = safe_url(url) if url else None
    return f'<a href="{_escape(safe)}">{_escape(text)}</a>' if safe else _escape(text)


def message_to_safe_html(message: "Message") -> str:
    """``message`` as safe HTML: its content in its backend's markup, then attachments and embeds.

    Only ``content`` is rendered, since that is what backends send;
    ``formatted_content`` is ignored.
    """
    fmt = get_format_for_backend(message.backend or "")
    parts = []
    if message.content and message.content.strip():
        document = parse_markup(message.content, fmt)
        names = {str(user.id): user.display_name or user.name for user in message.mentions if user.display_name or user.name}
        if names:
            _name_mentions(document, names)
        parts.append(render_safe_html(document))
    for attachment in message.attachments:
        name = attachment.filename or attachment.url or "attachment"
        parts.append(f'<div class="chatom-attachment">{_linked(name, attachment.url)}</div>')
    for embed in message.embeds:
        inner = []
        if embed.title:
            inner.append(f"<div><strong>{_linked(embed.title, embed.url)}</strong></div>")
        if embed.description:
            inner.append(render_safe_html(parse_markup(embed.description, fmt)))
        inner.extend(f"<div><strong>{_escape(field.name)}</strong> {_escape(field.value)}</div>" for field in embed.fields)
        parts.append(f'<div class="chatom-embed">{"".join(inner)}</div>')
    return "".join(parts)
