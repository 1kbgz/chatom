"""Text formatting nodes for chatom.

This module provides a composable system for building formatted text
that can be rendered to different output formats (Markdown, HTML, etc.).
"""

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any, ClassVar, Union

from pydantic import Field

from chatom.base import BaseModel

from .variant import FORMAT, Format

__all__ = (
    "Bold",
    "ChannelMention",
    "Code",
    "CodeBlock",
    "Document",
    "Emoji",
    "Heading",
    "HorizontalRule",
    "Italic",
    "LineBreak",
    "Link",
    "ListItem",
    "OrderedList",
    "Paragraph",
    "Quote",
    "Raw",
    "Span",
    "Spoiler",
    "Strikethrough",
    "Text",
    "TextNode",
    "Underline",
    "UnorderedList",
    "UserMention",
)


def render_nodes(nodes: Iterable[Any], format: FORMAT = Format.MARKDOWN) -> str:
    """Render ``nodes`` in order, starting each block node on its own line.

    HTML and MessageML separate blocks with their own tags. Text formats need
    a line break between a block and the content beside it, or a heading,
    list, code fence, or table runs into the preceding text. A block whose
    ``spaced_formats`` includes the format gets a blank line on each side.
    """
    fmt = Format(format) if isinstance(format, str) else format
    separate = fmt not in (Format.HTML, Format.SYMPHONY_MESSAGEML)
    rendered = ""
    previous: Any = None
    for node in nodes:
        part = node.render(format) if hasattr(node, "render") else str(node)
        if not part:
            continue
        if separate and rendered and (getattr(node, "block", False) or getattr(previous, "block", False)):
            spaced = fmt in getattr(node, "spaced_formats", ()) or fmt in getattr(previous, "spaced_formats", ())
            existing = len(rendered) - len(rendered.rstrip("\n")) + len(part) - len(part.lstrip("\n"))
            rendered += "\n" * max((2 if spaced else 1) - existing, 0)
        rendered += part
        previous = node
    return rendered


def _emphasize(content: str, opener: str, closer: str | None = None) -> str:
    """Wrap ``content`` in ``opener`` and ``closer``, keeping edge whitespace outside them.

    Markdown and Slack do not treat ``**x **`` or ``* x*`` as emphasis, and
    Symphony returns ``<b>x </b>`` as Markdown, so whitespace inside the
    markers would show them literally.
    """
    stripped = content.strip()
    if not stripped:
        return content
    lead = content[: len(content) - len(content.lstrip())]
    trail = content[len(content.rstrip()) :]
    return f"{lead}{opener}{stripped}{opener if closer is None else closer}{trail}"


def _list_item(marker: str, content: str) -> str:
    """Return one list item, indenting its later lines under the marker so a nested list or wrapped line stays in the item."""
    first, *rest = content.split("\n")
    indent = " " * len(marker)
    return "\n".join([marker + first, *(indent + line if line else line for line in rest)])


class TextNode(BaseModel, ABC):
    """Base class for all text formatting nodes.

    TextNodes represent semantic text content that can be rendered
    to different output formats. They form a tree structure allowing
    complex nested formatting.

    Attributes:
        block: Whether the node is a block, such as a heading, list, or code
            block, that must start on its own line in text formats.
        spaced_formats: Formats in which the block also needs a blank line
            before and after it.
    """

    block: ClassVar[bool] = False
    spaced_formats: ClassVar[frozenset[Format]] = frozenset()

    @abstractmethod
    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        """Render this node to the specified format.

        Args:
            format: The output format to render to.

        Returns:
            str: The rendered string.
        """
        ...

    def __str__(self) -> str:
        """Return plaintext representation."""
        return self.render(Format.PLAINTEXT)

    def __add__(self, other: Union["TextNode", str]) -> "Span":
        """Concatenate nodes with + operator."""
        if isinstance(other, str):
            other = Text(content=other)
        return Span(children=[self, other])


