"""Parser for the HTML-like formats: Matrix HTML, Telegram HTML, and Symphony MessageML.

Known tags become text nodes, mentions and spoilers become their own nodes, and
any other tag is removed with its text kept. Script and style content is
dropped, and images become links, so nothing is fetched.
"""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

from .parse import _TableNode
from .table import Table, TableRow
from .text import (
    Bold,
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
from .variant import FORMAT, Format

__all__ = ("parse_html",)

_WRAPPERS = {
    "b": Bold,
    "strong": Bold,
    "i": Italic,
    "em": Italic,
    "u": Underline,
    "ins": Underline,
    "s": Strikethrough,
    "strike": Strikethrough,
    "del": Strikethrough,
    "blockquote": Quote,
    "tg-spoiler": Spoiler,
}
_DROPPED = {"script", "style", "mx-reply", "head", "title"}
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
# Tags nested deeper than this are dropped and their text kept, so hostile input can't exhaust the stack
_MAX_DEPTH = 64
# Same test as the Matrix backend: content with no tags or entities is sent as plain text
_MARKUP = re.compile(r"</?[A-Za-z][^>]*>|&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z]+);")
_VOID = {"br", "hr", "img", "mention", "hash", "cash", "emoji"}


class _Cell:
    def __init__(self, text: str, header: bool):
        self.text, self.header = text, header


class _Row:
    def __init__(self, cells: list[_Cell]):
        self.cells = cells


def _plain(items: list) -> str:
    return "".join(_as_node(item).render(Format.PLAINTEXT) for item in items)


def _as_node(item) -> TextNode:
    if isinstance(item, _Cell):
        return Text(content=item.text)
    if isinstance(item, _Row):
        return Text(content=" ".join(cell.text for cell in item.cells))
    return item


def _nodes(items: list) -> list[TextNode]:
    return [_as_node(item) for item in items]


def _one(items: list) -> TextNode:
    nodes = _nodes(items)
    return nodes[0] if len(nodes) == 1 else Span(children=nodes)


def _link(href: str, items: list) -> TextNode:
    text = _plain(items)
    parts = urlsplit(href)
    if parts.netloc == "matrix.to":
        target = unquote(parts.fragment.lstrip("/"))
        if target.startswith("@"):
            return UserMention(user_id=target, display_name=text.lstrip("@") or target)
        if target[:1] in ("#", "!"):
            return ChannelMention(channel_id=target, display_name=text or target)
    if parts.scheme == "tg" and parts.netloc == "user":
        user_id = parse_qs(parts.query).get("id", [""])[0]
        return UserMention(user_id=user_id, display_name=text.lstrip("@") or user_id)
    return Link(text=text or href, url=href)


class _Parser(HTMLParser):
    def __init__(self, newline_breaks: bool) -> None:
        super().__init__(convert_charrefs=True)
        # Telegram shows a newline as a line break; in HTML it is only whitespace.
        self.newline_breaks = newline_breaks
        # Each frame is (tag, attrs, children); the root frame has no tag.
        self.stack: list[tuple[str, dict, list]] = [("", {}, [])]
        self.dropping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if tag in _VOID:
            self._void(tag, attributes)
        elif len(self.stack) > _MAX_DEPTH:
            return
        elif tag in _DROPPED:
            self.dropping += 1
            self.stack.append((tag, attributes, []))
        else:
            self.stack.append((tag, attributes, []))

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if tag in _VOID:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        for depth in range(len(self.stack) - 1, 0, -1):
            if self.stack[depth][0] == tag:
                while len(self.stack) > depth:
                    self._close()
                return

    def handle_data(self, data: str) -> None:
        if self.dropping or not data:
            return
        children = self.stack[-1][2]
        if any(tag in ("pre", "code") for tag, _, _ in self.stack):
            children.append(Text(content=data))
            return
        if not self.newline_breaks:
            # Whitespace between tags separates words, as in a browser
            children.append(Text(content=data if data.strip() else " "))
            return
        for i, line in enumerate(data.split("\n")):
            if i:
                children.append(LineBreak())
            if line:
                children.append(Text(content=line))

    def _void(self, tag: str, attrs: dict) -> None:
        if self.dropping:
            return
        node: TextNode | None = None
        if tag == "br":
            node = LineBreak()
        elif tag == "hr":
            node = HorizontalRule()
        elif tag == "img":
            src = attrs.get("src", "")
            node = Link(text=attrs.get("alt") or src, url=src)
        elif tag == "mention":
            user_id = attrs.get("uid") or attrs.get("email") or ""
            node = UserMention(user_id=user_id) if user_id else None
        elif tag == "hash":
            node = Text(content="#" + attrs.get("tag", ""))
        elif tag == "cash":
            node = Text(content="$" + attrs.get("tag", ""))
        elif tag == "emoji":
            name = attrs.get("shortcode", "")
            node = Emoji(name=name) if name else None
        if node is not None:
            self.stack[-1][2].append(node)

    def _close(self) -> None:
        tag, attrs, children = self.stack.pop()
        if tag in _DROPPED:
            self.dropping -= 1
            return
        if self.dropping:
            return
        self.stack[-1][2].extend(self._build(tag, attrs, children))

    def _build(self, tag: str, attrs: dict, children: list) -> list:
        if tag in _WRAPPERS:
            return [_WRAPPERS[tag](child=_one(children))] if children else []
        if tag == "span" and ("tg-spoiler" in attrs.get("class", "").split() or "data-mx-spoiler" in attrs):
            return [Spoiler(child=_one(children))] if children else []
        if tag in ("p", "div"):
            return [Paragraph(children=_nodes(children))] if children else []
        if tag == "code":
            return [Code(content=_plain(children))]
        if tag == "pre":
            return [CodeBlock(content=_plain(children))]
        if tag == "a":
            return [_link(attrs.get("href", ""), children)]
        if tag in ("ul", "ol"):
            items = [
                n if isinstance(n, ListItem) else ListItem(child=n) for n in _nodes(children) if not (isinstance(n, Text) and not n.content.strip())
            ]
            return [UnorderedList(items=items) if tag == "ul" else OrderedList(items=items)]
        if tag == "li":
            return [ListItem(child=_one(children))]
        if tag in _HEADINGS:
            return [Heading(child=_one(children), level=_HEADINGS[tag])]
        if tag in ("th", "td"):
            return [_Cell(_plain(children).strip(), tag == "th")]
        if tag == "tr":
            return [_Row([item for item in children if isinstance(item, _Cell)])]
        if tag == "table":
            return [_table(children)]
        # Any other tag (thead, tbody, messageML, card, font, ...) keeps its children
        return children


def _rows(items: list) -> list[_Row]:
    return [item for item in items if isinstance(item, _Row)]


def _table(children: list) -> TextNode:
    rows = _rows(children)
    headers = None
    if rows and rows[0].cells and all(cell.header for cell in rows[0].cells):
        headers = TableRow.from_values([cell.text for cell in rows[0].cells], is_header=True)
        rows = rows[1:]
    return _TableNode(table=Table(headers=headers, rows=[TableRow.from_values([cell.text for cell in row.cells]) for row in rows]))


def parse_html(text: str, format: FORMAT = Format.HTML) -> Document:
    """Parse Matrix HTML, Telegram HTML, or Symphony MessageML into a Document."""
    fmt = Format(format) if isinstance(format, str) else format
    plain = fmt == Format.HTML and not _MARKUP.search(text)
    parser = _Parser(newline_breaks=fmt == Format.TELEGRAM_HTML or plain)
    parser.feed(text)
    parser.close()
    while len(parser.stack) > 1:
        parser._close()
    return Document(children=_nodes(parser.stack[0][2]))
