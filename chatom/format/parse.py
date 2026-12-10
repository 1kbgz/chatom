"""Markdown parser for chatom format system.

Uses mistune (a proper markdown parser) to produce an AST, then converts
to chatom TextNode trees for multi-format rendering.
"""

import re
from collections.abc import Callable

import mistune
from pydantic import Field

from .parse_slack import parse_slack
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

__all__ = ("convert_format", "parse_markdown", "parse_markup")

# Singleton mistune parser with table + strikethrough support
_md = mistune.create_markdown(renderer="ast", plugins=["table", "strikethrough"])


def _entity_rule(tok_type: str, attrs: Callable[[str], dict]) -> Callable:
    """A mistune inline rule that turns the whole match into one ``tok_type`` token."""

    def parse_entity(inline, m, state):
        state.append_token({"type": tok_type, "raw": m.group(0), "attrs": attrs(m.group(0))})
        return m.end()

    return parse_entity


def _wrap_rule(tok_type: str, width: int) -> Callable:
    """A mistune inline rule for text between two markers ``width`` characters long."""

    def parse_wrapped(inline, m, state):
        inner = state.copy()
        inner.src = m.group(0)[width:-width]
        state.append_token({"type": tok_type, "children": inline.render(inner)})
        return m.end()

    return parse_wrapped


def _zulip_mention(raw: str) -> dict:
    # @**Name**, @_**Name** (silent), or @**Name|id**
    name, _, user_id = raw.lstrip("@_").strip("*").partition("|")
    return {"id": user_id or name, "name": name}


def _zulip_channel(raw: str) -> dict:
    # #**stream** or #**stream>topic**
    name = raw.lstrip("#").strip("*")
    return {"id": name, "name": name}


def _discord_emoji(raw: str) -> dict:
    # <:name:id> or <a:name:id> (animated)
    _, name, emoji_id = raw.strip("<>").split(":")
    return {"name": name, "id": emoji_id}


def _markdown_with(rules: list) -> mistune.Markdown:
    md = mistune.create_markdown(renderer="ast", plugins=["table", "strikethrough"])
    for name, pattern, func in rules:
        md.inline.register(name, pattern, func, before="emphasis")
    return md


_WRAPPED = r"(?=\S)[\s\S]+?(?<=\S)"
_zulip_md = _markdown_with(
    [
        ("zulip_user", r"@_?\*\*[^*\n]+?\*\*", _entity_rule("user_mention", _zulip_mention)),
        ("zulip_channel", r"#\*\*[^*\n]+?\*\*", _entity_rule("channel_mention", _zulip_channel)),
    ]
)
_discord_md = _markdown_with(
    [
        ("discord_user", r"<@[!&]?\d+>", _entity_rule("user_mention", lambda raw: {"id": raw.strip("<@!&>")})),
        ("discord_channel", r"<#\d+>", _entity_rule("channel_mention", lambda raw: {"id": raw.strip("<#>")})),
        ("discord_emoji", r"<a?:\w+:\d+>", _entity_rule("custom_emoji", _discord_emoji)),
        # Discord reads __x__ as underline, not bold
        ("discord_underline", r"__" + _WRAPPED + r"__(?!_)", _wrap_rule("underline", 2)),
        ("discord_spoiler", r"\|\|" + _WRAPPED + r"\|\|", _wrap_rule("spoiler", 2)),
    ]
)


