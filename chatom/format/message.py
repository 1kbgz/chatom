"""Message formatting and conversion utilities.

This module provides utilities for building and converting messages
between different chat platform formats.
"""

from typing import TYPE_CHECKING, Any

from pydantic import Field

from chatom.base import BaseModel

from .attachment import FormattedAttachment, FormattedImage
from .components import ActionRow, Button, ButtonStyle, ComponentContainer, SelectOption
from .embed import FormattedEmbed
from .table import Table
from .text import (
    Bold,
    Callout,
    CalloutKind,
    ChannelMention,
    Code,
    CodeBlock,
    Heading,
    Italic,
    LineBreak,
    Link,
    ListItem,
    OrderedList,
    Paragraph,
    Quote,
    Raw,
    Strikethrough,
    Text,
    TextNode,
    UnorderedList,
    UserMention,
    render_nodes,
)
from .variant import FORMAT, Format

if TYPE_CHECKING:
    from chatom.base import Channel, User
    from chatom.base.embed import Embed

__all__ = (
    "BACKEND_FORMAT_MAP",
    "FormattedMessage",
    "MessageBuilder",
    "format_message",
    "get_format_for_backend",
    "render_message",
)


# Mapping of backends to their preferred format
# This is kept for backwards compatibility; the BackendRegistry
# now provides the authoritative source via entry points.
BACKEND_FORMAT_MAP = {
    "discord": Format.DISCORD_MARKDOWN,
    "irc": Format.PLAINTEXT,
    "matrix": Format.HTML,
    "slack": Format.SLACK_MARKDOWN,
    "symphony": Format.SYMPHONY_MESSAGEML,
    "telegram": Format.TELEGRAM_HTML,
    "zulip": Format.MARKDOWN,
}


def get_format_for_backend(backend: str) -> Format:
    """Get the preferred format for a backend.

    This function first checks the BackendRegistry for registered
    backends, then falls back to the BACKEND_FORMAT_MAP for
    backwards compatibility.

    Args:
        backend: The backend identifier.

    Returns:
        The preferred format for that backend.
    """
    # Try the registry first (which includes entry points)
    try:
        from chatom.backend import BackendRegistry

        return BackendRegistry.get_format(backend)
    except (ImportError, KeyError):
        pass

    # Fall back to the static map
    return BACKEND_FORMAT_MAP.get(backend.lower(), Format.MARKDOWN)