def _escape_slack(text: str) -> str:
    """Escape the three characters Slack's mrkdwn treats as markup: &, <, and >."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


@cache
def _symphony_emoji() -> tuple[re.Pattern[str], dict[str, str]]:
    """Return a pattern matching each emoji Symphony knows, and its shortcode for each.

    The table is messageml-utils' own, so every shortcode is one Symphony
    accepts in ``<emoji>`` and renders. It is a Java properties file, which is Latin-1.
    """
    shortcodes: dict[str, str] = {}
    for line in Path(__file__).with_name("symphony_emoji.properties").read_text(encoding="latin-1").splitlines():
        name, _, codes = line.partition("=")
        name = name.strip()
        # Symphony rejects a shortcode with any other character.
        if re.fullmatch(r"[A-Za-z0-9_+-]+", name):
            shortcodes.setdefault("".join(chr(int(code, 16)) for code in codes.split(",")), name)
    return re.compile("|".join(map(re.escape, sorted(shortcodes, key=len, reverse=True)))), shortcodes


def _symphony_emoji_tags(text: str) -> str:
    """Replace each emoji in ``text`` with a Symphony ``<emoji>``, which Symphony shows as an emoji rather than as text."""
    if text.isascii():
        return text
    pattern, shortcodes = _symphony_emoji()
    return pattern.sub(lambda match: f'<emoji shortcode="{shortcodes[match[0]]}"/>', text)


class Text(TextNode):
    """Plain text content.

    Attributes:
        content: The text content.
    """

    content: str = Field(
        default="",
        description="The text content.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        """Render plain text, escaping special characters as needed."""
        text = self.content
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML, Format.SLACK_MARKDOWN):
            text = _escape_slack(text)
        if fmt == Format.SYMPHONY_MESSAGEML:
            # Symphony treats ${ and #{ as template expressions.
            text = text.replace("${", "&#36;{").replace("#{", "&#35;{")
            text = _symphony_emoji_tags(text)

        return text


class Raw(TextNode):
    """Raw content that is not escaped.

    Use this for inserting platform-specific markup that should not be
    escaped, such as Symphony hashtags, cashtags, or mentions.

    Attributes:
        content: The raw content (will be inserted as-is).
    """

    content: str = Field(
        default="",
        description="The raw content (not escaped).",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        """Render raw content without any escaping."""
        return self.content


class Bold(TextNode):
    """Bold formatted text.

    Attributes:
        child: The content to make bold.
    """

    child: "TextNode" = Field(description="The content to make bold.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return _emphasize(content, "**")
        elif fmt == Format.SLACK_MARKDOWN:
            return _emphasize(content, "*")
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML):
            return _emphasize(content, "<b>", "</b>")
        return content


class Italic(TextNode):
    """Italic formatted text.

    Attributes:
        child: The content to italicize.
    """

    child: "TextNode" = Field(description="The content to italicize.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return _emphasize(content, "*")
        elif fmt == Format.SLACK_MARKDOWN:
            return _emphasize(content, "_")
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML):
            return _emphasize(content, "<i>", "</i>")
        return content


class Strikethrough(TextNode):
    """Strikethrough formatted text.

    Attributes:
        child: The content to strike through.
    """

    child: "TextNode" = Field(description="The content to strike through.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return _emphasize(content, "~~")
        elif fmt == Format.SLACK_MARKDOWN:
            return _emphasize(content, "~")
        elif fmt == Format.SYMPHONY_MESSAGEML:
            # Symphony does not support <s>; render with dash decoration
            return _emphasize(content, "-")
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML):
            return _emphasize(content, "<s>", "</s>")
        return content


class Underline(TextNode):
    """Underlined text.

    Note: Not all formats support underline.

    Attributes:
        child: The content to underline.
    """

    child: "TextNode" = Field(description="The content to underline.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.DISCORD_MARKDOWN:
            return _emphasize(content, "__")
        elif fmt == Format.SYMPHONY_MESSAGEML:
            # Symphony does not support <u>; render content as-is
            return content
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML):
            return _emphasize(content, "<u>", "</u>")
        # Most formats don't support underline
        return content


class Spoiler(TextNode):
    """Text hidden until the reader reveals it.

    Attributes:
        child: The hidden content.
    """

    child: "TextNode" = Field(description="The hidden content.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.DISCORD_MARKDOWN:
            return _emphasize(content, "||")
        elif fmt == Format.TELEGRAM_HTML:
            return _emphasize(content, "<tg-spoiler>", "</tg-spoiler>")
        # Other formats have no spoiler markup
        return content


class Code(TextNode):
    """Inline code.

    Attributes:
        content: The code content.
    """

    content: str = Field(description="The code content.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.SLACK_MARKDOWN:
            return f"`{_escape_slack(self.content)}`"
        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return f"`{self.content}`"
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML):
            escaped = self.content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            return f"<code>{escaped}</code>"
        return self.content


class CodeBlock(TextNode):
    """Code block with optional language specification.

    Attributes:
        content: The code content.
        language: The programming language for syntax highlighting.
    """

    block: ClassVar[bool] = True

    content: str = Field(description="The code content.")
    language: str = Field(default="", description="Programming language for syntax highlighting.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.SLACK_MARKDOWN:
            return f"```{self.language}\n{_escape_slack(self.content)}\n```"
        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return f"```{self.language}\n{self.content}\n```"
        elif fmt == Format.SYMPHONY_MESSAGEML:
            # Symphony MessageML doesn't allow <code> inside <pre>
            escaped = self.content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            return f"<pre>{escaped}</pre>"
        elif fmt == Format.TELEGRAM_HTML:
            escaped = self.content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            lang_attr = f' class="language-{self.language}"' if self.language else ""
            return f"<pre><code{lang_attr}>{escaped}</code></pre>" if lang_attr else f"<pre>{escaped}</pre>"
        elif fmt == Format.HTML:
            escaped = self.content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            lang_attr = f' class="language-{self.language}"' if self.language else ""
            return f"<pre><code{lang_attr}>{escaped}</code></pre>"
        return self.content


class Link(TextNode):
    """Hyperlink.

    Attributes:
        text: The link text.
        url: The URL to link to.
        title: Optional title attribute.
    """

    text: str = Field(description="The link text.")
    url: str = Field(description="The URL to link to.")
    title: str = Field(default="", description="Optional title attribute.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            if self.title:
                return f'[{self.text}]({self.url} "{self.title}")'
            return f"[{self.text}]({self.url})"
        elif fmt == Format.SLACK_MARKDOWN:
            return f"<{self.url}|{_escape_slack(self.text)}>"
        elif fmt == Format.TELEGRAM_HTML:
            return f'<a href="{self.url}">{self.text}</a>'
        elif fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            title_attr = f' title="{self.title}"' if self.title else ""
            return f'<a href="{self.url}"{title_attr}>{self.text}</a>'
        elif fmt == Format.PLAINTEXT:
            return f"{self.text} ({self.url})"
        return self.text


class Quote(TextNode):
    """Block quote.

    Attributes:
        child: The quoted content.
    """

    block: ClassVar[bool] = True
    # Markdown continues a quote onto the next line unless a blank line ends it.
    spaced_formats: ClassVar[frozenset[Format]] = frozenset({Format.MARKDOWN})

    child: "TextNode" = Field(description="The quoted content.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN):
            # Prefix each line with >; a trailing newline would add an empty quoted line.
            lines = content.rstrip("\n").split("\n")
            return "\n".join(f"> {line}" if line else ">" for line in lines)
        elif fmt == Format.SYMPHONY_MESSAGEML:
            # Symphony does not support <blockquote>; render with visual quote prefix
            if "<p>" in content:
                return content.replace("<p>", "<p>\u258e ")
            return f"<p>\u258e {content}</p>"
        elif fmt in (Format.HTML, Format.TELEGRAM_HTML):
            return f"<blockquote>{content}</blockquote>"
        return content


class Paragraph(TextNode):
    """Paragraph of text.

    Attributes:
        children: The content nodes within the paragraph.
    """

    block: ClassVar[bool] = True

    children: list["TextNode"] = Field(
        default_factory=list,
        description="Content nodes within the paragraph.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = render_nodes(self.children, format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.TELEGRAM_HTML:
            return content + "\n"
        if fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            return f"<p>{content}</p>"
        return content + "\n"


class LineBreak(TextNode):
    """Line break."""

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.TELEGRAM_HTML:
            return "\n"
        if fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            return "<br/>"
        return "\n"


class HorizontalRule(TextNode):
    """Horizontal rule/divider."""

    block: ClassVar[bool] = True

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN) or fmt == Format.SLACK_MARKDOWN or fmt == Format.TELEGRAM_HTML:
            return "\n---\n"
        elif fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            return "<hr/>"
        return "\n" + "-" * 40 + "\n"


class ListItem(TextNode):
    """List item.

    Attributes:
        child: The item content.
    """

    child: "TextNode" = Field(description="The item content.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        return self.child.render(format)


class UnorderedList(TextNode):
    """Unordered (bulleted) list.

    Attributes:
        items: List items.
    """

    block: ClassVar[bool] = True
    # Markdown continues the last item onto the next line unless a blank line ends the list.
    spaced_formats: ClassVar[frozenset[Format]] = frozenset({Format.MARKDOWN})

    items: list[ListItem] = Field(
        default_factory=list,
        description="List items.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN) or fmt == Format.TELEGRAM_HTML:
            return "\n".join(_list_item("- ", item.render(format)) for item in self.items)
        elif fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            items_html = "".join(f"<li>{item.render(format)}</li>" for item in self.items)
            return f"<ul>{items_html}</ul>"
        else:
            return "\n".join(_list_item("• ", item.render(format)) for item in self.items)


class OrderedList(TextNode):
    """Ordered (numbered) list.

    Attributes:
        items: List items.
        start: Starting number.
    """

    block: ClassVar[bool] = True
    spaced_formats: ClassVar[frozenset[Format]] = frozenset({Format.MARKDOWN})

    items: list[ListItem] = Field(
        default_factory=list,
        description="List items.",
    )
    start: int = Field(default=1, description="Starting number.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            items_html = "".join(f"<li>{item.render(format)}</li>" for item in self.items)
            start_attr = f' start="{self.start}"' if self.start != 1 else ""
            return f"<ol{start_attr}>{items_html}</ol>"
        return "\n".join(_list_item(f"{i + self.start}. ", item.render(format)) for i, item in enumerate(self.items))


class Heading(TextNode):
    """Heading.

    Attributes:
        child: The heading content.
        level: Heading level (1-6).
    """

    block: ClassVar[bool] = True

    child: "TextNode" = Field(description="The heading content.")
    level: int = Field(default=1, ge=1, le=6, description="Heading level (1-6).")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        content = self.child.render(format)
        fmt = Format(format) if isinstance(format, str) else format

        if fmt in (Format.MARKDOWN, Format.DISCORD_MARKDOWN):
            return f"{'#' * self.level} {content}\n"
        elif fmt == Format.SLACK_MARKDOWN:
            # Slack doesn't have headings, use bold
            return f"*{content}*\n"
        elif fmt == Format.TELEGRAM_HTML:
            return f"<b>{content}</b>\n"
        elif fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            return f"<h{self.level}>{content}</h{self.level}>"
        return content.upper() + "\n"


class UserMention(TextNode):
    """User mention.

    Attributes:
        user_id: Platform-specific user ID.
        display_name: Fallback display name.
    """

    user_id: str = Field(description="Platform-specific user ID.")
    display_name: str = Field(default="", description="Fallback display name.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.DISCORD_MARKDOWN or fmt == Format.SLACK_MARKDOWN:
            return f"<@{self.user_id}>"
        elif fmt == Format.SYMPHONY_MESSAGEML:
            return f'<mention uid="{self.user_id}"/>'
        elif fmt == Format.TELEGRAM_HTML:
            return f'<a href="tg://user?id={self.user_id}">@{self.display_name or self.user_id}</a>'
        elif fmt in (Format.HTML,):
            return f'<span class="mention" data-user-id="{self.user_id}">@{self.display_name or self.user_id}</span>'
        return f"@{self.display_name or self.user_id}"


class ChannelMention(TextNode):
    """Channel mention.

    Attributes:
        channel_id: Platform-specific channel ID.
        display_name: Fallback display name.
    """

    channel_id: str = Field(description="Platform-specific channel ID.")
    display_name: str = Field(default="", description="Fallback display name.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        if fmt == Format.DISCORD_MARKDOWN or fmt == Format.SLACK_MARKDOWN:
            return f"<#{self.channel_id}>"
        label = self.display_name or self.channel_id
        # IRC channel names already start with # (or ## on libera.chat).
        tag = label if label.startswith("#") else f"#{label}"
        if fmt in (Format.HTML,):
            return f'<span class="channel-mention" data-channel-id="{self.channel_id}">{tag}</span>'
        return tag


class Emoji(TextNode):
    """Emoji.

    Attributes:
        name: Emoji name (without colons).
        unicode: Unicode representation if standard emoji.
        custom_id: Platform-specific ID for custom emoji.
    """

    name: str = Field(description="Emoji name (without colons).")
    unicode: str = Field(default="", description="Unicode representation.")
    custom_id: str = Field(default="", description="Platform-specific custom emoji ID.")

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format

        # If we have unicode, prefer that
        if self.unicode:
            return _symphony_emoji_tags(self.unicode) if fmt == Format.SYMPHONY_MESSAGEML else self.unicode

        if fmt == Format.DISCORD_MARKDOWN:
            if self.custom_id:
                return f"<:{self.name}:{self.custom_id}>"
            return f":{self.name}:"
        elif fmt == Format.SLACK_MARKDOWN or fmt == Format.TELEGRAM_HTML:
            return f":{self.name}:"
        elif fmt in (Format.HTML, Format.SYMPHONY_MESSAGEML):
            if self.unicode:
                return self.unicode
            return f'<span class="emoji" data-emoji="{self.name}">:{self.name}:</span>'
        return f":{self.name}:"


class Span(TextNode):
    """Container for multiple text nodes.

    Attributes:
        children: The child nodes.
    """

    children: list["TextNode"] = Field(
        default_factory=list,
        description="Child nodes.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        return render_nodes(self.children, format)

    def __add__(self, other: Union["TextNode", str]) -> "Span":
        if isinstance(other, str):
            other = Text(content=other)
        return Span(children=[*self.children, other])


class Document(TextNode):
    """Top-level document containing multiple nodes.

    Attributes:
        children: The document content nodes.
    """

    children: list["TextNode"] = Field(
        default_factory=list,
        description="Document content nodes.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        fmt = Format(format) if isinstance(format, str) else format
        content = render_nodes(self.children, format)

        if fmt in (Format.HTML,):
            return f"<div>{content}</div>"
        return content

    def append(self, node: "TextNode") -> "Document":
        """Append a node to the document.

        Args:
            node: The node to append.

        Returns:
            Self for method chaining.
        """
        self.children.append(node)
        return self


# Helper functions for building text nodes
def text(content: str) -> Text:
    """Create a Text node."""
    return Text(content=content)


def bold(content: str | TextNode) -> Bold:
    """Create a Bold node."""
    if isinstance(content, str):
        content = Text(content=content)
    return Bold(child=content)


def italic(content: str | TextNode) -> Italic:
    """Create an Italic node."""
    if isinstance(content, str):
        content = Text(content=content)
    return Italic(child=content)


def code(content: str) -> Code:
    """Create an inline Code node."""
    return Code(content=content)


def code_block(content: str, language: str = "") -> CodeBlock:
    """Create a CodeBlock node."""
    return CodeBlock(content=content, language=language)


def link(text: str, url: str, title: str = "") -> Link:
    """Create a Link node."""
    return Link(text=text, url=url, title=title)