class _TableNode(TextNode):
    """Adapter wrapping a Table as a TextNode for Document inclusion."""

    table: Table = Field(description="The wrapped table.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        return self.table.render(format)


def _convert_inline(nodes: list) -> TextNode:
    """Convert a list of mistune inline AST nodes to a single TextNode."""
    result: list[TextNode] = []
    for node in nodes:
        result.append(_convert_node(node))
    if len(result) == 1:
        return result[0]
    return Span(children=result)


def _convert_node(node: dict) -> TextNode:
    """Convert a single mistune AST node to a TextNode."""
    t = node["type"]

    if t == "text":
        return Text(content=node.get("raw", ""))

    if t == "softbreak":
        # Chat platforms show a single newline as a line break, so HTML and MessageML need <br/> there.
        return LineBreak()

    if t == "linebreak":
        return LineBreak()

    if t == "strong":
        return Bold(child=_convert_inline(node["children"]))

    if t == "emphasis":
        return Italic(child=_convert_inline(node["children"]))

    if t == "strikethrough":
        return Strikethrough(child=_convert_inline(node["children"]))

    if t == "underline":
        return Underline(child=_convert_inline(node["children"]))

    if t == "spoiler":
        return Spoiler(child=_convert_inline(node["children"]))

    if t == "user_mention":
        return UserMention(user_id=node["attrs"]["id"], display_name=node["attrs"].get("name", ""))

    if t == "channel_mention":
        return ChannelMention(channel_id=node["attrs"]["id"], display_name=node["attrs"].get("name", ""))

    if t == "custom_emoji":
        return Emoji(name=node["attrs"]["name"], custom_id=node["attrs"]["id"])

    if t == "codespan":
        return Code(content=node.get("raw", ""))

    if t == "link":
        link_text = _render_inline_text(node.get("children", []))
        url = node.get("attrs", {}).get("url", "")
        return Link(text=link_text, url=url)

    if t == "image":
        # Render as a link fallback
        alt_text = _render_inline_text(node.get("children", [])) or "image"
        url = node.get("attrs", {}).get("url", "")
        return Link(text=alt_text, url=url)

    # Fallback: render raw content as text
    return Text(content=node.get("raw", ""))


def _convert_block(node: dict) -> TextNode:
    """Convert a block-level mistune AST node to a TextNode."""
    t = node["type"]

    if t == "paragraph":
        return Paragraph(children=[_convert_inline(node["children"])])

    if t == "heading":
        level = node.get("attrs", {}).get("level", 1)
        return Heading(child=_convert_inline(node["children"]), level=level)

    if t == "block_code":
        language = node.get("attrs", {}).get("info", "") or ""
        raw = node.get("raw", "")
        # mistune includes trailing newline in raw; strip it
        raw = raw.removesuffix("\n")
        return CodeBlock(content=raw, language=language)

    if t == "block_quote":
        inner = [_convert_block(child) for child in node.get("children", [])]
        if len(inner) == 1:
            return Quote(child=inner[0])
        return Quote(child=Span(children=inner))

    if t == "thematic_break":
        return HorizontalRule()

    if t == "blank_line":
        # Text formats need the blank line between blocks; HTML and MessageML blocks are already separate.
        return Text(content="\n")

    if t == "list":
        ordered = node.get("attrs", {}).get("ordered", False)
        items: list[ListItem] = []
        for child in node.get("children", []):
            if child["type"] == "list_item":
                item_children = child.get("children", [])
                if item_children:
                    # list_item contains block_text or paragraphs
                    inner_nodes = []
                    for ic in item_children:
                        if ic["type"] == "block_text" or ic["type"] == "paragraph":
                            inner_nodes.append(_convert_inline(ic["children"]))
                        else:
                            inner_nodes.append(_convert_block(ic))
                    content = inner_nodes[0] if len(inner_nodes) == 1 else Span(children=inner_nodes)
                else:
                    content = Text(content="")
                items.append(ListItem(child=content))
        if ordered:
            return OrderedList(items=items)
        return UnorderedList(items=items)

    if t == "table":
        headers_node = None
        rows: list[TableRow] = []
        for child in node.get("children", []):
            if child["type"] == "table_head":
                cells = [_render_inline_text(cell.get("children", [])) for cell in child.get("children", [])]
                headers_node = TableRow.from_values(cells, is_header=True)
            elif child["type"] == "table_body":
                for row in child.get("children", []):
                    cells = [_render_inline_text(cell.get("children", [])) for cell in row.get("children", [])]
                    rows.append(TableRow.from_values(cells))
        return _TableNode(table=Table(headers=headers_node, rows=rows))

    # Fallback
    return Text(content=node.get("raw", ""))


def _render_inline_text(nodes: list) -> str:
    """Render inline AST nodes to plain text (for table cells)."""
    parts = []
    for node in nodes:
        if "children" in node:
            parts.append(_render_inline_text(node["children"]))
        else:
            parts.append(node.get("raw", ""))
    return "".join(parts)


def parse_markdown(text: str) -> Document:
    """Parse a markdown string into a Document of TextNode objects.

    Uses mistune to parse the markdown into an AST, then converts to
    chatom's TextNode tree for multi-format rendering.

    Args:
        text: Markdown-formatted string.

    Returns:
        Document containing the parsed TextNode tree.
    """
    return _parse_with(_md, text)


def _parse_with(md: mistune.Markdown, text: str) -> Document:
    ast = md(text)
    nodes = [_convert_block(node) for node in ast if isinstance(node, dict)]
    return Document(children=nodes)


_IRC_STYLES = {"\x02": Bold, "\x1d": Italic, "\x1f": Underline, "\x1e": Strikethrough, "\x11": Code}
_IRC_ORDER = list(_IRC_STYLES.values())
# Colors (\x03 and hex \x04) and reverse video (\x16) have no node, so they are removed
_IRC_COLOR = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?|\x04(?:[0-9a-fA-F]{6}(?:,[0-9a-fA-F]{6})?)?|\x16")


def _irc_nodes(runs: list[tuple[str, frozenset]], order: list) -> list[TextNode]:
    """Nodes for ``runs`` of text, grouping neighbors that share the next style in ``order``."""
    if not order:
        nodes: list[TextNode] = []
        for text, _ in runs:
            for i, line in enumerate(text.split("\n")):
                if i:
                    nodes.append(LineBreak())
                if line:
                    nodes.append(Text(content=line))
        return nodes
    style, rest = order[0], order[1:]
    nodes = []
    i = 0
    while i < len(runs):
        styled = style in runs[i][1]
        j = i
        while j < len(runs) and (style in runs[j][1]) == styled:
            j += 1
        group = runs[i:j]
        if not styled:
            nodes.extend(_irc_nodes(group, rest))
        elif style is Code:
            nodes.append(Code(content="".join(text for text, _ in group)))
        else:
            inner = _irc_nodes(group, rest)
            nodes.append(style(child=inner[0] if len(inner) == 1 else Span(children=inner)))
        i = j
    return nodes


def _parse_irc(text: str) -> Document:
    """IRC text with its formatting codes turned into nodes."""
    runs: list[tuple[str, frozenset]] = []
    active: frozenset = frozenset()
    current = ""
    for char in _IRC_COLOR.sub("", text):
        if char in _IRC_STYLES or char == "\x0f":
            if current:
                runs.append((current, active))
                current = ""
            active = frozenset() if char == "\x0f" else active ^ {_IRC_STYLES[char]}
        else:
            current += char
    if current:
        runs.append((current, active))
    return Document(children=_irc_nodes(runs, _IRC_ORDER))


def parse_markup(text: str, format: FORMAT) -> Document:
    """Parse ``text`` written in a backend's native ``format`` into a Document.

    Mentions, channel references, custom emoji, and spoilers become their own
    nodes. Markup a parser does not understand is kept as text.

    Args:
        text: The message text in ``format``.
        format: The markup ``text`` is written in.

    Returns:
        Document containing the parsed TextNode tree.
    """
    fmt = Format(format) if isinstance(format, str) else format
    if fmt == Format.MARKDOWN:
        return _parse_with(_zulip_md, text)
    if fmt == Format.DISCORD_MARKDOWN:
        return _parse_with(_discord_md, text)
    if fmt == Format.SLACK_MARKDOWN:
        return parse_slack(text)
    if fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML):
        # parse_html uses this module's table node, so it is imported here
        from .parse_html import parse_html

        return parse_html(text, fmt)
    return _parse_irc(text)