class FormattedMessage(BaseModel):
    """A message with formatted content that can be rendered to different formats.

    This is the main class for building rich messages that can be converted
    to platform-specific formats.

    Attributes:
        content: List of content nodes (text, tables, images, etc.).
        attachments: File attachments.
        metadata: Additional platform-specific metadata.
    """

    content: list[TextNode | Table | FormattedImage | FormattedAttachment | FormattedEmbed] = Field(
        default_factory=list,
        description="Content nodes.",
    )
    attachments: list[FormattedAttachment] = Field(
        default_factory=list,
        description="File attachments.",
    )
    embeds: list[FormattedEmbed] = Field(
        default_factory=list,
        description="Rich embeds (rendered natively on supported backends).",
    )
    components: ComponentContainer | None = Field(
        default=None,
        description="Interactive components (buttons, menus, etc.).",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Platform-specific metadata.",
    )

    def render(self, format: FORMAT = Format.MARKDOWN) -> str:
        """Render the message to the specified format.

        Args:
            format: The output format.

        Returns:
            str: The rendered message.
        """
        return render_nodes(self.content, format)

    def render_for(self, backend: str) -> str:
        """Render the message for a specific backend.

        Uses the backend's preferred format automatically.

        Args:
            backend: The backend identifier (e.g., 'slack', 'discord').

        Returns:
            str: The rendered message in the backend's format.

        Example:
            >>> msg = FormattedMessage().add_bold("Hello")
            >>> msg.render_for("slack")
            '*Hello*'
            >>> msg.render_for("discord")
            '**Hello**'
        """
        format = get_format_for_backend(backend)
        return self.render(format)

    def append(self, item: TextNode | Table | FormattedImage | FormattedAttachment | str) -> "FormattedMessage":
        """Append content to the message.

        Args:
            item: The content to append.

        Returns:
            Self for method chaining.
        """
        if isinstance(item, str):
            item = Text(content=item)
        self.content.append(item)
        return self

    def add_text(self, text: str) -> "FormattedMessage":
        """Add plain text."""
        return self.append(Text(content=text))

    def add_bold(self, text: str) -> "FormattedMessage":
        """Add bold text."""
        return self.append(Bold(child=Text(content=text)))

    def add_italic(self, text: str) -> "FormattedMessage":
        """Add italic text."""
        return self.append(Italic(child=Text(content=text)))

    def add_code(self, code: str) -> "FormattedMessage":
        """Add inline code."""
        return self.append(Code(content=code))

    def add_code_block(self, code: str, language: str = "") -> "FormattedMessage":
        """Add a code block."""
        return self.append(CodeBlock(content=code, language=language))

    def add_link(self, text: str, url: str) -> "FormattedMessage":
        """Add a hyperlink."""
        return self.append(Link(text=text, url=url))

    def add_line_break(self) -> "FormattedMessage":
        """Add a line break."""
        return self.append(LineBreak())

    def add_table(self, table: Table) -> "FormattedMessage":
        """Add a table."""
        return self.append(table)

    def add_image(self, url: str, alt_text: str = "", title: str = "") -> "FormattedMessage":
        """Add an image."""
        return self.append(FormattedImage(url=url, alt_text=alt_text, title=title))

    def add_mention(self, user_id: str, display_name: str = "") -> "FormattedMessage":
        """Add a user mention.

        Args:
            user_id: Platform-specific user ID.
            display_name: Fallback display name (used for plain text rendering).

        Returns:
            Self for method chaining.
        """
        return self.append(UserMention(user_id=user_id, display_name=display_name))

    def mention(self, user: "User") -> "FormattedMessage":
        """Add a user mention from a User object.

        This is a convenience method that extracts the user's ID and display name
        automatically. The mention will render correctly for each backend format.

        Args:
            user: The User object to mention.

        Returns:
            Self for method chaining.

        Example:
            >>> from chatom import User
            >>> user = User(id="U123", name="Alice")
            >>> msg = FormattedMessage().mention(user).add_text(" check this!")
            >>> msg.render_for("slack")   # '<@U123> check this!'
            >>> msg.render_for("discord") # '<@U123> check this!'
        """
        from chatom.base import User as BaseUser

        if isinstance(user, BaseUser):
            return self.append(
                UserMention(
                    user_id=user.id,
                    display_name=user.display_name,
                )
            )
        # Fallback for string user IDs
        return self.append(UserMention(user_id=str(user), display_name=""))

    def channel_mention(self, channel: "Channel") -> "FormattedMessage":
        """Add a channel mention from a Channel object.

        This is a convenience method that extracts the channel's ID and name
        automatically. The mention will render correctly for each backend format.

        Args:
            channel: The Channel object to mention.

        Returns:
            Self for method chaining.

        Example:
            >>> from chatom import Channel
            >>> channel = Channel(id="C123", name="general")
            >>> msg = FormattedMessage().add_text("Join ").channel_mention(channel)
            >>> msg.render_for("slack")   # 'Join <#C123>'
            >>> msg.render_for("discord") # 'Join <#C123>'
        """
        from chatom.base import Channel as BaseChannel

        if isinstance(channel, BaseChannel):
            return self.append(
                ChannelMention(
                    channel_id=channel.id,
                    display_name=channel.name,
                )
            )
        # Fallback for string channel IDs
        return self.append(ChannelMention(channel_id=str(channel), display_name=""))

    def add_raw(self, content: str) -> "FormattedMessage":
        """Add raw content that will not be escaped.

        Use this for platform-specific markup that should be inserted as-is,
        such as Symphony hashtags (<hash tag="..."/>), cashtags (<cash tag="..."/>),
        or mentions (<mention uid="..."/>).

        Args:
            content: The raw content to insert (will not be escaped).

        Returns:
            Self for method chaining.

        Example:
            >>> msg = FormattedMessage()
            >>> msg.add_text("Check out ").add_raw('<hash tag="chatom"/>').add_text("!")
        """
        return self.append(Raw(content=content))

    # Interactive Component Methods

    def add_button(
        self,
        label: str,
        action_id: str = "",
        style: ButtonStyle = ButtonStyle.PRIMARY,
        url: str | None = None,
        value: str | None = None,
    ) -> "FormattedMessage":
        """Add an interactive button to the message.

        Creates a component container if needed and adds a button.

        Args:
            label: Button text.
            action_id: Unique identifier for button callback.
            style: Visual style (PRIMARY, SECONDARY, SUCCESS, DANGER, LINK).
            url: URL to open (for LINK style buttons).
            value: Value sent with callback.

        Returns:
            Self for method chaining.

        Example:
            >>> msg = FormattedMessage()
            >>> msg.add_text("Click here: ").add_button("Submit", action_id="submit_form")
        """
        components = self.components
        if components is None:
            components = ComponentContainer()
            self.components = components

        components.add_button(label, action_id, style, url)
        if value and components.rows:
            # Set value on the last button
            last_row = components.rows[-1]
            if last_row.components:
                last_button = last_row.components[-1]
                if isinstance(last_button, Button):
                    last_button.value = value
        return self

    def add_select(
        self,
        action_id: str,
        options: list[SelectOption],
        placeholder: str = "Select an option",
    ) -> "FormattedMessage":
        """Add a select menu to the message.

        Args:
            action_id: Unique identifier for select callback.
            options: List of SelectOption objects.
            placeholder: Placeholder text.

        Returns:
            Self for method chaining.

        Example:
            >>> options = [
            ...     SelectOption(label="Option A", value="a"),
            ...     SelectOption(label="Option B", value="b"),
            ... ]
            >>> msg = FormattedMessage()
            >>> msg.add_text("Choose:").add_select("my_select", options)
        """
        components = self.components
        if components is None:
            components = ComponentContainer()
            self.components = components

        components.add_select(action_id, options, placeholder)
        return self

    def add_action_row(self) -> ActionRow:
        """Add a new action row for components.

        Returns the ActionRow for direct component addition.

        Returns:
            The new ActionRow.

        Example:
            >>> msg = FormattedMessage()
            >>> row = msg.add_action_row()
            >>> row.add_button("Yes", "yes").add_button("No", "no")
        """
        components = self.components
        if components is None:
            components = ComponentContainer()
            self.components = components

        return components.add_row()

    def add_embed(
        self,
        embed: "Embed | None" = None,
        *,
        title: str = "",
        description: str = "",
        color: int | None = None,
        url: str = "",
        inline: bool = False,
    ) -> "FormattedMessage":
        """Add a rich embed to the message.

        You can pass an existing ``Embed`` instance, or provide keyword
        arguments to create one.

        Args:
            embed: An existing Embed to wrap.
            title: Embed title (used when *embed* is None).
            description: Embed description.
            color: Sidebar colour as a hex integer.
            url: URL the title links to.
            inline: If True the embed is also appended to ``content``
                so it appears inline in the text fallback.

        Returns:
            Self for method chaining.
        """
        if embed is None:
            from chatom.base.embed import Embed as BaseEmbed

            embed = BaseEmbed(title=title, description=description, color=color, url=url)
        fe = FormattedEmbed(embed=embed)
        self.embeds.append(fe)
        if inline:
            self.content.append(fe)
        return self

    def get_embeds(self, format: FORMAT = Format.MARKDOWN) -> list[dict[str, Any]]:
        """Get structured embed payloads for the specified format.

        Returns a list of dicts suitable for passing to the backend API.
        For formats/backends that do not support structured embeds the
        list is empty — use ``render()`` for the text fallback.

        Args:
            format: The target output format.

        Returns:
            List of backend-specific embed dicts.
        """
        fmt = Format(format) if isinstance(format, str) else format
        result: list[dict[str, Any]] = []
        for fe in self.embeds:
            if fmt == Format.DISCORD_MARKDOWN:
                result.append(fe.to_discord_dict())
            elif fmt == Format.SLACK_MARKDOWN:
                result.append(fe.to_slack_attachment())
            elif fmt == Format.SYMPHONY_MESSAGEML:
                result.append({"messageml": fe.to_symphony_messageml()})
            elif fmt in (Format.HTML, Format.TELEGRAM_HTML):
                result.append({"html": fe.to_telegram_html()})
        return result

    def get_embeds_for(self, backend: str) -> list[dict[str, Any]]:
        """Get structured embed payloads for a specific backend.

        Args:
            backend: Backend identifier (e.g. 'discord', 'slack').

        Returns:
            List of backend-specific embed dicts.
        """
        fmt = get_format_for_backend(backend)
        return self.get_embeds(fmt)

    def get_components(self, format: FORMAT = Format.MARKDOWN) -> list[dict[str, Any]]:
        """Get rendered components for the specified format.

        Args:
            format: The output format.

        Returns:
            List of component dicts for the platform API.
        """
        if self.components is None:
            return []
        return self.components.render(format)


