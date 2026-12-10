"""Parser for Slack mrkdwn.

mrkdwn is not CommonMark: ``*bold*``, ``_italic_``, ``~strike~``, ``<url|text>``
links, ``<@U123>`` mentions, and only ``&amp;``, ``&lt;`` and ``&gt;`` as
entities, so it gets its own small parser.
"""

import re
from bisect import bisect_left

from .text import (
    Bold,
    ChannelMention,
    Code,
    CodeBlock,
    Document,
    Emoji,
    Italic,
    LineBreak,
    Link,
    Quote,
    Span,
    Strikethrough,
    Text,
    TextNode,
    UserMention,
)

__all__ = ("parse_slack",)

_FENCE = re.compile(r"```(.*?)```", re.DOTALL)
_CODE = re.compile(r"`([^`\n]+)`")
_ANGLE = re.compile(r"<([^<>\n]+)>")
_EMOJI = re.compile(r":([a-z0-9_+'-]*[a-z_+'-][a-z0-9_+'-]*):")
_HOLE = re.compile("(\\d+)")
_MARKERS = {"*": Bold, "_": Italic, "~": Strikethrough}


def _decode(text: str) -> str:
    # &lt; and &gt; first, so &amp;lt; decodes once to &lt;
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _angle(body: str) -> TextNode:
    """``<...>``: a mention, channel, special mention, or link."""
    target, _, label = body.partition("|")
    target, label = _decode(target), _decode(label)
    if target.startswith("@"):
        return UserMention(user_id=target[1:], display_name=label.lstrip("@"))
    if target.startswith("#"):
        return ChannelMention(channel_id=target[1:], display_name=label)
    if target.startswith("!"):
        # <!here>, <!subteam^ID|@devs>, <!date^...|fallback>
        name, _, ident = target[1:].partition("^")
        if name == "date":
            return Text(content=label or target)
        return UserMention(user_id=ident or name, display_name=label.lstrip("@") or name)
    return Link(text=label or target, url=target)


def _boundary(text: str, index: int) -> bool:
    return index < 0 or index >= len(text) or not text[index].isalnum()


def _closers(text: str) -> dict[str, list[int]]:
    """Positions where each marker could close a span: after non-space text, before a word boundary."""
    closers: dict[str, list[int]] = {char: [] for char in _MARKERS}
    for i, char in enumerate(text):
        if char in closers and i > 0 and not text[i - 1].isspace() and _boundary(text, i + 1):
            closers[char].append(i)
    return closers


def _expand(text: str, held: list[TextNode]) -> list[TextNode]:
    """Text with its held-out nodes put back."""
    nodes: list[TextNode] = []
    pos = 0
    for m in _HOLE.finditer(text):
        index = int(m.group(1))
        if index >= len(held):
            continue
        if m.start() > pos:
            nodes.append(Text(content=_decode(text[pos : m.start()])))
        nodes.append(held[index])
        pos = m.end()
    if pos < len(text):
        nodes.append(Text(content=_decode(text[pos:])))
    return nodes


def _format(text: str, held: list[TextNode]) -> list[TextNode]:
    """``text`` with its ``*x*``, ``_x_`` and ``~x~`` spans turned into nodes, scanning left to right once."""
    closers = _closers(text)
    nodes: list[TextNode] = []
    pending = i = 0
    while i < len(text):
        char = text[i]
        if char in _MARKERS and _boundary(text, i - 1) and i + 1 < len(text) and not text[i + 1].isspace():
            candidates = closers[char]
            k = bisect_left(candidates, i + 2)
            if k < len(candidates):
                end = candidates[k]
                inner = _format(text[i + 1 : end], held)
                nodes.extend(_expand(text[pending:i], held))
                nodes.append(_MARKERS[char](child=inner[0] if len(inner) == 1 else Span(children=inner)))
                i = pending = end + 1
                continue
        i += 1
    nodes.extend(_expand(text[pending:], held))
    return nodes


def _inline(line: str) -> list[TextNode]:
    held: list[TextNode] = []

    def hold(node: TextNode) -> str:
        held.append(node)
        return f"{len(held) - 1}"

    line = line.replace("", "").replace("", "")
    line = _CODE.sub(lambda m: hold(Code(content=_decode(m.group(1)))), line)
    line = _ANGLE.sub(lambda m: hold(_angle(m.group(1))), line)
    line = _EMOJI.sub(lambda m: hold(Emoji(name=m.group(1))), line)
    return _format(line, held)


def _lines(lines: list[str]) -> list[TextNode]:
    nodes: list[TextNode] = []
    for i, line in enumerate(lines):
        if i:
            nodes.append(LineBreak())
        nodes.extend(_inline(line))
    return nodes


def _quote_text(line: str) -> str | None:
    for prefix in (">", "&gt;"):
        if line.startswith(prefix):
            return line[len(prefix) :].removeprefix(" ")
    return None


def _blocks(text: str) -> list[TextNode]:
    """Quotes and plain lines, outside code fences."""
    nodes: list[TextNode] = []
    plain: list[str] = []
    quoted: list[str] = []
    for line in text.split("\n"):
        quote = _quote_text(line)
        if quote is not None:
            if plain:
                nodes.extend(_lines(plain))
                plain = []
            quoted.append(quote)
            continue
        if quoted:
            nodes.append(Quote(child=Span(children=_lines(quoted))))
            quoted = []
        plain.append(line)
    if quoted:
        nodes.append(Quote(child=Span(children=_lines(quoted))))
    if plain:
        nodes.extend(_lines(plain))
    return nodes


def parse_slack(text: str) -> Document:
    """Parse Slack mrkdwn into a Document."""
    nodes: list[TextNode] = []
    parts = _FENCE.split(text)
    for i, part in enumerate(parts):
        if i % 2:
            nodes.append(CodeBlock(content=_decode(part.removeprefix("\n").removesuffix("\n"))))
            continue
        if i:
            part = part.removeprefix("\n")
        if i < len(parts) - 1:
            part = part.removesuffix("\n")
        if part:
            nodes.extend(_blocks(part))
    return Document(children=nodes)