def _fix_symphony_nesting(html: str) -> str:
    """Fix Symphony MessageML nesting violations.

    Symphony forbids <code> inside <b>, <i>, and <h1>-<h6> tags.
    Post-processes rendered output to strip <code> wrappers when nested.
    """

    def _strip_nested_code(m: re.Match) -> str:
        tag = m.group(1)
        inner = m.group(2)
        cleaned = re.sub(r"<code>(.*?)</code>", r"\1", inner)
        return f"<{tag}>{cleaned}</{tag}>"

    html = re.sub(r"<(b)>((?:(?!</b>).)*?<code>.*?</code>(?:(?!</b>).)*?)</b>", _strip_nested_code, html)
    html = re.sub(r"<(i)>((?:(?!</i>).)*?<code>.*?</code>(?:(?!</i>).)*?)</i>", _strip_nested_code, html)
    # Headings: <h1> through <h6>
    for level in range(1, 7):
        tag = f"h{level}"
        html = re.sub(
            rf"<({tag})>((?:(?!</{tag}>).)*?<code>.*?</code>(?:(?!</{tag}>).)*?)</{tag}>",
            _strip_nested_code,
            html,
        )
    return html


def convert_format(text: str, from_format: FORMAT, to_format: FORMAT) -> str:
    """Convert text from one format to another.

    Currently supports converting FROM markdown to any target format.

    Args:
        text: The source text.
        from_format: The format of the input text.
        to_format: The desired output format.

    Returns:
        str: The converted text.

    Raises:
        ValueError: If conversion from the specified format is not supported.
    """
    from_fmt = Format(from_format) if isinstance(from_format, str) else from_format
    to_fmt = Format(to_format) if isinstance(to_format, str) else to_format

    if from_fmt == to_fmt:
        return text

    if from_fmt != Format.MARKDOWN:
        raise ValueError(f"Conversion from {from_fmt.value} is not supported; only MARKDOWN is supported as source format.")

    doc = parse_markdown(text)
    rendered = doc.render(to_fmt)

    # Apply format-specific post-processing
    if to_fmt == Format.SYMPHONY_MESSAGEML:
        rendered = _fix_symphony_nesting(rendered)

    return rendered