class MessageBuilder:
    """Builder for constructing formatted messages fluently.

    Example:
        >>> msg = (
        ...     MessageBuilder()
        ...     .text("Hello, ")
        ...     .bold("world")
        ...     .text("!")
        ...     .build()
        ... )
        >>> msg.render(Format.MARKDOWN)
        'Hello, **world**!'
    """

    def __init__(self):
        self._content: list[TextNode | Table | FormattedImage | FormattedAttachment | FormattedEmbed] = []
        self._attachments: list[FormattedAttachment] = []
        self._embeds: list[FormattedEmbed] = []
        self._metadata: dict[str, Any] = {}

    def text(self, content: str) -> "MessageBuilder":
        """Add plain text."""
        self._content.append(Text(content=content))
        return self

    def bold(self, content: str) -> "MessageBuilder":
        """Add bold text."""
        self._content.append(Bold(child=Text(content=content)))
        return self

    def italic(self, content: str) -> "MessageBuilder":
        """Add italic text."""
        self._content.append(Italic(child=Text(content=content)))
        return self

    def strikethrough(self, content: str) -> "MessageBuilder":
        """Add strikethrough text."""
        self._content.append(Strikethrough(child=Text(content=content)))
        return self

    def code(self, content: str) -> "MessageBuilder":
        """Add inline code."""
        self._content.append(Code(content=content))
        return self

    def code_block(self, content: str, language: str = "") -> "MessageBuilder":
        """Add a code block."""
        self._content.append(CodeBlock(content=content, language=language))
        return self

    def link(self, text: str, url: str, title: str = "") -> "MessageBuilder":
        """Add a link."""
        self._content.append(Link(text=text, url=url, title=title))
        return self

    def quote(self, content: str) -> "MessageBuilder":
        """Add a block quote."""
        self._content.append(Quote(child=Text(content=content)))
        return self

    def callout(
        self,
        content: str,
        kind: CalloutKind = CalloutKind.NOTE,
        title: str | None = None,
        emoji: str | None = None,
        accent: str = "",
    ) -> "MessageBuilder":
        """Add a note, tip, important point, warning or caution."""
        self._content.append(Callout(child=Text(content=content), kind=kind, title=title, emoji=emoji, accent=accent))
        return self

    def heading(self, content: str, level: int = 1) -> "MessageBuilder":
        """Add a heading."""
        self._content.append(Heading(child=Text(content=content), level=level))
        return self

    def line_break(self) -> "MessageBuilder":
        """Add a line break."""
        self._content.append(LineBreak())
        return self

    def paragraph(self, content: str) -> "MessageBuilder":
        """Add a paragraph."""
        self._content.append(Paragraph(children=[Text(content=content)]))
        return self

    def bullet_list(self, items: list[str]) -> "MessageBuilder":
        """Add a bullet list."""
        list_items = [ListItem(child=Text(content=item)) for item in items]
        self._content.append(UnorderedList(items=list_items))
        return self

    def numbered_list(self, items: list[str], start: int = 1) -> "MessageBuilder":
        """Add a numbered list."""
        list_items = [ListItem(child=Text(content=item)) for item in items]
        self._content.append(OrderedList(items=list_items, start=start))
        return self

    def table(
        self,
        data: list[list[Any]],
        headers: list[str] | None = None,
        caption: str = "",
    ) -> "MessageBuilder":
        """Add a table from data."""
        self._content.append(Table.from_data(data, headers=headers, caption=caption))
        return self

    def table_from_dicts(
        self,
        data: list[dict],
        columns: list[str] | None = None,
        caption: str = "",
    ) -> "MessageBuilder":
        """Add a table from a list of dictionaries."""
        self._content.append(Table.from_dict_list(data, columns=columns, caption=caption))
        return self

    def image(self, url: str, alt_text: str = "", title: str = "") -> "MessageBuilder":
        """Add an image."""
        self._content.append(FormattedImage(url=url, alt_text=alt_text, title=title))
        return self

    def attachment(self, filename: str, url: str, content_type: str = "") -> "MessageBuilder":
        """Add an attachment."""
        att = FormattedAttachment(filename=filename, url=url, content_type=content_type)
        self._attachments.append(att)
        return self

    def node(self, node: TextNode) -> "MessageBuilder":
        """Add a custom text node."""
        self._content.append(node)
        return self

    def embed(self, embed: "Embed") -> "MessageBuilder":
        """Add a rich embed."""
        self._embeds.append(FormattedEmbed(embed=embed))
        return self

    def metadata(self, key: str, value: Any) -> "MessageBuilder":
        """Add metadata."""
        self._metadata[key] = value
        return self

    def build(self) -> FormattedMessage:
        """Build the formatted message.

        Returns:
            FormattedMessage: The constructed message.
        """
        return FormattedMessage(
            content=self._content.copy(),
            attachments=self._attachments.copy(),
            embeds=self._embeds.copy(),
            metadata=self._metadata.copy(),
        )


def render_message(message: FormattedMessage, format: FORMAT = Format.MARKDOWN) -> str:
    """Render a formatted message to a specific format.

    Args:
        message: The message to render.
        format: The output format.

    Returns:
        str: The rendered message content.
    """
    return message.render(format)


def format_message(
    content: str,
    format: FORMAT = Format.PLAINTEXT,
    *,
    escape_html: bool = True,
    escape_symphony: bool = True,
) -> str:
    """Format a plain text message for a specific platform.

    This is a simple utility for converting plain text to a format-safe string.
    For rich formatting, use MessageBuilder instead.

    Args:
        content: The plain text content.
        format: The target format.
        escape_html: Whether to escape HTML characters.
        escape_symphony: Whether to apply Symphony-specific escaping.

    Returns:
        str: The formatted message.
    """
    fmt = Format(format) if isinstance(format, str) else format

    if fmt == Format.PLAINTEXT:
        return content

    text = content

    if fmt in (Format.HTML, Format.TELEGRAM_HTML, Format.SYMPHONY_MESSAGEML) and escape_html:
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    if fmt == Format.SYMPHONY_MESSAGEML and escape_symphony:
        text = text.replace("${", "&#36;{").replace("#{", "&#35;{")

    return text
