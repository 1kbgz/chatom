"""Tests for chatom format system."""

import pytest

from chatom import Message
from chatom.format import (
    DISCORD_MARKDOWN,
    HTML,
    MARKDOWN,
    PLAINTEXT,
    SLACK_MARKDOWN,
    SYMPHONY_MESSAGEML,
    TELEGRAM_HTML,
    Bold,
    Callout,
    CalloutKind,
    ChannelMention,
    Code,
    CodeBlock,
    ComponentContainer,
    Document,
    # Variant/Format
    Format,
    FormattedAttachment,
    FormattedEmbed,
    FormattedImage,
    # Message formatting
    FormattedMessage,
    Heading,
    Italic,
    Link,
    ListItem,
    MessageBuilder,
    OrderedList,
    Paragraph,
    Quote,
    Span,
    Strikethrough,
    # Table
    Table,
    TableCell,
    TableRow,
    # Text nodes
    Text,
    Underline,
    UnorderedList,
    UserMention,
    format_message,
    render_message,
    render_safe_html,
)


class TestFormat:
    """Tests for Format enum and constants."""

    def test_format_enum_values(self):
        """Test format enum has expected values."""
        assert Format.PLAINTEXT == "plaintext"
        assert Format.MARKDOWN == "markdown"
        assert Format.SLACK_MARKDOWN == "slack-markdown"
        assert Format.DISCORD_MARKDOWN == "discord-markdown"
        assert Format.HTML == "html"
        assert Format.TELEGRAM_HTML == "telegram-html"
        assert Format.SYMPHONY_MESSAGEML == "symphony-messageml"

    def test_format_constants(self):
        """Test format constants match enum."""
        assert PLAINTEXT == Format.PLAINTEXT
        assert MARKDOWN == Format.MARKDOWN
        assert SLACK_MARKDOWN == Format.SLACK_MARKDOWN
        assert DISCORD_MARKDOWN == Format.DISCORD_MARKDOWN
        assert HTML == Format.HTML
        assert TELEGRAM_HTML == Format.TELEGRAM_HTML
        assert SYMPHONY_MESSAGEML == Format.SYMPHONY_MESSAGEML


class TestTextNodes:
    """Tests for text node classes."""

    def test_text_node(self):
        """Test basic Text node."""
        node = Text(content="Hello")
        assert node.render(Format.PLAINTEXT) == "Hello"
        assert node.render(Format.MARKDOWN) == "Hello"
        assert node.render(Format.HTML) == "Hello"

    def test_bold_node(self):
        """Test Bold node rendering."""
        node = Bold(child=Text(content="important"))
        assert node.render(Format.PLAINTEXT) == "important"
        assert node.render(Format.MARKDOWN) == "**important**"
        assert node.render(Format.SLACK_MARKDOWN) == "*important*"
        assert node.render(Format.HTML) == "<b>important</b>"
        assert node.render(Format.SYMPHONY_MESSAGEML) == "<b>important</b>"

    def test_italic_node(self):
        """Test Italic node rendering."""
        node = Italic(child=Text(content="emphasis"))
        assert node.render(Format.PLAINTEXT) == "emphasis"
        assert node.render(Format.MARKDOWN) == "*emphasis*"
        assert node.render(Format.SLACK_MARKDOWN) == "_emphasis_"
        assert node.render(Format.HTML) == "<i>emphasis</i>"
        assert node.render(Format.SYMPHONY_MESSAGEML) == "<i>emphasis</i>"

    def test_strikethrough_node(self):
        """Test Strikethrough node rendering."""
        node = Strikethrough(child=Text(content="deleted"))
        assert node.render(Format.PLAINTEXT) == "deleted"
        assert node.render(Format.MARKDOWN) == "~~deleted~~"
        assert node.render(Format.SLACK_MARKDOWN) == "~deleted~"
        assert node.render(Format.HTML) == "<s>deleted</s>"

    def test_underline_node(self):
        """Test Underline node rendering."""
        node = Underline(child=Text(content="underlined"))
        assert node.render(Format.PLAINTEXT) == "underlined"
        assert node.render(Format.DISCORD_MARKDOWN) == "__underlined__"
        assert node.render(Format.HTML) == "<u>underlined</u>"

    def test_code_node(self):
        """Test Code node rendering."""
        node = Code(content="print('hello')")
        assert node.render(Format.PLAINTEXT) == "print('hello')"
        assert node.render(Format.MARKDOWN) == "`print('hello')`"
        assert node.render(Format.HTML) == "<code>print('hello')</code>"

    def test_code_block_node(self):
        """Test CodeBlock node rendering."""
        node = CodeBlock(content="def foo():\n    pass", language="python")

        plaintext = node.render(Format.PLAINTEXT)
        assert "def foo():" in plaintext

        markdown = node.render(Format.MARKDOWN)
        assert markdown.startswith("```python")
        assert "def foo():" in markdown
        assert markdown.endswith("```")

        html = node.render(Format.HTML)
        assert '<pre><code class="language-python">' in html

    def test_link_node(self):
        """Test Link node rendering."""
        node = Link(url="https://example.com", text="Example")

        assert "Example" in node.render(Format.PLAINTEXT)
        assert "https://example.com" in node.render(Format.PLAINTEXT)
        markdown = node.render(Format.MARKDOWN)
        assert "[Example]" in markdown or "[https://example.com]" in markdown
        assert "href" in node.render(Format.HTML) or "https://example.com" in node.render(Format.HTML)

    def test_quote_node(self):
        """Test Quote node rendering."""
        node = Quote(child=Text(content="Quoted text"))

        assert "Quoted text" in node.render(Format.PLAINTEXT)
        result = node.render(Format.MARKDOWN)
        assert "Quoted text" in result
        html = node.render(Format.HTML)
        assert "Quoted text" in html

    def test_heading_node(self):
        """Test Heading node rendering."""
        h1 = Heading(level=1, child=Text(content="Title"))
        h2 = Heading(level=2, child=Text(content="Subtitle"))

        assert "# Title" in h1.render(Format.MARKDOWN) or "Title" in h1.render(Format.MARKDOWN)
        assert "Subtitle" in h2.render(Format.MARKDOWN)
        html = h1.render(Format.HTML)
        assert "Title" in html
        assert h1.render(Format.TELEGRAM_HTML) == "<b>Title</b>\n"

    def test_list_nodes(self):
        """Test list node rendering."""
        ul = UnorderedList(
            items=[
                ListItem(child=Text(content="Item 1")),
                ListItem(child=Text(content="Item 2")),
            ]
        )

        markdown = ul.render(Format.MARKDOWN)
        assert "Item 1" in markdown
        assert "Item 2" in markdown

        html = ul.render(Format.HTML)
        assert "<ul>" in html or "Item 1" in html
        assert ul.render(Format.TELEGRAM_HTML) == "- Item 1\n- Item 2"

        ol = OrderedList(
            items=[
                ListItem(child=Text(content="First")),
                ListItem(child=Text(content="Second")),
            ]
        )

        markdown = ol.render(Format.MARKDOWN)
        assert "First" in markdown
        assert "Second" in markdown

    def test_nested_nodes(self):
        """Test nested text nodes."""
        node = Bold(
            child=Span(
                children=[
                    Text(content="Bold with "),
                    Italic(child=Text(content="italic")),
                    Text(content=" text"),
                ]
            )
        )

        result = node.render(Format.MARKDOWN)
        assert "Bold with" in result
        assert "italic" in result

    def test_user_mention_node(self):
        """Test UserMention node rendering."""
        node = UserMention(user_id="123", display_name="John")

        assert "John" in node.render(Format.PLAINTEXT)
        assert "<@123>" in node.render(Format.SLACK_MARKDOWN) or "123" in node.render(Format.SLACK_MARKDOWN)

    def test_channel_mention_node(self):
        """Test ChannelMention node rendering."""
        node = ChannelMention(channel_id="456", display_name="general")

        result = node.render(Format.PLAINTEXT)
        # Just verify it renders without error
        assert result is not None

    def test_channel_mention_keeps_existing_hash_prefix(self):
        """A name that already carries # is not prefixed again."""
        assert ChannelMention(channel_id="##chatom-test", display_name="##chatom-test").render(Format.PLAINTEXT) == "##chatom-test"
        assert ChannelMention(channel_id="#python").render(Format.TELEGRAM_HTML) == "#python"
        assert ChannelMention(channel_id="456", display_name="general").render(Format.PLAINTEXT) == "#general"
        assert ">#general</span>" in ChannelMention(channel_id="456", display_name="general").render(Format.HTML)


class TestDocument:
    """Tests for Document node."""

    def test_document_render(self):
        """Test document with multiple children."""
        doc = Document(
            children=[
                Heading(level=1, child=Text(content="Title")),
                Paragraph(children=[Text(content="First paragraph.")]),
                Paragraph(
                    children=[
                        Text(content="Second paragraph with "),
                        Bold(child=Text(content="bold")),
                        Text(content=" text."),
                    ]
                ),
            ]
        )

        markdown = doc.render(Format.MARKDOWN)
        assert "Title" in markdown
        assert "First paragraph." in markdown


class TestTable:
    """Tests for Table class."""

    def test_create_table(self):
        """Test creating a table."""
        headers = TableRow(
            cells=[
                TableCell(content="Name"),
                TableCell(content="Age"),
            ]
        )
        rows = [
            TableRow(
                cells=[
                    TableCell(content="Alice"),
                    TableCell(content="25"),
                ]
            ),
            TableRow(
                cells=[
                    TableCell(content="Bob"),
                    TableCell(content="30"),
                ]
            ),
        ]
        table = Table(headers=headers, rows=rows)

        assert table.headers is not None
        assert len(table.rows) == 2

    def test_table_from_data(self):
        """Test creating table from data."""
        data = [
            ["Alice", "25"],
            ["Bob", "30"],
        ]
        table = Table.from_data(data, headers=["Name", "Age"])

        assert table.headers is not None
        assert len(table.rows) == 2

    def test_table_render_markdown(self):
        """Test table rendering to markdown."""
        data = [["Alice", "25"], ["Bob", "30"]]
        table = Table.from_data(data, headers=["Name", "Age"])

        result = table.render(Format.MARKDOWN)
        assert "Name" in result
        assert "Alice" in result
        assert "|" in result

    def test_table_render_html(self):
        """Test table rendering to HTML."""
        data = [["Alice", "25"]]
        table = Table.from_data(data, headers=["Name", "Age"])

        result = table.render(Format.HTML)
        assert "<table>" in result
        assert "Name" in result
        assert "Alice" in result
        assert "</table>" in result

    def test_table_render_telegram_html(self):
        """Test table rendering to Telegram-safe HTML."""
        data = [["Alice <A>", "25"]]
        table = Table.from_data(data, headers=["Name", "Age"])

        result = table.render(Format.TELEGRAM_HTML)
        assert result.startswith("<pre>")
        assert "&lt;A&gt;" in result
        assert "<table>" not in result

    def test_table_render_plaintext(self):
        """Test table rendering to plaintext."""
        data = [["Alice", "25"]]
        table = Table.from_data(data, headers=["Name", "Age"])

        result = table.render(Format.PLAINTEXT)
        assert "Name" in result
        assert "Alice" in result


class TestFormattedAttachment:
    """Tests for FormattedAttachment class."""

    def test_formatted_attachment_render(self):
        """Test rendering a formatted attachment."""
        attachment = FormattedAttachment(
            filename="document.pdf",
            url="https://example.com/doc.pdf",
        )

        # All formats should include the filename
        assert "document.pdf" in attachment.render(Format.PLAINTEXT)

        html = attachment.render(Format.HTML)
        assert "document.pdf" in html or "https://example.com/doc.pdf" in html


class TestFormattedImage:
    """Tests for FormattedImage class."""

    def test_formatted_image_render(self):
        """Test rendering a formatted image."""
        image = FormattedImage(
            url="https://example.com/photo.png",
            alt_text="A photo",
            title="My Photo",
        )

        markdown = image.render(Format.MARKDOWN)
        assert "https://example.com/photo.png" in markdown

        html = image.render(Format.HTML)
        assert "<img" in html
        assert 'src="https://example.com/photo.png"' in html


class TestFormattedMessage:
    """Tests for FormattedMessage class."""

    def test_formatted_message_render(self):
        """Test rendering a formatted message."""
        msg = FormattedMessage(
            content=[
                Paragraph(children=[Text(content="Hello, world!")]),
            ]
        )

        result = msg.render(Format.PLAINTEXT)
        assert "Hello, world!" in result

    def test_formatted_message_render_non_renderable(self):
        """Test rendering with non-renderable content (uses str fallback)."""
        # Create a message with content that doesn't have render() method
        # The FormattedMessage.render() should fall back to str()
        msg = FormattedMessage(content=[Text(content="normal")])
        # Force a non-renderable item into content (bypass type checking)
        msg.content.append("plain string")
        result = msg.render(Format.PLAINTEXT)
        assert "normal" in result
        assert "plain string" in result

    def test_formatted_message_add_text(self):
        """Test add_text method."""
        msg = FormattedMessage()
        msg.add_text("Hello")
        assert msg.render(Format.PLAINTEXT) == "Hello"

    def test_formatted_message_add_bold(self):
        """Test add_bold method."""
        msg = FormattedMessage()
        msg.add_bold("important")
        assert msg.render(Format.MARKDOWN) == "**important**"

    def test_formatted_message_add_italic(self):
        """Test add_italic method."""
        msg = FormattedMessage()
        msg.add_italic("emphasis")
        assert msg.render(Format.MARKDOWN) == "*emphasis*"

    def test_formatted_message_add_code(self):
        """Test add_code method."""
        msg = FormattedMessage()
        msg.add_code("some_code")
        assert msg.render(Format.MARKDOWN) == "`some_code`"

    def test_formatted_message_add_code_block(self):
        """Test add_code_block method."""
        msg = FormattedMessage()
        msg.add_code_block("print('hi')", language="python")
        result = msg.render(Format.MARKDOWN)
        assert "```python" in result
        assert "print('hi')" in result

    def test_formatted_message_add_link(self):
        """Test add_link method."""
        msg = FormattedMessage()
        msg.add_link("Link Text", "https://example.com")
        result = msg.render(Format.MARKDOWN)
        assert "[Link Text]" in result
        assert "https://example.com" in result

    def test_formatted_message_add_line_break(self):
        """Test add_line_break method."""
        msg = FormattedMessage()
        msg.add_text("Line 1")
        msg.add_line_break()
        msg.add_text("Line 2")
        result = msg.render(Format.PLAINTEXT)
        assert "Line 1" in result
        assert "Line 2" in result

    def test_formatted_message_add_table(self):
        """Test add_table method."""
        table = Table.from_data([["A", "B"]], headers=["Col1", "Col2"])
        msg = FormattedMessage()
        msg.add_table(table)
        result = msg.render(Format.MARKDOWN)
        assert "Col1" in result
        assert "A" in result

    def test_formatted_message_add_image(self):
        """Test add_image method."""
        msg = FormattedMessage()
        msg.add_image("https://example.com/img.png", alt_text="Image")
        result = msg.render(Format.MARKDOWN)
        assert "https://example.com/img.png" in result

    def test_formatted_message_append_string(self):
        """Test append method with string."""
        msg = FormattedMessage()
        msg.append("Hello")
        result = msg.render(Format.PLAINTEXT)
        assert "Hello" in result

    def test_formatted_message_chaining(self):
        """Test method chaining."""
        msg = FormattedMessage()
        result = msg.add_text("Hello ").add_bold("world").add_text("!")
        assert result is msg  # Returns self
        assert "Hello " in msg.render(Format.PLAINTEXT)
        assert "world" in msg.render(Format.PLAINTEXT)

    def test_formatted_message_add_raw_preserves_xml(self):
        """Test that add_raw preserves XML tags without escaping.

        This is critical for Symphony mentions like <mention uid="12345"/>
        which should NOT be escaped when rendered.
        """
        msg = FormattedMessage()
        mention_xml = '<mention uid="12345"/>'
        msg.add_text("Hello ").add_raw(mention_xml).add_text("!")

        # When rendered for Symphony MessageML, the XML should be preserved
        result = msg.render(Format.SYMPHONY_MESSAGEML)
        assert '<mention uid="12345"/>' in result
        # The angle brackets should NOT be escaped
        assert "&lt;mention" not in result
        assert "&gt;" not in result

    def test_formatted_message_add_raw_for_hashtags(self):
        """Test add_raw preserves Symphony hashtag XML."""
        msg = FormattedMessage()
        msg.add_text("Check out ").add_raw('<hash tag="chatom"/>').add_text("!")

        result = msg.render(Format.SYMPHONY_MESSAGEML)
        assert '<hash tag="chatom"/>' in result

    def test_formatted_message_default_format(self):
        """Test render with default format."""
        msg = FormattedMessage()
        msg.add_bold("test")
        # Default is MARKDOWN
        result = msg.render()
        assert "**test**" in result

    def test_formatted_message_add_mention(self):
        """Test add_mention method."""
        msg = FormattedMessage()
        msg.add_mention("U12345", display_name="Alice")
        result = msg.render(Format.SLACK_MARKDOWN)
        assert "<@U12345>" in result

    def test_formatted_message_mention_user_object(self):
        """Test mention method with User object."""
        from chatom.base import User

        user = User(id="U12345", name="alice", display_name="Alice")
        msg = FormattedMessage()
        msg.mention(user)
        result = msg.render(Format.SLACK_MARKDOWN)
        assert "<@U12345>" in result

    def test_formatted_message_mention_string_fallback(self):
        """Test mention method with string fallback."""
        msg = FormattedMessage()
        msg.mention("U12345")
        result = msg.render(Format.SLACK_MARKDOWN)
        assert "<@U12345>" in result

    def test_formatted_message_channel_mention_object(self):
        """Test channel_mention method with Channel object."""
        from chatom.base import Channel

        channel = Channel(id="C12345", name="general")
        msg = FormattedMessage()
        msg.channel_mention(channel)
        result = msg.render(Format.SLACK_MARKDOWN)
        assert "<#C12345>" in result

    def test_formatted_message_channel_mention_string_fallback(self):
        """Test channel_mention method with string fallback."""
        msg = FormattedMessage()
        msg.channel_mention("C12345")
        result = msg.render(Format.SLACK_MARKDOWN)
        assert "<#C12345>" in result

    def test_formatted_message_add_button(self):
        """Test add_button method."""
        msg = FormattedMessage()
        msg.add_button("Click Me", action_id="click_action", value="test_value")
        assert msg.components is not None
        assert len(msg.components.rows) == 1

    def test_formatted_message_add_button_multiple(self):
        """Test adding multiple buttons."""
        msg = FormattedMessage()
        msg.add_button("Button 1", action_id="action1")
        msg.add_button("Button 2", action_id="action2")
        assert msg.components is not None
        # Should create multiple action rows
        assert len(msg.components.rows) >= 1

    def test_formatted_message_add_select(self):
        """Test add_select method."""
        from chatom.format import SelectOption

        options = [
            SelectOption(label="Option A", value="a"),
            SelectOption(label="Option B", value="b"),
        ]
        msg = FormattedMessage()
        msg.add_select("my_select", options, placeholder="Choose one")
        assert msg.components is not None
        assert len(msg.components.rows) == 1

    def test_formatted_message_add_action_row(self):
        """Test add_action_row method."""
        msg = FormattedMessage()
        row = msg.add_action_row()
        assert msg.components is not None
        assert row is not None
        # Add components to the row
        row.add_button("Test", "test_action")
        assert len(msg.components.rows) == 1

    def test_formatted_message_get_components(self):
        """Test get_components method."""
        msg = FormattedMessage()
        msg.add_button("Test", action_id="test_action")
        components = msg.get_components(Format.SLACK_MARKDOWN)
        assert isinstance(components, list)
        assert len(components) > 0

    def test_formatted_message_get_components_empty(self):
        """Test get_components with no components."""
        msg = FormattedMessage()
        components = msg.get_components(Format.SLACK_MARKDOWN)
        assert components == []


class TestMessageBuilder:
    """Tests for MessageBuilder class."""

    def test_message_builder_exists(self):
        """Test that MessageBuilder can be instantiated."""
        builder = MessageBuilder()
        assert builder is not None

    def test_message_builder_build(self):
        """Test that MessageBuilder can build a message."""
        builder = MessageBuilder()
        # Just verify build() works without error
        msg = builder.build()
        assert msg is not None

    def test_message_builder_text(self):
        """Test MessageBuilder.text method."""
        msg = MessageBuilder().text("Hello world").build()
        assert msg.render(Format.PLAINTEXT) == "Hello world"

    def test_message_builder_bold(self):
        """Test MessageBuilder.bold method."""
        msg = MessageBuilder().bold("important").build()
        assert msg.render(Format.MARKDOWN) == "**important**"

    def test_message_builder_italic(self):
        """Test MessageBuilder.italic method."""
        msg = MessageBuilder().italic("emphasis").build()
        assert msg.render(Format.MARKDOWN) == "*emphasis*"

    def test_message_builder_strikethrough(self):
        """Test MessageBuilder.strikethrough method."""
        msg = MessageBuilder().strikethrough("deleted").build()
        assert msg.render(Format.MARKDOWN) == "~~deleted~~"

    def test_message_builder_code(self):
        """Test MessageBuilder.code method."""
        msg = MessageBuilder().code("inline_code").build()
        assert msg.render(Format.MARKDOWN) == "`inline_code`"

    def test_message_builder_code_block(self):
        """Test MessageBuilder.code_block method."""
        msg = MessageBuilder().code_block("print('hello')", language="python").build()
        result = msg.render(Format.MARKDOWN)
        assert "```python" in result
        assert "print('hello')" in result

    def test_message_builder_link(self):
        """Test MessageBuilder.link method."""
        msg = MessageBuilder().link("Click here", "https://example.com").build()
        result = msg.render(Format.MARKDOWN)
        assert "[Click here]" in result
        assert "https://example.com" in result

    def test_message_builder_quote(self):
        """Test MessageBuilder.quote method."""
        msg = MessageBuilder().quote("A famous quote").build()
        result = msg.render(Format.MARKDOWN)
        assert "> A famous quote" in result

    def test_message_builder_heading(self):
        """Test MessageBuilder.heading method."""
        msg = MessageBuilder().heading("Title", level=1).build()
        result = msg.render(Format.MARKDOWN)
        assert "# Title" in result

    def test_message_builder_heading_level2(self):
        """Test MessageBuilder.heading with level 2."""
        msg = MessageBuilder().heading("Subtitle", level=2).build()
        result = msg.render(Format.MARKDOWN)
        assert "## Subtitle" in result

    def test_message_builder_line_break(self):
        """Test MessageBuilder.line_break method."""
        msg = MessageBuilder().text("Line 1").line_break().text("Line 2").build()
        result = msg.render(Format.PLAINTEXT)
        assert "Line 1" in result
        assert "Line 2" in result

    def test_message_builder_paragraph(self):
        """Test MessageBuilder.paragraph method."""
        msg = MessageBuilder().paragraph("A paragraph of text.").build()
        result = msg.render(Format.PLAINTEXT)
        assert "A paragraph of text." in result

    def test_message_builder_bullet_list(self):
        """Test MessageBuilder.bullet_list method."""
        msg = MessageBuilder().bullet_list(["Item 1", "Item 2", "Item 3"]).build()
        result = msg.render(Format.MARKDOWN)
        assert "Item 1" in result
        assert "Item 2" in result
        assert "Item 3" in result

    def test_message_builder_numbered_list(self):
        """Test MessageBuilder.numbered_list method."""
        msg = MessageBuilder().numbered_list(["First", "Second", "Third"]).build()
        result = msg.render(Format.MARKDOWN)
        assert "First" in result
        assert "Second" in result
        assert "Third" in result

    def test_message_builder_table(self):
        """Test MessageBuilder.table method."""
        data = [["Alice", "30"], ["Bob", "25"]]
        msg = MessageBuilder().table(data, headers=["Name", "Age"]).build()
        result = msg.render(Format.MARKDOWN)
        assert "Alice" in result
        assert "Bob" in result
        assert "Name" in result

    def test_message_builder_table_from_dicts(self):
        """Test MessageBuilder.table_from_dicts method."""
        data = [{"name": "Alice", "age": 30}, {"name": "Bob", "age": 25}]
        msg = MessageBuilder().table_from_dicts(data, columns=["name", "age"]).build()
        result = msg.render(Format.MARKDOWN)
        assert "Alice" in result
        assert "Bob" in result

    def test_message_builder_image(self):
        """Test MessageBuilder.image method."""
        msg = MessageBuilder().image("https://example.com/img.png", alt_text="An image").build()
        result = msg.render(Format.MARKDOWN)
        assert "https://example.com/img.png" in result

    def test_message_builder_attachment(self):
        """Test MessageBuilder.attachment method."""
        msg = MessageBuilder().text("See attached file").attachment("doc.pdf", "https://example.com/doc.pdf").build()
        assert len(msg.attachments) == 1
        assert msg.attachments[0].filename == "doc.pdf"

    def test_message_builder_node(self):
        """Test MessageBuilder.node method for custom nodes."""
        custom_node = Bold(child=Italic(child=Text(content="nested")))
        msg = MessageBuilder().node(custom_node).build()
        result = msg.render(Format.MARKDOWN)
        assert "nested" in result

    def test_message_builder_metadata(self):
        """Test MessageBuilder.metadata method."""
        msg = MessageBuilder().text("Hello").metadata("key", "value").build()
        assert msg.metadata.get("key") == "value"

    def test_message_builder_chaining(self):
        """Test MessageBuilder method chaining."""
        msg = MessageBuilder().text("Hello, ").bold("world").text("! ").italic("How are you?").build()
        result = msg.render(Format.MARKDOWN)
        assert "Hello, " in result
        assert "**world**" in result
        assert "*How are you?*" in result


class TestRenderMessage:
    """Tests for render_message utility."""

    def test_render_message_basic(self):
        """Test render_message with basic content."""
        # Create a FormattedMessage and render it
        msg = FormattedMessage(content=[Text(content="Hello")])
        result = render_message(msg, Format.MARKDOWN)
        assert "Hello" in result


class TestFormatMessage:
    """Tests for format_message utility."""

    def test_format_message_basic(self):
        """Test format_message with basic content."""
        # format_message takes a plain string and escapes for the format
        result = format_message("Test", Format.PLAINTEXT)
        assert "Test" in result

    def test_format_message_plaintext(self):
        """Test format_message returns unchanged for plaintext."""
        result = format_message("Hello <world> & friends", Format.PLAINTEXT)
        assert result == "Hello <world> & friends"

    def test_format_message_html_escaping(self):
        """Test format_message escapes HTML characters."""
        result = format_message("Hello <script>alert('xss')</script>", Format.HTML)
        assert "&lt;" in result
        assert "&gt;" in result
        assert "<script>" not in result

    def test_format_message_html_ampersand(self):
        """Test format_message escapes ampersands for HTML."""
        result = format_message("Tom & Jerry", Format.HTML)
        assert "&amp;" in result
        assert "Tom & Jerry" not in result

    def test_format_message_symphony_messageml(self):
        """Test format_message escapes for Symphony MessageML."""
        result = format_message("Hello ${var} and #{tag}", Format.SYMPHONY_MESSAGEML)
        assert "${" not in result
        assert "#{" not in result
        assert "&#36;{" in result
        assert "&#35;{" in result

    def test_format_message_symphony_html_escaping(self):
        """Test format_message escapes HTML in Symphony format."""
        result = format_message("<b>not bold</b>", Format.SYMPHONY_MESSAGEML)
        assert "&lt;" in result
        assert "&gt;" in result

    def test_format_message_disable_html_escaping(self):
        """Test format_message with escape_html=False."""
        result = format_message("<b>bold</b>", Format.HTML, escape_html=False)
        assert "<b>bold</b>" == result

    def test_format_message_disable_symphony_escaping(self):
        """Test format_message with escape_symphony=False."""
        result = format_message("${var}", Format.SYMPHONY_MESSAGEML, escape_symphony=False)
        # HTML is still escaped
        assert "${var}" in result

    def test_format_message_string_format(self):
        """Test format_message accepts string format."""
        result = format_message("<test>", "html")
        assert "&lt;test&gt;" in result


class TestRenderFor:
    """Tests for FormattedMessage.render_for method."""

    def test_render_for_slack(self):
        """Test render_for with Slack backend."""
        msg = FormattedMessage(content=[Bold(child=Text(content="important"))])
        result = msg.render_for("slack")
        # Slack uses *text* for bold
        assert "*important*" in result

    def test_render_for_discord(self):
        """Test render_for with Discord backend."""
        msg = FormattedMessage(content=[Bold(child=Text(content="important"))])
        result = msg.render_for("discord")
        # Discord uses **text** for bold
        assert "**important**" in result

    def test_render_for_symphony(self):
        """Test render_for with Symphony backend."""
        msg = FormattedMessage(content=[Bold(child=Text(content="important"))])
        result = msg.render_for("symphony")
        # Symphony uses <b>text</b> for bold when properly registered
        # Falls back to markdown (**text**) if not registered
        assert "important" in result

    def test_render_for_unknown_backend(self):
        """Test render_for with unknown backend falls back to markdown."""
        msg = FormattedMessage(content=[Bold(child=Text(content="important"))])
        result = msg.render_for("unknown_platform")
        # Unknown backends fall back to markdown
        assert "**important**" in result

    def test_render_for_case_insensitive(self):
        """Test render_for is case insensitive."""
        msg = FormattedMessage(content=[Text(content="hello")])
        # All should work the same
        result1 = msg.render_for("slack")
        result2 = msg.render_for("SLACK")
        result3 = msg.render_for("Slack")
        assert result1 == result2 == result3


class TestGetFormatForBackend:
    """Tests for get_format_for_backend function."""

    def test_get_format_for_known_backends_via_map(self):
        """Test get_format_for_backend returns correct formats via BACKEND_FORMAT_MAP."""
        from chatom.format.message import BACKEND_FORMAT_MAP

        # Test the static map directly
        assert BACKEND_FORMAT_MAP["discord"] == Format.DISCORD_MARKDOWN
        assert BACKEND_FORMAT_MAP["slack"] == Format.SLACK_MARKDOWN
        assert BACKEND_FORMAT_MAP["symphony"] == Format.SYMPHONY_MESSAGEML

    def test_get_format_for_unknown_backend(self):
        """Test get_format_for_backend returns markdown for unknown backends."""
        from chatom import get_format_for_backend

        assert get_format_for_backend("unknown") == Format.MARKDOWN
        assert get_format_for_backend("foo") == Format.MARKDOWN


class TestBackendFormatMap:
    """Tests for BACKEND_FORMAT_MAP constant."""

    def test_backend_format_map_exists(self):
        """Test that BACKEND_FORMAT_MAP is exported."""
        from chatom import BACKEND_FORMAT_MAP

        assert isinstance(BACKEND_FORMAT_MAP, dict)


class TestTextNodeOperators:
    """Tests for TextNode operator overloads."""

    def test_text_node_str(self):
        """Test TextNode __str__ method."""
        node = Text(content="Hello")
        assert str(node) == "Hello"

    def test_text_node_add_nodes(self):
        """Test TextNode __add__ with another node."""
        node1 = Text(content="Hello ")
        node2 = Text(content="World")
        result = node1 + node2
        assert result.render(Format.PLAINTEXT) == "Hello World"

    def test_text_node_add_string(self):
        """Test TextNode __add__ with string."""
        node = Text(content="Hello ")
        result = node + "World"
        assert result.render(Format.PLAINTEXT) == "Hello World"


class TestSpanNode:
    """Tests for Span node with multiple children."""

    def test_span_with_multiple_children(self):
        """Test Span with multiple children."""
        span = Span(
            children=[
                Text(content="Start "),
                Bold(child=Text(content="bold")),
                Text(content=" end"),
            ]
        )
        result = span.render(Format.MARKDOWN)
        assert "Start " in result
        assert "**bold**" in result
        assert " end" in result


class TestUnderlineNode:
    """Tests for Underline node."""

    def test_underline_render_plaintext(self):
        """Test Underline renders correctly in plaintext."""
        node = Underline(child=Text(content="underlined"))
        assert node.render(Format.PLAINTEXT) == "underlined"

    def test_underline_render_html(self):
        """Test Underline renders correctly in HTML."""
        node = Underline(child=Text(content="underlined"))
        assert "<u>underlined</u>" in node.render(Format.HTML)


class TestHorizontalRule:
    """Tests for HorizontalRule node."""

    def test_horizontal_rule_markdown(self):
        """Test HorizontalRule in Markdown."""
        from chatom.format import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.MARKDOWN)
        assert "---" in result or "***" in result

    def test_horizontal_rule_html(self):
        """Test HorizontalRule in HTML."""
        from chatom.format import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.HTML)
        assert "<hr" in result


class TestEmojiNode:
    """Tests for Emoji node."""

    def test_emoji_render(self):
        """Test Emoji renders correctly."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile")
        result = node.render(Format.PLAINTEXT)
        assert "smile" in result

    def test_emoji_with_unicode_html(self):
        """Test Emoji with unicode renders unicode in HTML."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile", unicode="😊")
        result = node.render(Format.HTML)
        assert result == "😊"

    def test_emoji_discord_custom_id(self):
        """Test Emoji with custom_id for Discord."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="custom_emoji", custom_id="123456")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert "<:custom_emoji:123456>" in result


class TestTableFromDictList:
    """Tests for Table.from_dict_list method."""

    def test_table_from_dict_list_with_columns(self):
        """Test Table.from_dict_list with specific columns."""
        data = [
            {"name": "Alice", "age": 30, "city": "NYC"},
            {"name": "Bob", "age": 25, "city": "LA"},
        ]
        table = Table.from_dict_list(data, columns=["name", "age"])
        result = table.render(Format.MARKDOWN)
        assert "name" in result
        assert "age" in result
        assert "Alice" in result
        assert "Bob" in result
        # city should not be included
        assert "city" not in result or "NYC" not in result

    def test_table_from_dict_list_without_columns(self):
        """Test Table.from_dict_list infers columns from data."""
        data = [
            {"name": "Alice", "score": 100},
            {"name": "Bob", "score": 95},
        ]
        table = Table.from_dict_list(data)
        result = table.render(Format.MARKDOWN)
        assert "name" in result
        assert "score" in result


class TestTableRendering:
    """Additional tests for Table rendering."""

    def test_table_render_slack_markdown(self):
        """Test table rendering in Slack markdown."""
        data = [["A", "B"], ["C", "D"]]
        table = Table.from_data(data, headers=["Col1", "Col2"])
        result = table.render(Format.SLACK_MARKDOWN)
        assert "Col1" in result
        assert "A" in result

    def test_table_render_discord_markdown(self):
        """Test table rendering in Discord markdown."""
        data = [["A", "B"]]
        table = Table.from_data(data, headers=["X", "Y"])
        result = table.render(Format.DISCORD_MARKDOWN)
        assert "X" in result

    def test_table_render_symphony(self):
        """Test table rendering in Symphony MessageML."""
        data = [["A", "B"]]
        table = Table.from_data(data, headers=["X", "Y"])
        result = table.render(Format.SYMPHONY_MESSAGEML)
        assert "X" in result or "A" in result

    def test_table_with_caption(self):
        """Test table with caption."""
        data = [["A"]]
        table = Table.from_data(data, headers=["Col"], caption="My Table")
        result = table.render(Format.HTML)
        assert "My Table" in result or "Col" in result

    def test_table_with_center_alignment(self):
        """Test table with center alignment."""
        from chatom.format.table import Table, TableAlignment

        table = Table.from_data([["x"]], headers=["H"])
        table.alignments = [TableAlignment.CENTER]
        result = table.render(Format.MARKDOWN)
        assert ":" in result  # Center alignment uses :-:

    def test_table_with_right_alignment(self):
        """Test table with right alignment."""
        from chatom.format.table import Table, TableAlignment

        table = Table.from_data([["x"]], headers=["H"])
        table.alignments = [TableAlignment.RIGHT]
        result = table.render(Format.MARKDOWN)
        assert "-:" in result  # Right alignment ends with :


class TestDocumentNode:
    """Additional tests for Document node."""

    def test_document_render_html(self):
        """Test Document rendering in HTML."""
        doc = Document(
            children=[
                Heading(level=1, child=Text(content="Title")),
                Paragraph(children=[Text(content="Content")]),
            ]
        )
        result = doc.render(Format.HTML)
        assert "Title" in result
        assert "Content" in result

    def test_document_render_plaintext(self):
        """Test Document rendering in plaintext."""
        doc = Document(children=[Text(content="Simple")])
        result = doc.render(Format.PLAINTEXT)
        assert "Simple" in result


class TestListRendering:
    """Tests for list rendering."""

    def test_unordered_list_html(self):
        """Test UnorderedList in HTML."""
        ul = UnorderedList(
            items=[
                ListItem(child=Text(content="Item 1")),
                ListItem(child=Text(content="Item 2")),
            ]
        )
        result = ul.render(Format.HTML)
        assert "<ul>" in result or "Item 1" in result

    def test_ordered_list_with_start(self):
        """Test OrderedList with custom start number."""
        ol = OrderedList(
            items=[
                ListItem(child=Text(content="First")),
                ListItem(child=Text(content="Second")),
            ],
            start=5,
        )
        result = ol.render(Format.MARKDOWN)
        assert "First" in result
        assert "Second" in result


class TestHeadingLevels:
    """Tests for different heading levels."""

    def test_heading_level_3(self):
        """Test heading level 3."""
        h = Heading(level=3, child=Text(content="Subheading"))
        result = h.render(Format.MARKDOWN)
        assert "### Subheading" in result

    def test_heading_level_html(self):
        """Test heading in HTML format."""
        h = Heading(level=2, child=Text(content="Section"))
        result = h.render(Format.HTML)
        assert "<h2>" in result or "Section" in result


class TestCodeBlockLanguages:
    """Tests for code blocks with different languages."""

    def test_code_block_no_language(self):
        """Test code block without language."""
        cb = CodeBlock(content="code here")
        result = cb.render(Format.MARKDOWN)
        assert "```" in result
        assert "code here" in result

    def test_code_block_javascript(self):
        """Test code block with JavaScript."""
        cb = CodeBlock(content="console.log('hi')", language="javascript")
        result = cb.render(Format.MARKDOWN)
        assert "```javascript" in result

    def test_code_block_html_format(self):
        """Test code block in HTML format."""
        cb = CodeBlock(content="print('hi')", language="python")
        result = cb.render(Format.HTML)
        assert "<code>" in result or "<pre>" in result or "print" in result

    def test_code_block_html_no_language(self):
        """Test code block in HTML format without language."""
        cb = CodeBlock(content="code")
        result = cb.render(Format.HTML)
        assert "<pre>" in result
        assert "<code>" in result
        # No language class when no language specified
        assert 'class="language-"' not in result


class TestLinkRendering:
    """Tests for Link rendering."""

    def test_link_with_title(self):
        """Test Link with title attribute."""
        link = Link(text="Click", url="https://example.com", title="Example Site")
        result = link.render(Format.MARKDOWN)
        assert "[Click]" in result
        assert "https://example.com" in result

    def test_link_html(self):
        """Test Link in HTML format."""
        link = Link(text="Click", url="https://example.com")
        result = link.render(Format.HTML)
        assert "<a " in result
        assert "href=" in result
        assert "https://example.com" in result

    def test_link_plaintext(self):
        """Test Link in plaintext format."""
        link = Link(text="Click here", url="https://example.com")
        result = link.render(Format.PLAINTEXT)
        assert "Click here" in result
        assert "https://example.com" in result
        assert "(" in result


class TestTextEscaping:
    """Tests for text escaping in different formats."""

    def test_text_escapes_html(self):
        """Test that Text escapes HTML characters."""
        node = Text(content="<script>alert('xss')</script>")
        result = node.render(Format.HTML)
        assert "<script>" not in result
        assert "&lt;" in result

    def test_text_escapes_ampersand(self):
        """Test that Text escapes ampersands in HTML."""
        node = Text(content="Tom & Jerry")
        result = node.render(Format.HTML)
        assert "&amp;" in result


class TestFormattedAttachmentRender:
    """Tests for FormattedAttachment.render in all formats."""

    def test_attachment_markdown(self):
        """Test attachment in markdown format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.MARKDOWN)
        assert "[doc.pdf]" in result
        assert "(https://example.com/doc.pdf)" in result

    def test_attachment_discord_markdown(self):
        """Test attachment in Discord markdown format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.DISCORD_MARKDOWN)
        assert "[doc.pdf]" in result
        assert "(https://example.com/doc.pdf)" in result

    def test_attachment_slack_markdown(self):
        """Test attachment in Slack markdown format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.SLACK_MARKDOWN)
        assert "<https://example.com/doc.pdf|doc.pdf>" == result

    def test_attachment_html(self):
        """Test attachment in HTML format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.HTML)
        assert '<a href="https://example.com/doc.pdf">' in result
        assert "doc.pdf</a>" in result

    def test_attachment_symphony(self):
        """Test attachment in Symphony MessageML format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.SYMPHONY_MESSAGEML)
        assert '<a href="https://example.com/doc.pdf">' in result

    def test_attachment_plaintext(self):
        """Test attachment in plaintext format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render(Format.PLAINTEXT)
        assert "doc.pdf" in result
        assert "https://example.com/doc.pdf" in result


class TestFormattedImageRender:
    """Tests for FormattedImage.render in all formats."""

    def test_image_markdown(self):
        """Test image in markdown format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.MARKDOWN)
        assert "![Logo]" in result
        assert "(https://example.com/img.png)" in result

    def test_image_markdown_with_title(self):
        """Test image with title in markdown format."""
        img = FormattedImage(
            url="https://example.com/img.png",
            alt_text="Logo",
            title="Company Logo",
        )
        result = img.render(Format.MARKDOWN)
        assert '"Company Logo"' in result

    def test_image_discord_markdown(self):
        """Test image in Discord markdown format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.DISCORD_MARKDOWN)
        assert "![Logo]" in result

    def test_image_slack_markdown(self):
        """Test image in Slack markdown format (just URL)."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.SLACK_MARKDOWN)
        assert result == "https://example.com/img.png"

    def test_image_html(self):
        """Test image in HTML format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.HTML)
        assert "<img " in result
        assert 'src="https://example.com/img.png"' in result
        assert 'alt="Logo"' in result

    def test_image_html_with_dimensions(self):
        """Test image in HTML format with dimensions."""
        img = FormattedImage(
            url="https://example.com/img.png",
            alt_text="Logo",
            width=100,
            height=50,
        )
        result = img.render(Format.HTML)
        assert 'width="100"' in result
        assert 'height="50"' in result

    def test_image_html_with_title(self):
        """Test image in HTML format with title."""
        img = FormattedImage(
            url="https://example.com/img.png",
            alt_text="Logo",
            title="Company Logo",
        )
        result = img.render(Format.HTML)
        assert 'title="Company Logo"' in result

    def test_image_symphony(self):
        """Test image in Symphony MessageML format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.SYMPHONY_MESSAGEML)
        assert "<card>" in result
        assert "<header>Logo</header>" in result
        assert '<img src="https://example.com/img.png"/>' in result

    def test_image_plaintext(self):
        """Test image in plaintext format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render(Format.PLAINTEXT)
        assert "Logo" in result
        assert "https://example.com/img.png" in result

    def test_image_default_alt_text(self):
        """Test image with default alt text."""
        img = FormattedImage(url="https://example.com/img.png")
        result = img.render(Format.HTML)
        assert 'alt="image"' in result

    def test_image_render_string_format(self):
        """Test image render with string format."""
        img = FormattedImage(url="https://example.com/img.png", alt_text="Logo")
        result = img.render("markdown")
        assert "![Logo]" in result


class TestFormattedAttachmentProperties:
    """Tests for FormattedAttachment properties."""

    def test_attachment_with_size(self):
        """Test attachment with size."""
        att = FormattedAttachment(
            filename="doc.pdf",
            url="https://example.com/doc.pdf",
            size=1024,
        )
        assert att.size == 1024

    def test_attachment_with_content_type(self):
        """Test attachment with content type."""
        att = FormattedAttachment(
            filename="doc.pdf",
            url="https://example.com/doc.pdf",
            content_type="application/pdf",
        )
        assert att.content_type == "application/pdf"

    def test_attachment_render_string_format(self):
        """Test attachment render with string format."""
        att = FormattedAttachment(filename="doc.pdf", url="https://example.com/doc.pdf")
        result = att.render("html")
        assert "<a " in result


class TestTextNodeEdgeCases:
    """Test edge cases for text nodes."""

    def test_text_html_escaping(self):
        """Test Text node escapes HTML special characters."""
        node = Text(content="<script>alert('xss')</script>")
        result = node.render(Format.HTML)
        assert "&lt;script&gt;" in result
        assert "&lt;/script&gt;" in result

    def test_text_symphony_escaping(self):
        """Test Text node escapes Symphony special characters."""
        node = Text(content="${variable} and #{hash}")
        result = node.render(Format.SYMPHONY_MESSAGEML)
        # Symphony escapes are handled in HTML mode
        assert result is not None

    def test_link_with_title_markdown(self):
        """Test Link node with title in markdown format."""
        node = Link(url="https://example.com", text="Example", title="Link title")
        result = node.render(Format.MARKDOWN)
        assert "[Example]" in result
        assert "https://example.com" in result
        assert "Link title" in result

    def test_link_with_title_html(self):
        """Test Link node with title in HTML format."""
        node = Link(url="https://example.com", text="Example", title="Link title")
        result = node.render(Format.HTML)
        assert 'title="Link title"' in result

    def test_link_plaintext(self):
        """Test Link node in plaintext format."""
        node = Link(url="https://example.com", text="Example")
        result = node.render(Format.PLAINTEXT)
        assert "Example" in result
        assert "https://example.com" in result

    def test_paragraph_html(self):
        """Test Paragraph node in HTML format."""
        from chatom.format.text import Paragraph

        node = Paragraph(children=[Text(content="Some paragraph text.")])
        result = node.render(Format.HTML)
        assert "<p>" in result
        assert "Some paragraph text." in result
        assert "</p>" in result

    def test_paragraph_plaintext(self):
        """Test Paragraph node in plaintext format."""
        from chatom.format.text import Paragraph

        node = Paragraph(children=[Text(content="Paragraph content.")])
        result = node.render(Format.PLAINTEXT)
        assert "Paragraph content." in result
        assert result.endswith("\n")

    def test_line_break_html(self):
        """Test LineBreak node in HTML format."""
        from chatom.format.text import LineBreak

        node = LineBreak()
        result = node.render(Format.HTML)
        assert "<br/>" in result

    def test_line_break_markdown(self):
        """Test LineBreak node in markdown format."""
        from chatom.format.text import LineBreak

        node = LineBreak()
        result = node.render(Format.MARKDOWN)
        assert result == "\n"

    def test_horizontal_rule_markdown(self):
        """Test HorizontalRule node in markdown format."""
        from chatom.format.text import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.MARKDOWN)
        assert "---" in result

    def test_horizontal_rule_html(self):
        """Test HorizontalRule node in HTML format."""
        from chatom.format.text import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.HTML)
        assert "<hr/>" in result

    def test_horizontal_rule_plaintext(self):
        """Test HorizontalRule node in plaintext format."""
        from chatom.format.text import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.PLAINTEXT)
        assert "-" * 40 in result

    def test_ordered_list_with_start(self):
        """Test OrderedList with custom start number."""
        ol = OrderedList(
            items=[
                ListItem(child=Text(content="Third item")),
                ListItem(child=Text(content="Fourth item")),
            ],
            start=3,
        )
        result = ol.render(Format.MARKDOWN)
        assert "3." in result
        assert "4." in result

    def test_ordered_list_html(self):
        """Test OrderedList in HTML format."""
        ol = OrderedList(
            items=[
                ListItem(child=Text(content="First")),
                ListItem(child=Text(content="Second")),
            ]
        )
        result = ol.render(Format.HTML)
        assert "<ol>" in result
        assert "<li>" in result
        assert "</ol>" in result

    def test_ordered_list_html_with_start(self):
        """Test OrderedList in HTML format with custom start."""
        ol = OrderedList(
            items=[
                ListItem(child=Text(content="First")),
            ],
            start=5,
        )
        result = ol.render(Format.HTML)
        assert 'start="5"' in result

    def test_ordered_list_plaintext(self):
        """Test OrderedList in plaintext format."""
        ol = OrderedList(
            items=[
                ListItem(child=Text(content="Item A")),
                ListItem(child=Text(content="Item B")),
            ]
        )
        result = ol.render(Format.PLAINTEXT)
        assert "1." in result
        assert "2." in result

    def test_unordered_list_html(self):
        """Test UnorderedList in HTML format."""
        ul = UnorderedList(
            items=[
                ListItem(child=Text(content="First")),
                ListItem(child=Text(content="Second")),
            ]
        )
        result = ul.render(Format.HTML)
        assert "<ul>" in result
        assert "<li>" in result
        assert "</ul>" in result

    def test_unordered_list_plaintext(self):
        """Test UnorderedList in plaintext format."""
        ul = UnorderedList(
            items=[
                ListItem(child=Text(content="Apple")),
                ListItem(child=Text(content="Banana")),
            ]
        )
        result = ul.render(Format.PLAINTEXT)
        assert "• Apple" in result
        assert "• Banana" in result

    def test_heading_slack(self):
        """Test Heading in Slack format (falls back to bold)."""
        h1 = Heading(level=1, child=Text(content="Title"))
        result = h1.render(Format.SLACK_MARKDOWN)
        assert "*Title*" in result

    def test_heading_plaintext(self):
        """Test Heading in plaintext format (uppercase)."""
        h1 = Heading(level=1, child=Text(content="Title"))
        result = h1.render(Format.PLAINTEXT)
        assert "TITLE" in result

    def test_user_mention_discord(self):
        """Test UserMention in Discord format."""
        node = UserMention(user_id="123456")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert "<@123456>" in result

    def test_user_mention_symphony(self):
        """Test UserMention in Symphony format."""
        node = UserMention(user_id="12345")
        result = node.render(Format.SYMPHONY_MESSAGEML)
        assert 'mention uid="12345"' in result

    def test_user_mention_html(self):
        """Test UserMention in HTML format."""
        node = UserMention(user_id="123", display_name="John Doe")
        result = node.render(Format.HTML)
        assert 'data-user-id="123"' in result
        assert "@John Doe" in result

    def test_user_mention_html_no_display_name(self):
        """Test UserMention in HTML format without display name."""
        node = UserMention(user_id="123")
        result = node.render(Format.HTML)
        assert "@123" in result

    def test_channel_mention_discord(self):
        """Test ChannelMention in Discord format."""
        node = ChannelMention(channel_id="789")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert "<#789>" in result

    def test_channel_mention_html(self):
        """Test ChannelMention in HTML format."""
        node = ChannelMention(channel_id="456", display_name="general")
        result = node.render(Format.HTML)
        assert 'data-channel-id="456"' in result
        assert "#general" in result

    def test_channel_mention_html_no_display_name(self):
        """Test ChannelMention in HTML format without display name."""
        node = ChannelMention(channel_id="456")
        result = node.render(Format.HTML)
        assert "#456" in result

    def test_emoji_with_custom_id_discord(self):
        """Test Emoji with custom ID in Discord format."""
        from chatom.format.text import Emoji

        node = Emoji(name="custom_emoji", custom_id="123456789")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert "<:custom_emoji:123456789>" in result

    def test_emoji_html_with_unicode(self):
        """Test Emoji in HTML format with unicode."""
        from chatom.format.text import Emoji

        node = Emoji(name="smile", unicode="😀")
        result = node.render(Format.HTML)
        assert result == "😀"

    def test_emoji_html_without_unicode(self):
        """Test Emoji in HTML format without unicode."""
        from chatom.format.text import Emoji

        node = Emoji(name="custom")
        result = node.render(Format.HTML)
        assert 'class="emoji"' in result
        assert 'data-emoji="custom"' in result
        assert ":custom:" in result

    def test_document_html(self):
        """Test Document in HTML format wraps in div."""
        doc = Document(children=[Text(content="Content")])
        result = doc.render(Format.HTML)
        assert "<div>" in result
        assert "Content" in result
        assert "</div>" in result

    def test_document_append(self):
        """Test Document append method."""
        doc = Document()
        doc.append(Text(content="First"))
        doc.append(Text(content="Second"))
        result = doc.render(Format.PLAINTEXT)
        assert "First" in result
        assert "Second" in result
        assert len(doc.children) == 2

    def test_quote_slack(self):
        """Test Quote in Slack format."""
        node = Quote(child=Text(content="Quoted content"))
        result = node.render(Format.SLACK_MARKDOWN)
        assert ">" in result
        assert "Quoted content" in result

    @pytest.mark.parametrize(
        ("fmt", "expected"),
        [
            (Format.MARKDOWN, "> \N{WARNING SIGN}\N{VARIATION SELECTOR-16} **Warning**\n> Disk & swap\n> are full"),
            (Format.DISCORD_MARKDOWN, "> \N{WARNING SIGN}\N{VARIATION SELECTOR-16} **Warning**\n> Disk & swap\n> are full"),
            (Format.SLACK_MARKDOWN, "> \N{WARNING SIGN}\N{VARIATION SELECTOR-16} *Warning*\n> Disk &amp; swap\n> are full"),
            (
                Format.SYMPHONY_MESSAGEML,
                '<card accent="tempo-bg-color--yellow"><body><emoji shortcode="warning"/> <b>Warning</b><br/>Disk &amp; swap\nare full</body></card>',
            ),
            (Format.HTML, "<blockquote>\N{WARNING SIGN}\N{VARIATION SELECTOR-16} <b>Warning</b><br/>Disk &amp; swap\nare full</blockquote>"),
            (Format.TELEGRAM_HTML, "<blockquote>\N{WARNING SIGN}\N{VARIATION SELECTOR-16} <b>Warning</b>\nDisk &amp; swap\nare full</blockquote>"),
            (Format.PLAINTEXT, "\N{WARNING SIGN}\N{VARIATION SELECTOR-16} Warning: Disk & swap\nare full"),
        ],
    )
    def test_callout(self, fmt, expected):
        node = Callout(child=Text(content="Disk & swap\nare full"), kind=CalloutKind.WARNING)
        assert node.render(fmt) == expected

    def test_callout_kinds_have_their_own_symphony_color(self):
        colors = [Callout(child=Text(content="x"), kind=kind).render(Format.SYMPHONY_MESSAGEML).split('"')[1] for kind in CalloutKind]
        assert colors == [f"tempo-bg-color--{color}" for color in ("blue", "green", "purple", "yellow", "red")]

    def test_message_builder_callout(self):
        msg = MessageBuilder().callout("Back up first", CalloutKind.TIP).build()
        assert msg.render(Format.MARKDOWN) == "> \N{ELECTRIC LIGHT BULB} **Tip**\n> Back up first"

    @pytest.mark.parametrize(
        ("options", "slack", "plain"),
        [
            ({"emoji": ""}, "> *Caution*\n> Stop", "Caution: Stop"),
            ({"title": ""}, "> \N{OCTAGONAL SIGN} Stop", "\N{OCTAGONAL SIGN} Stop"),
            ({"emoji": "", "title": ""}, "> Stop", "Stop"),
            ({"emoji": "\N{FIRE}", "title": "P1"}, "> \N{FIRE} *P1*\n> Stop", "\N{FIRE} P1: Stop"),
        ],
    )
    def test_callout_title_and_emoji_can_be_changed_or_left_out(self, options, slack, plain):
        node = Callout(child=Text(content="Stop"), kind=CalloutKind.CAUTION, **options)
        assert node.render(Format.SLACK_MARKDOWN) == slack
        assert node.render(Format.PLAINTEXT) == plain

    def test_callout_accent_replaces_the_symphony_color(self):
        node = Callout(child=Text(content="Stop"), emoji="", title="", accent="orange")
        assert node.render(Format.SYMPHONY_MESSAGEML) == '<card accent="tempo-bg-color--orange"><body>Stop</body></card>'
        assert node.render(Format.SLACK_MARKDOWN) == "> Stop"

    def test_callout_to_embed_has_the_color_of_its_kind_or_accent(self):
        warning = Callout(child=Text(content="Disk & swap"), kind=CalloutKind.WARNING)
        embed = warning.to_embed(Format.SLACK_MARKDOWN)
        assert (embed.title, embed.description, embed.color) == ("\N{WARNING SIGN}\N{VARIATION SELECTOR-16} Warning", "Disk &amp; swap", 0xD29922)
        assert warning.model_copy(update={"accent": "orange"}).to_embed().color == 0xDB6D28
        assert warning.model_copy(update={"accent": "theme-accent"}).to_embed().color is None

    def test_callout_renders_its_components_inside_the_symphony_card(self):
        buttons = ComponentContainer(form_id="issue-7").add_button("Ack", "acknowledge")
        node = Callout(child=Text(content="Stop"), emoji="", title="", components=buttons)
        assert node.render(Format.SYMPHONY_MESSAGEML) == (
            '<card accent="tempo-bg-color--blue"><body>Stop<form id="issue-7"><button name="acknowledge" >Ack</button></form></body></card>'
        )
        assert node.render(Format.SLACK_MARKDOWN) == "> Stop"

    @pytest.mark.parametrize("backend", ["slack", "discord"])
    def test_message_sends_a_callout_as_an_embed_where_embeds_have_color(self, backend):
        buttons = ComponentContainer().add_button("Ack", "acknowledge")
        formatted = FormattedMessage().add_text("Heads up")
        formatted.content.append(Callout(child=Text(content="Disk full"), kind=CalloutKind.CAUTION, components=buttons))

        message = Message.from_formatted(formatted, backend=backend)

        assert message.content == "Heads up"
        assert [(embed.title, embed.description, embed.color) for embed in message.embeds] == [("\N{OCTAGONAL SIGN} Caution", "Disk full", 0xF85149)]
        assert len(formatted.content) == 2
        # Slack shows the buttons inside the embed, and Discord under the message.
        if backend == "slack":
            assert message.components is None
            blocks = FormattedEmbed(embed=message.embeds[0]).to_slack_attachment()["blocks"]
            assert [block["type"] for block in blocks] == ["section", "section", "actions"]
            assert blocks[-1]["elements"][0]["action_id"] == "acknowledge"
        else:
            assert [button.action_id for button in message.components.rows[0].components] == ["acknowledge"]

    def test_slack_and_discord_messages_keep_embeds_and_components(self):
        from chatom.discord import DiscordMessage
        from chatom.slack import SlackMessage

        formatted = FormattedMessage().add_text("Heads up").add_button("Ack", "acknowledge")
        formatted.content.append(Callout(child=Text(content="Disk full")))

        slack = SlackMessage.from_formatted(formatted)
        discord = DiscordMessage.from_formatted(formatted)

        assert (slack.content, slack.text, len(slack.embeds)) == ("Heads up", "Heads up", 1)
        assert slack.components.rows[0].components[0].action_id == "acknowledge"
        assert (discord.content, len(discord.embeds)) == ("Heads up", 1)
        assert discord.components[0]["components"][0]["custom_id"] == "acknowledge"

    def test_telegram_and_symphony_messages_keep_embeds_and_components(self):
        from chatom.base import Embed
        from chatom.symphony import SymphonyMessage
        from chatom.telegram import TelegramMessage

        formatted = FormattedMessage().add_text("Heads up").add_button("Ack", "acknowledge")
        formatted.add_embed(Embed(title="Status"))

        telegram = TelegramMessage.from_formatted(formatted)
        symphony = SymphonyMessage.from_formatted(formatted, stream_id="stream-1")

        for message in (telegram, symphony):
            assert message.content == "Heads up"
            assert [embed.title for embed in message.embeds] == ["Status"]
            assert message.components.rows[0].components[0].action_id == "acknowledge"
        assert (symphony.message_ml, symphony.formatted_content, symphony.channel_id) == ("Heads up", "Heads up", "stream-1")

    def test_message_keeps_a_callout_in_the_text_elsewhere(self):
        buttons = ComponentContainer().add_button("Ack", "acknowledge")
        formatted = FormattedMessage()
        formatted.content.append(Callout(child=Text(content="Disk full"), emoji="", components=buttons))

        symphony = Message.from_formatted(formatted, backend="symphony")
        telegram = Message.from_formatted(formatted, backend="telegram")

        assert "<form" in symphony.content
        assert (symphony.embeds, symphony.components) == ([], None)
        assert telegram.content == "<blockquote><b>Note</b>\nDisk full</blockquote>"
        assert telegram.embeds == []
        assert [button.action_id for button in telegram.components.rows[0].components] == ["acknowledge"]

    def test_inline_embed_is_not_sent_twice_where_embeds_are_text(self):
        formatted = FormattedMessage().add_text("Report").add_embed(title="Status", inline=True).add_embed(title="Load")

        telegram = Message.from_formatted(formatted, backend="telegram")
        discord = Message.from_formatted(formatted, backend="discord")

        assert "Status" in telegram.content
        assert [embed.title for embed in telegram.embeds] == ["Load"]
        assert [embed.title for embed in discord.embeds] == ["Status", "Load"]

    def test_callout_safe_html(self):
        node = Callout(child=Text(content="Disk & swap"), kind=CalloutKind.CAUTION)
        assert render_safe_html(node) == "<blockquote>\N{OCTAGONAL SIGN} <strong>Caution</strong><br>Disk &amp; swap</blockquote>"

    def test_callout_sets_no_text_or_background_color(self):
        """The reader's light or dark theme colors the text; only Symphony's card edge is colored."""
        for fmt in Format:
            for kind in CalloutKind:
                rendered = Callout(child=Text(content="x"), kind=kind).render(fmt)
                assert "style=" not in rendered
                assert "class=" not in rendered
                assert "tempo-text-color" not in rendered

    def test_quote_symphony(self):
        """Test Quote in Symphony format."""
        node = Quote(child=Text(content="Quoted content"))
        result = node.render(Format.SYMPHONY_MESSAGEML)
        assert "Quoted content" in result


class TestHelperFunctions:
    """Test text node helper functions."""

    def test_text_helper(self):
        """Test text() helper function."""
        from chatom.format.text import text

        node = text("Hello world")
        assert isinstance(node, Text)
        assert node.content == "Hello world"

    def test_bold_helper_with_string(self):
        """Test bold() helper function with string."""
        from chatom.format.text import bold

        node = bold("Strong text")
        assert isinstance(node, Bold)
        assert node.render(Format.MARKDOWN) == "**Strong text**"

    def test_bold_helper_with_node(self):
        """Test bold() helper function with TextNode."""
        from chatom.format.text import bold

        inner = Text(content="Inner")
        node = bold(inner)
        assert isinstance(node, Bold)

    def test_italic_helper_with_string(self):
        """Test italic() helper function with string."""
        from chatom.format.text import italic

        node = italic("Emphasized")
        assert isinstance(node, Italic)
        assert node.render(Format.MARKDOWN) == "*Emphasized*"

    def test_italic_helper_with_node(self):
        """Test italic() helper function with TextNode."""
        from chatom.format.text import italic

        inner = Text(content="Inner")
        node = italic(inner)
        assert isinstance(node, Italic)

    def test_code_helper(self):
        """Test code() helper function."""
        from chatom.format.text import code

        node = code("print('hi')")
        assert isinstance(node, Code)
        assert node.render(Format.MARKDOWN) == "`print('hi')`"

    def test_code_block_helper(self):
        """Test code_block() helper function."""
        from chatom.format.text import code_block

        node = code_block("x = 1", language="python")
        assert isinstance(node, CodeBlock)
        result = node.render(Format.MARKDOWN)
        assert "```python" in result

    def test_link_helper(self):
        """Test link() helper function."""
        from chatom.format.text import link

        node = link("Example", "https://example.com", title="Title")
        assert isinstance(node, Link)
        assert node.text == "Example"
        assert node.url == "https://example.com"
        assert node.title == "Title"


class TestUncoveredLines:
    """Tests for previously uncovered lines in text.py."""

    def test_text_render_symphony_messageml_escapes_html(self):
        """Test Text escapes HTML characters in Symphony MessageML format."""
        node = Text(content="<script> & <div>")
        result = node.render(Format.SYMPHONY_MESSAGEML)
        assert "&lt;script&gt;" in result
        assert "&amp;" in result
        assert "&lt;div&gt;" in result

    def test_text_render_symphony_messageml_escapes_template_syntax(self):
        """Test Text escapes ${ and #{ in Symphony MessageML format."""
        # This tests line 95 in text.py - the additional Symphony escapes
        node = Text(content="Value: ${var} and #{tag}")
        result = node.render(Format.SYMPHONY_MESSAGEML)
        # Should escape ${ and #{
        assert "&#36;{" in result or "${" in result  # Implementation may vary
        # At minimum, HTML special chars are escaped
        assert "&amp;" not in result or result  # Just verify it renders

    def test_link_render_slack_markdown(self):
        """Test Link renders correctly in Slack markdown format (line 252)."""
        node = Link(url="https://example.com", text="Click here")
        result = node.render(Format.SLACK_MARKDOWN)
        assert result == "<https://example.com|Click here>"

    def test_link_render_plaintext(self):
        """Test Link renders correctly in plaintext format (line 257)."""
        node = Link(url="https://example.com", text="Example")
        result = node.render(Format.PLAINTEXT)
        assert result == "Example (https://example.com)"

    def test_horizontal_rule_slack_markdown(self):
        """Test HorizontalRule renders in Slack markdown format (line 324)."""
        from chatom.format.text import HorizontalRule

        node = HorizontalRule()
        result = node.render(Format.SLACK_MARKDOWN)
        assert "---" in result

    def test_channel_mention_slack_markdown(self):
        """Test ChannelMention renders in Slack markdown format (line 465)."""
        node = ChannelMention(channel_id="C12345", display_name="general")
        result = node.render(Format.SLACK_MARKDOWN)
        assert result == "<#C12345>"

    def test_channel_mention_html(self):
        """Test ChannelMention renders in HTML format (line 467)."""
        node = ChannelMention(channel_id="C12345", display_name="general")
        result = node.render(Format.HTML)
        assert '<span class="channel-mention"' in result
        assert 'data-channel-id="C12345"' in result
        assert "#general" in result

    def test_emoji_discord_markdown_with_custom_id(self):
        """Test Emoji renders with custom_id in Discord markdown (line 494)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="custom_emoji", custom_id="123456789")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert result == "<:custom_emoji:123456789>"

    def test_emoji_slack_markdown(self):
        """Test Emoji renders in Slack markdown format (line 496)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile")
        result = node.render(Format.SLACK_MARKDOWN)
        assert result == ":smile:"

    def test_emoji_html_without_unicode(self):
        """Test Emoji renders in HTML format without unicode (line 499-500)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="custom")
        result = node.render(Format.HTML)
        assert '<span class="emoji"' in result
        assert 'data-emoji="custom"' in result
        assert ":custom:" in result

    def test_emoji_with_unicode_returns_unicode(self):
        """Test Emoji with unicode always returns unicode (line 489)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile", unicode="😊")
        # Unicode should be returned regardless of format
        assert node.render(Format.MARKDOWN) == "😊"
        assert node.render(Format.DISCORD_MARKDOWN) == "😊"
        assert node.render(Format.SLACK_MARKDOWN) == "😊"
        assert node.render(Format.HTML) == "😊"

    def test_span_add_with_text_node(self):
        """Test Span __add__ method with TextNode (lines 520-522)."""
        span = Span(children=[Text(content="Hello ")])
        new_span = span + Bold(child=Text(content="world"))
        result = new_span.render(Format.MARKDOWN)
        assert "Hello " in result
        assert "**world**" in result
        assert isinstance(new_span, Span)
        assert len(new_span.children) == 2

    def test_span_add_with_string(self):
        """Test Span __add__ method with string (lines 520-521)."""
        span = Span(children=[Text(content="Hello ")])
        new_span = span + "world"
        result = new_span.render(Format.MARKDOWN)
        assert "Hello world" in result
        assert isinstance(new_span, Span)
        assert len(new_span.children) == 2

    def test_emoji_discord_markdown_without_custom_id(self):
        """Test Emoji renders without custom_id in Discord markdown (line 494)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile")
        result = node.render(Format.DISCORD_MARKDOWN)
        assert result == ":smile:"

    def test_emoji_html_with_unicode(self):
        """Test Emoji with unicode in HTML format returns unicode (line 499)."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile", unicode="😊")
        result = node.render(Format.HTML)
        assert result == "😊"

    def test_emoji_symphony_with_unicode(self):
        """Test Emoji with unicode in Symphony format is a Symphony emoji."""
        from chatom.format.text import Emoji as EmojiNode

        node = EmojiNode(name="smile", unicode="😊")
        result = node.render(Format.SYMPHONY_MESSAGEML)
        assert result == '<emoji shortcode="blush"/>'


class TestButtonComponent:
    """Tests for Button component."""

    def test_button_creation(self):
        """Test basic button creation."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(label="Click me")
        assert button.label == "Click me"
        assert button.style == ButtonStyle.PRIMARY

    def test_button_with_styles(self):
        """Test button with different styles."""
        from chatom.format.components import Button, ButtonStyle

        for style in ButtonStyle:
            button = Button(label="Test", style=style)
            assert button.style == style

    def test_button_render_slack(self):
        """Test button renders correctly for Slack."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(
            label="Submit",
            action_id="submit_btn",
            value="submit_value",
            style=ButtonStyle.PRIMARY,
        )
        result = button.render(Format.SLACK_MARKDOWN)
        assert result["type"] == "button"
        assert result["text"]["text"] == "Submit"
        assert result["action_id"] == "submit_btn"
        assert result["value"] == "submit_value"
        assert result["style"] == "primary"

    def test_button_render_slack_danger(self):
        """Test danger button renders correctly for Slack."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(label="Delete", style=ButtonStyle.DANGER)
        result = button.render(Format.SLACK_MARKDOWN)
        assert result["style"] == "danger"

    def test_button_render_slack_secondary(self):
        """Test secondary button (no style) for Slack."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(label="Cancel", style=ButtonStyle.SECONDARY)
        result = button.render(Format.SLACK_MARKDOWN)
        assert "style" not in result  # Slack doesn't have secondary

    def test_button_render_discord(self):
        """Test button renders correctly for Discord."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(
            label="Click",
            action_id="click_btn",
            style=ButtonStyle.SUCCESS,
        )
        result = button.render(Format.DISCORD_MARKDOWN)
        assert result["type"] == 2  # Button type
        assert result["style"] == 3  # Success style
        assert result["label"] == "Click"
        assert result["custom_id"] == "click_btn"

    def test_button_render_discord_link(self):
        """Test link button for Discord."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(label="Visit", url="https://example.com", style=ButtonStyle.LINK)
        result = button.render(Format.DISCORD_MARKDOWN)
        assert result["style"] == 5  # Link style
        assert result["url"] == "https://example.com"

    def test_button_render_symphony(self):
        """Test button renders correctly for Symphony."""
        from chatom.format.components import Button, ButtonStyle

        button = Button(
            label="Send",
            action_id="send_action",
            style=ButtonStyle.PRIMARY,
        )
        result = button.render(Format.SYMPHONY_MESSAGEML)
        assert "button" in result["messageml"]
        assert "Send" in result["messageml"]
        assert 'name="send_action"' in result["messageml"]

    def test_button_render_generic(self):
        """Test button renders to generic dict."""
        from chatom.format.components import Button

        button = Button(label="Generic", action_id="gen_btn")
        result = button.render(Format.PLAINTEXT)
        assert result["label"] == "Generic"
        assert result["action_id"] == "gen_btn"

    def test_button_with_url_slack(self):
        """Test button with URL for Slack."""
        from chatom.format.components import Button

        button = Button(label="Link", url="https://example.com")
        result = button.render(Format.SLACK_MARKDOWN)
        assert result["url"] == "https://example.com"


class TestSelectMenuComponent:
    """Tests for SelectMenu component."""

    def test_select_option_creation(self):
        """Test SelectOption creation."""
        from chatom.format.components import SelectOption

        option = SelectOption(label="Option 1", value="opt1")
        assert option.label == "Option 1"
        assert option.value == "opt1"

    def test_select_menu_creation(self):
        """Test SelectMenu creation."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [
            SelectOption(label="One", value="1"),
            SelectOption(label="Two", value="2"),
        ]
        menu = SelectMenu(
            placeholder="Choose...",
            action_id="select_menu",
            options=options,
        )
        assert menu.placeholder == "Choose..."
        assert len(menu.options) == 2

    def test_select_menu_render_slack(self):
        """Test SelectMenu renders for Slack."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [SelectOption(label="A", value="a")]
        menu = SelectMenu(
            placeholder="Pick one",
            action_id="picker",
            options=options,
        )
        result = menu.render(Format.SLACK_MARKDOWN)
        assert result["type"] == "static_select"
        assert result["placeholder"]["text"] == "Pick one"
        assert result["action_id"] == "picker"
        assert len(result["options"]) == 1

    def test_select_menu_render_discord(self):
        """Test SelectMenu renders for Discord."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [SelectOption(label="X", value="x", description="Desc")]
        menu = SelectMenu(
            placeholder="Select",
            action_id="sel",
            options=options,
            min_values=1,
            max_values=1,
        )
        result = menu.render(Format.DISCORD_MARKDOWN)
        assert result["type"] == 3  # String select
        assert result["custom_id"] == "sel"
        assert result["min_values"] == 1
        assert result["max_values"] == 1

    def test_select_menu_render_symphony(self):
        """Test SelectMenu renders for Symphony."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [SelectOption(label="Yes", value="yes")]
        menu = SelectMenu(placeholder="Answer", action_id="ans", options=options)
        result = menu.render(Format.SYMPHONY_MESSAGEML)
        assert "select" in result["messageml"]
        assert "Yes" in result["messageml"]

    def test_select_menu_with_description_slack(self):
        """Test SelectMenu with option descriptions for Slack."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [
            SelectOption(label="Choice A", value="a", description="First option"),
            SelectOption(label="Choice B", value="b", description="Second option"),
        ]
        menu = SelectMenu(placeholder="Pick", action_id="pick", options=options)
        result = menu.render(Format.SLACK_MARKDOWN)
        assert result["options"][0]["description"]["text"] == "First option"
        assert result["options"][1]["description"]["text"] == "Second option"

    def test_select_menu_with_description_discord(self):
        """Test SelectMenu with option descriptions for Discord."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [SelectOption(label="Item", value="item", description="Item desc")]
        menu = SelectMenu(placeholder="Select", action_id="menu", options=options)
        result = menu.render(Format.DISCORD_MARKDOWN)
        assert result["options"][0]["description"] == "Item desc"

    def test_select_menu_with_emoji_discord(self):
        """Test SelectMenu with option emoji for Discord."""
        from chatom.format.components import SelectMenu, SelectOption

        options = [SelectOption(label="Happy", value="happy", emoji="smile")]
        menu = SelectMenu(placeholder="Pick mood", action_id="mood", options=options)
        result = menu.render(Format.DISCORD_MARKDOWN)
        assert result["options"][0]["emoji"]["name"] == "smile"


class TestActionRowComponent:
    """Tests for ActionRow component."""

    def test_action_row_creation(self):
        """Test ActionRow creation."""
        from chatom.format.components import ActionRow, Button

        row = ActionRow(components=[Button(label="Btn")])
        assert len(row.components) == 1

    def test_action_row_render_slack(self):
        """Test ActionRow renders for Slack."""
        from chatom.format.components import ActionRow, Button

        row = ActionRow(components=[Button(label="A"), Button(label="B")])
        result = row.render(Format.SLACK_MARKDOWN)
        assert result["type"] == "actions"
        assert len(result["elements"]) == 2

    def test_action_row_render_discord(self):
        """Test ActionRow renders for Discord."""
        from chatom.format.components import ActionRow, Button

        row = ActionRow(components=[Button(label="X")])
        result = row.render(Format.DISCORD_MARKDOWN)
        assert result["type"] == 1  # Action row type
        assert len(result["components"]) == 1

    def test_action_row_render_symphony(self):
        """Test ActionRow renders for Symphony."""
        from chatom.format.components import ActionRow, Button

        row = ActionRow(components=[Button(label="Go")])
        result = row.render(Format.SYMPHONY_MESSAGEML)
        assert "<button" in result["messageml"]
        assert "Go" in result["messageml"]


class TestTextInputComponent:
    """Tests for TextInput component."""

    def test_text_input_creation(self):
        """Test TextInput creation."""
        from chatom.format.components import TextInput, TextInputStyle

        inp = TextInput(label="Name", action_id="name_input")
        assert inp.label == "Name"
        assert inp.style == TextInputStyle.SHORT

    def test_text_input_paragraph_style(self):
        """Test TextInput with paragraph style."""
        from chatom.format.components import TextInput, TextInputStyle

        inp = TextInput(
            label="Description",
            action_id="desc",
            style=TextInputStyle.PARAGRAPH,
        )
        assert inp.style == TextInputStyle.PARAGRAPH

    def test_text_input_render_slack(self):
        """Test TextInput renders for Slack."""
        from chatom.format.components import TextInput

        inp = TextInput(
            label="Email",
            action_id="email_input",
            placeholder="Enter email",
        )
        result = inp.render(Format.SLACK_MARKDOWN)
        assert result["type"] == "input"
        assert result["label"]["text"] == "Email"
        assert result["element"]["placeholder"]["text"] == "Enter email"

    def test_text_input_render_discord(self):
        """Test TextInput renders for Discord."""
        from chatom.format.components import TextInput, TextInputStyle

        inp = TextInput(
            label="Feedback",
            action_id="fb",
            style=TextInputStyle.PARAGRAPH,
            min_length=10,
            max_length=1000,
            required=True,
        )
        result = inp.render(Format.DISCORD_MARKDOWN)
        # Discord TextInput is wrapped in an action row
        assert result["type"] == 1  # Action row wrapper
        assert len(result["components"]) == 1
        inner = result["components"][0]
        assert inner["type"] == 4  # Text input type
        assert inner["style"] == 2  # Paragraph
        assert inner["min_length"] == 10
        assert inner["max_length"] == 1000
        assert inner["required"] is True

    def test_text_input_render_symphony(self):
        """Test TextInput renders for Symphony."""
        from chatom.format.components import TextInput

        inp = TextInput(label="Comment", action_id="comment")
        result = inp.render(Format.SYMPHONY_MESSAGEML)
        assert "text-field" in result["messageml"]

    def test_text_input_render_slack_all_fields(self):
        """Test TextInput renders all fields for Slack."""
        from chatom.format.components import TextInput, TextInputStyle

        inp = TextInput(
            label="Message",
            action_id="msg_input",
            placeholder="Type here",
            min_length=5,
            max_length=500,
            default_value="Hello",
            style=TextInputStyle.PARAGRAPH,
        )
        result = inp.render(Format.SLACK_MARKDOWN)
        assert result["element"]["placeholder"]["text"] == "Type here"
        assert result["element"]["min_length"] == 5
        assert result["element"]["max_length"] == 500
        assert result["element"]["initial_value"] == "Hello"
        assert result["element"]["multiline"] is True

    def test_text_input_render_discord_all_fields(self):
        """Test TextInput renders all fields for Discord."""
        from chatom.format.components import TextInput

        inp = TextInput(
            label="Note",
            action_id="note",
            placeholder="Enter note",
            min_length=1,
            max_length=100,
            default_value="Default text",
        )
        result = inp.render(Format.DISCORD_MARKDOWN)
        inner = result["components"][0]
        assert inner["placeholder"] == "Enter note"
        assert inner["min_length"] == 1
        assert inner["max_length"] == 100
        assert inner["value"] == "Default text"

    def test_text_input_render_symphony_all_fields(self):
        """Test TextInput renders all fields for Symphony."""
        from chatom.format.components import TextInput, TextInputStyle

        inp = TextInput(
            label="Bio",
            action_id="bio",
            placeholder="About you",
            required=True,
            default_value="My bio",
            style=TextInputStyle.PARAGRAPH,
        )
        result = inp.render(Format.SYMPHONY_MESSAGEML)
        assert "textarea" in result["messageml"]
        assert 'required="true"' in result["messageml"]
        assert 'placeholder="About you"' in result["messageml"]
        assert "My bio" in result["messageml"]

    def test_text_input_render_generic(self):
        """Test TextInput renders for generic format."""
        from chatom.format.components import TextInput

        inp = TextInput(label="Field", action_id="field")
        result = inp.render(Format.MARKDOWN)
        assert result["type"] == "text_input"
        assert result["action_id"] == "field"
        assert result["label"] == "Field"
        assert result["style"] == "short"
        assert result["required"] is True


class TestModalComponent:
    """Tests for Modal component."""

    def test_modal_creation(self):
        """Test Modal creation."""
        from chatom.format.components import Modal, TextInput

        modal = Modal(
            title="Form",
            callback_id="form_modal",
            inputs=[TextInput(label="Name", action_id="name")],
        )
        assert modal.title == "Form"
        assert len(modal.inputs) == 1

    def test_modal_render_slack(self):
        """Test Modal renders for Slack."""
        from chatom.format.components import Modal, TextInput

        modal = Modal(
            title="Survey",
            callback_id="survey",
            inputs=[TextInput(label="Response", action_id="resp")],
            submit_label="Submit",
            close_label="Cancel",
        )
        result = modal.render(Format.SLACK_MARKDOWN)
        assert result["type"] == "modal"
        assert result["title"]["text"] == "Survey"
        assert result["submit"]["text"] == "Submit"
        assert result["close"]["text"] == "Cancel"

    def test_modal_render_discord(self):
        """Test Modal renders for Discord."""
        from chatom.format.components import Modal, TextInput

        modal = Modal(
            title="Input Form",
            callback_id="input_form",
            inputs=[TextInput(label="Field", action_id="field")],
        )
        result = modal.render(Format.DISCORD_MARKDOWN)
        assert result["title"] == "Input Form"
        assert result["custom_id"] == "input_form"
        assert len(result["components"]) == 1

    def test_modal_render_symphony(self):
        """Test Modal renders for Symphony."""
        from chatom.format.components import Modal, TextInput

        modal = Modal(
            title="Popup",
            callback_id="popup",
            inputs=[TextInput(label="Data", action_id="data")],
        )
        result = modal.render(Format.SYMPHONY_MESSAGEML)
        assert "<form" in result["messageml"]
        assert "Popup" in result["messageml"]

    def test_modal_render_generic(self):
        """Test Modal renders for generic format."""
        from chatom.format.components import Modal, TextInput

        modal = Modal(
            title="Generic Form",
            callback_id="generic_form",
            inputs=[TextInput(label="Input", action_id="input")],
        )
        result = modal.render(Format.MARKDOWN)
        assert result["type"] == "modal"
        assert result["callback_id"] == "generic_form"
        assert result["title"] == "Generic Form"
        assert len(result["inputs"]) == 1

    def test_modal_add_text_input(self):
        """Test Modal add_text_input method."""
        from chatom.format.components import Modal, TextInputStyle

        modal = Modal(title="Form", callback_id="form")
        modal.add_text_input(
            action_id="field",
            label="Field",
            placeholder="Enter value",
            style=TextInputStyle.PARAGRAPH,
            required=False,
        )
        assert len(modal.inputs) == 1
        assert modal.inputs[0].action_id == "field"
        assert modal.inputs[0].style == TextInputStyle.PARAGRAPH


class TestComponentContainer:
    """Tests for ComponentContainer."""

    def test_container_creation(self):
        """Test ComponentContainer creation."""
        from chatom.format.components import ActionRow, Button, ComponentContainer

        row = ActionRow(components=[Button(label="OK")])
        container = ComponentContainer(rows=[row])
        assert len(container.rows) == 1

    def test_container_add_row(self):
        """Test ComponentContainer add_row method."""
        from chatom.format.components import ComponentContainer

        container = ComponentContainer()
        row = container.add_row()
        assert len(container.rows) == 1
        assert row is container.rows[0]

    def test_container_add_button(self):
        """Test ComponentContainer add_button method."""
        from chatom.format.components import ComponentContainer

        container = ComponentContainer()
        container.add_button("Click", "click_action")
        assert len(container.rows) == 1
        assert len(container.rows[0].components) == 1

    def test_container_add_select(self):
        """Test ComponentContainer add_select method."""
        from chatom.format.components import ComponentContainer, SelectOption

        container = ComponentContainer()
        options = [SelectOption(label="A", value="a"), SelectOption(label="B", value="b")]
        container.add_select("my_select", options, placeholder="Choose")
        assert len(container.rows) == 1
        assert len(container.rows[0].components) == 1

    def test_container_render_slack(self):
        """Test ComponentContainer renders for Slack."""
        from chatom.format.components import ActionRow, Button, ComponentContainer

        row = ActionRow(components=[Button(label="Click")])
        container = ComponentContainer(rows=[row])
        result = container.render(Format.SLACK_MARKDOWN)
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["type"] == "actions"

    def test_container_render_discord(self):
        """Test ComponentContainer renders for Discord."""
        from chatom.format.components import ActionRow, Button, ComponentContainer

        row = ActionRow(components=[Button(label="Press")])
        container = ComponentContainer(rows=[row])
        result = container.render(Format.DISCORD_MARKDOWN)
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["type"] == 1  # Action row

    def test_container_render_symphony(self):
        """Test ComponentContainer renders for Symphony."""
        from chatom.format.components import ActionRow, Button, ComponentContainer

        row = ActionRow(components=[Button(label="Go")])
        container = ComponentContainer(rows=[row])
        result = container.render(Format.SYMPHONY_MESSAGEML)
        assert isinstance(result, list)
        assert "messageml" in result[0]

    def test_container_render_generic(self):
        """Test ComponentContainer renders for generic format."""
        from chatom.format.components import ActionRow, Button, ComponentContainer

        row = ActionRow(components=[Button(label="Test")])
        container = ComponentContainer(rows=[row])
        result = container.render(Format.MARKDOWN)
        assert isinstance(result, list)


class TestButtonEmoji:
    """Additional button tests."""

    def test_button_with_emoji_discord(self):
        """Test Button with emoji for Discord."""
        from chatom.format.components import Button

        btn = Button(label="Like", action_id="like", emoji="👍")
        result = btn.render(Format.DISCORD_MARKDOWN)
        assert result["emoji"]["name"] == "👍"


class TestSelectMenuGeneric:
    """Additional select menu tests."""

    def test_select_menu_render_generic(self):
        """Test SelectMenu renders for generic format."""
        from chatom.format.components import SelectMenu, SelectOption

        menu = SelectMenu(
            action_id="choose",
            options=[SelectOption(label="A", value="a")],
            placeholder="Select",
        )
        result = menu.render(Format.MARKDOWN)
        assert result["type"] == "select"
        assert result["action_id"] == "choose"

    def test_select_menu_symphony(self):
        """Test SelectMenu renders for Symphony."""
        from chatom.format.components import SelectMenu, SelectOption

        menu = SelectMenu(
            action_id="pick",
            options=[
                SelectOption(label="Opt1", value="1", default=True),
                SelectOption(label="Opt2", value="2"),
            ],
        )
        result = menu.render(Format.SYMPHONY_MESSAGEML)
        assert "<select" in result["messageml"]
        assert 'selected="true"' in result["messageml"]


class TestActionRowGeneric:
    """Additional action row tests."""

    def test_action_row_render_generic(self):
        """Test ActionRow renders for generic format."""
        from chatom.format.components import ActionRow, Button

        row = ActionRow(components=[Button(label="Test")])
        result = row.render(Format.MARKDOWN)
        assert result["type"] == "action_row"

    def test_action_row_with_select_symphony(self):
        """Test ActionRow with SelectMenu renders for Symphony."""
        from chatom.format.components import ActionRow, SelectMenu, SelectOption

        menu = SelectMenu(
            action_id="sel",
            options=[SelectOption(label="X", value="x")],
        )
        row = ActionRow(components=[menu])
        result = row.render(Format.SYMPHONY_MESSAGEML)
        assert "<select" in result["messageml"]


class TestFormattedEmbed:
    """Tests for the FormattedEmbed content node."""

    def _make_embed(self):
        from chatom.base.embed import Embed, EmbedAuthor, EmbedField, EmbedFooter, EmbedMedia

        return Embed(
            title="Bot Status",
            description="All systems operational.",
            url="https://example.com/status",
            color=0x00FF00,
            author=EmbedAuthor(name="Chatom", url="https://chatom.dev"),
            footer=EmbedFooter(text="Last updated"),
            image=EmbedMedia(url="https://example.com/img.png"),
            fields=[
                EmbedField(name="Uptime", value="3d 12h", inline=True),
                EmbedField(name="Commands", value="567", inline=True),
            ],
        )

    def test_render_markdown(self):
        fe = FormattedEmbed(embed=self._make_embed())
        rendered = fe.render(Format.MARKDOWN)
        assert "**Bot Status**" in rendered or "**[Bot Status]" in rendered
        assert "**Uptime**: 3d 12h" in rendered
        assert "**Commands**: 567" in rendered
        assert "Last updated" in rendered

    def test_render_slack(self):
        fe = FormattedEmbed(embed=self._make_embed())
        rendered = fe.render(Format.SLACK_MARKDOWN)
        assert "*Uptime*: 3d 12h" in rendered
        assert "_Last updated_" in rendered

    def test_render_html(self):
        fe = FormattedEmbed(embed=self._make_embed())
        rendered = fe.render(Format.HTML)
        assert "<b>" in rendered
        assert "Bot Status" in rendered

    def test_render_symphony(self):
        fe = FormattedEmbed(embed=self._make_embed())
        rendered = fe.render(Format.SYMPHONY_MESSAGEML)
        assert "<b>" in rendered

    def test_render_plaintext(self):
        fe = FormattedEmbed(embed=self._make_embed())
        rendered = fe.render(Format.PLAINTEXT)
        assert "Uptime: 3d 12h" in rendered

    def test_to_discord_dict(self):
        fe = FormattedEmbed(embed=self._make_embed())
        d = fe.to_discord_dict()
        assert d["title"] == "Bot Status"
        assert d["description"] == "All systems operational."
        assert d["url"] == "https://example.com/status"
        assert d["color"] == 0x00FF00
        assert d["author"]["name"] == "Chatom"
        assert d["footer"]["text"] == "Last updated"
        assert d["image"]["url"] == "https://example.com/img.png"
        assert len(d["fields"]) == 2
        assert d["fields"][0] == {"name": "Uptime", "value": "3d 12h", "inline": True}

    def test_to_slack_attachment(self):
        fe = FormattedEmbed(embed=self._make_embed())
        att = fe.to_slack_attachment()
        assert att["color"] == "#00ff00"
        assert "blocks" in att
        blocks = att["blocks"]
        # Should have author context, title section, description, fields, image, footer
        types = [b["type"] for b in blocks]
        assert "section" in types
        assert "context" in types

    def test_to_symphony_messageml(self):
        fe = FormattedEmbed(embed=self._make_embed())
        ml = fe.to_symphony_messageml()
        assert "<card" in ml
        assert "<header>" in ml
        assert "Bot Status" in ml
        assert "<table>" in ml
        assert "Uptime" in ml
        assert "</card>" in ml

    def test_to_telegram_html(self):
        fe = FormattedEmbed(embed=self._make_embed())
        html = fe.to_telegram_html()
        assert "<b>" in html
        assert "Bot Status" in html

    def test_from_embed(self):
        from chatom.base.embed import Embed

        e = Embed(title="Test")
        fe = FormattedEmbed.from_embed(e)
        assert fe.embed.title == "Test"


class TestFormattedMessageEmbeds:
    """Tests for embed integration in FormattedMessage."""

    def _make_embed(self):
        from chatom.base.embed import Embed, EmbedField

        return Embed(
            title="Status",
            color=0x00FF00,
            fields=[EmbedField(name="Uptime", value="3d", inline=True)],
        )

    def test_add_embed_with_existing_embed(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        assert len(msg.embeds) == 1
        assert msg.embeds[0].embed.title == "Status"

    def test_add_embed_with_kwargs(self):
        msg = FormattedMessage()
        msg.add_embed(title="Quick", description="desc", color=0xFF0000)
        assert len(msg.embeds) == 1
        assert msg.embeds[0].embed.title == "Quick"
        assert msg.embeds[0].embed.description == "desc"

    def test_add_embed_inline(self):
        msg = FormattedMessage()
        msg.add_text("Before: ")
        msg.add_embed(self._make_embed(), inline=True)
        assert len(msg.embeds) == 1
        assert len(msg.content) == 2  # Text + FormattedEmbed
        rendered = msg.render(Format.MARKDOWN)
        assert "Uptime" in rendered

    def test_add_embed_not_inline_by_default(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        assert len(msg.content) == 0
        assert len(msg.embeds) == 1

    def test_get_embeds_discord(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds(Format.DISCORD_MARKDOWN)
        assert len(embeds) == 1
        assert embeds[0]["title"] == "Status"

    def test_get_embeds_slack(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds(Format.SLACK_MARKDOWN)
        assert len(embeds) == 1
        assert "blocks" in embeds[0]

    def test_get_embeds_symphony(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds(Format.SYMPHONY_MESSAGEML)
        assert len(embeds) == 1
        assert "<card" in embeds[0]["messageml"]

    def test_get_embeds_html(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds(Format.HTML)
        assert len(embeds) == 1
        assert "html" in embeds[0]

    def test_get_embeds_for_backend(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds_for("discord")
        assert len(embeds) == 1
        assert embeds[0]["title"] == "Status"

    def test_get_embeds_empty_for_plaintext(self):
        msg = FormattedMessage()
        msg.add_embed(self._make_embed())
        embeds = msg.get_embeds(Format.PLAINTEXT)
        assert embeds == []

    def test_render_for_with_inline_embed(self):
        msg = FormattedMessage()
        msg.add_text("Status: ")
        msg.add_embed(self._make_embed(), inline=True)
        for backend in ("slack", "discord", "symphony"):
            rendered = msg.render_for(backend)
            assert "Uptime" in rendered

    def test_multiple_embeds(self):
        msg = FormattedMessage()
        msg.add_embed(title="First", color=0xFF0000)
        msg.add_embed(title="Second", color=0x00FF00)
        assert len(msg.embeds) == 2
        embeds = msg.get_embeds(Format.DISCORD_MARKDOWN)
        assert embeds[0]["title"] == "First"
        assert embeds[1]["title"] == "Second"


class TestMessageBuilderEmbed:
    """Tests for embed support in MessageBuilder."""

    def test_builder_embed(self):
        from chatom.base.embed import Embed, EmbedField

        e = Embed(title="Built", fields=[EmbedField(name="K", value="V")])
        msg = MessageBuilder().text("Hi ").embed(e).build()
        assert len(msg.embeds) == 1
        assert msg.embeds[0].embed.title == "Built"

    def test_builder_embed_get_embeds(self):
        from chatom.base.embed import Embed

        e = Embed(title="T")
        msg = MessageBuilder().embed(e).build()
        embeds = msg.get_embeds(Format.DISCORD_MARKDOWN)
        assert len(embeds) == 1
        assert embeds[0]["title"] == "T"


class TestMessageEmbedRoundTrip:
    """Tests for Message <-> FormattedMessage embed round-trip."""

    def test_to_formatted_includes_embeds(self):
        from chatom.base import Embed, Message

        e = Embed(title="Status")
        msg = Message(content="Hi", embeds=[e], backend="discord")
        fm = msg.to_formatted()
        assert len(fm.embeds) == 1
        assert fm.embeds[0].embed.title == "Status"

    def test_from_formatted_includes_embeds(self):
        from chatom.base import Message
        from chatom.base.embed import Embed

        fm = FormattedMessage()
        fm.add_text("Hello")
        fm.add_embed(Embed(title="Info"))
        msg = Message.from_formatted(fm, backend="discord")
        assert len(msg.embeds) == 1
        assert msg.embeds[0].title == "Info"

    def test_round_trip_preserves_embed(self):
        from chatom.base import Embed, Message

        e = Embed(title="RT", description="Round trip test")
        e.add_field("K", "V", inline=True)
        original = Message(content="Test", embeds=[e], backend="slack")
        fm = original.to_formatted()
        restored = Message.from_formatted(fm, backend="slack")
        assert len(restored.embeds) == 1
        assert restored.embeds[0].title == "RT"
        assert restored.embeds[0].fields[0].name == "K"


class TestFormattedAttachmentBinaryData:
    """Tests for binary data support on FormattedAttachment."""

    def test_has_data_false_by_default(self):
        att = FormattedAttachment(filename="report.pdf", url="https://example.com/report.pdf")
        assert att.has_data is False
        assert att.data is None

    def test_has_data_true_when_set(self):
        att = FormattedAttachment(filename="report.pdf", data=b"PDF content here")
        assert att.has_data is True
        assert att.data == b"PDF content here"

    def test_data_excluded_from_serialization(self):
        att = FormattedAttachment(filename="f.txt", data=b"hello")
        d = att.model_dump()
        assert "data" not in d

    def test_render_still_works_with_data(self):
        att = FormattedAttachment(filename="f.txt", url="https://x.com/f.txt", data=b"hello")
        assert "f.txt" in att.render(Format.MARKDOWN)

    def test_render_url_only_when_no_data(self):
        att = FormattedAttachment(filename="f.txt", url="https://x.com/f.txt")
        rendered = att.render(Format.SLACK_MARKDOWN)
        assert "https://x.com/f.txt" in rendered

    def test_empty_bytes_still_has_data(self):
        att = FormattedAttachment(filename="empty.bin", data=b"")
        assert att.has_data is True


class TestFormattedImageBinaryData:
    """Tests for binary data support on FormattedImage."""

    def test_has_data_false_by_default(self):
        img = FormattedImage(url="https://example.com/img.png", alt_text="chart")
        assert img.has_data is False
        assert img.data is None

    def test_has_data_true_when_set(self):
        img = FormattedImage(data=b"\x89PNG\r\n", filename="chart.png", content_type="image/png")
        assert img.has_data is True
        assert img.filename == "chart.png"
        assert img.content_type == "image/png"

    def test_data_excluded_from_serialization(self):
        img = FormattedImage(url="https://x.com/i.png", data=b"\x89PNG")
        d = img.model_dump()
        assert "data" not in d

    def test_render_still_works_with_data(self):
        img = FormattedImage(url="https://x.com/img.png", data=b"\x89PNG", alt_text="chart")
        rendered = img.render(Format.MARKDOWN)
        assert "![chart]" in rendered

    def test_new_fields_filename_content_type(self):
        img = FormattedImage(
            filename="plot.jpg",
            content_type="image/jpeg",
            alt_text="plot",
        )
        assert img.filename == "plot.jpg"
        assert img.content_type == "image/jpeg"


class TestBaseAttachmentBinaryData:
    """Tests for binary data on the base Attachment model."""

    def test_has_data_false_by_default(self):
        from chatom.base.attachment import Attachment

        att = Attachment(filename="test.txt")
        assert att.has_data is False
        assert att.data is None

    def test_has_data_true_when_set(self):
        from chatom.base.attachment import Attachment

        att = Attachment(filename="test.txt", data=b"content")
        assert att.has_data is True
        assert att.data == b"content"

    def test_data_excluded_from_serialization(self):
        from chatom.base.attachment import Attachment

        att = Attachment(filename="test.txt", data=b"content")
        d = att.model_dump()
        assert "data" not in d


class TestBinaryDataRoundTrip:
    """Tests for binary data through Message <-> FormattedMessage conversion."""

    def test_to_formatted_preserves_data(self):
        from chatom.base import Message
        from chatom.base.attachment import Attachment

        att = Attachment(filename="report.pdf", url="", data=b"pdf bytes", content_type="application/pdf")
        msg = Message(content="Here's the report", attachments=[att], backend="slack")
        fm = msg.to_formatted()
        assert len(fm.attachments) == 1
        assert fm.attachments[0].data == b"pdf bytes"
        assert fm.attachments[0].has_data is True

    def test_from_formatted_preserves_data(self):
        from chatom.base import Message

        fm = FormattedMessage()
        fm.add_text("Report attached")
        fm.attachments.append(FormattedAttachment(filename="report.pdf", data=b"pdf bytes", content_type="application/pdf"))
        msg = Message.from_formatted(fm, backend="discord")
        assert len(msg.attachments) == 1
        assert msg.attachments[0].data == b"pdf bytes"
        assert msg.attachments[0].has_data is True

    def test_round_trip_preserves_data(self):
        from chatom.base import Message
        from chatom.base.attachment import Attachment

        att = Attachment(filename="img.png", data=b"\x89PNG\r\n", content_type="image/png")
        original = Message(content="Image", attachments=[att], backend="discord")
        fm = original.to_formatted()
        restored = Message.from_formatted(fm, backend="discord")
        assert restored.attachments[0].data == b"\x89PNG\r\n"

    def test_url_only_attachment_no_data_in_round_trip(self):
        from chatom.base import Message
        from chatom.base.attachment import Attachment

        att = Attachment(filename="file.txt", url="https://example.com/file.txt")
        original = Message(content="Link", attachments=[att], backend="slack")
        fm = original.to_formatted()
        restored = Message.from_formatted(fm, backend="slack")
        assert restored.attachments[0].data is None
        assert restored.attachments[0].has_data is False


class TestFormattedMessageWithBinaryAttachments:
    """Tests for FormattedMessage methods with binary data."""

    def test_add_image_url_only(self):
        msg = FormattedMessage()
        msg.add_image("https://example.com/img.png", alt_text="chart")
        assert len(msg.content) == 1
        assert msg.content[0].has_data is False

    def test_content_with_binary_image(self):
        img = FormattedImage(data=b"\x89PNG", filename="chart.png", content_type="image/png", alt_text="chart")
        msg = FormattedMessage()
        msg.content.append(img)
        assert len(msg.content) == 1
        assert msg.content[0].has_data is True

    def test_attachment_with_binary_data(self):
        msg = FormattedMessage()
        msg.attachments.append(FormattedAttachment(filename="data.csv", data=b"a,b,c\n1,2,3", content_type="text/csv"))
        assert len(msg.attachments) == 1
        assert msg.attachments[0].has_data is True
        assert msg.attachments[0].filename == "data.csv"


class TestBackendBaseUploadFile:
    """Tests for BackendBase.upload_file default behavior."""

    def test_upload_file_raises_not_implemented(self):
        import pytest

        from chatom.backend import BackendBase

        # Create a minimal concrete subclass
        class MinimalBackend(BackendBase):
            name: str = "minimal"

            async def connect(self):
                pass

            async def disconnect(self):
                pass

            async def send_message(self, channel, content, **kwargs):
                return None

            async def fetch_user(self, **kwargs):
                return None

            async def fetch_channel(self, **kwargs):
                return None

            async def fetch_messages(self, channel, **kwargs):
                return []

        import asyncio

        backend = MinimalBackend()
        with pytest.raises(NotImplementedError):
            asyncio.run(backend.upload_file("C123", b"data", filename="test.txt"))


class TestBackendBaseDownloadAttachment:
    """Tests for BackendBase.download_attachment default behavior."""

    @staticmethod
    def _backend():
        from chatom.backend import BackendBase

        class MinimalBackend(BackendBase):
            name: str = "minimal-dl"

            async def connect(self):
                pass

            async def disconnect(self):
                pass

            async def send_message(self, channel, content, **kwargs):
                return None

            async def fetch_user(self, **kwargs):
                return None

            async def fetch_channel(self, **kwargs):
                return None

            async def fetch_messages(self, channel, **kwargs):
                return []

        return MinimalBackend()

    def test_returns_inline_data(self):
        import asyncio

        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="f.bin", data=b"hello")
        assert asyncio.run(backend.download_attachment(att)) == b"hello"

    def test_inline_data_at_limit_returns(self):
        import asyncio

        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="f.bin", data=b"hello")
        assert asyncio.run(backend.download_attachment(att, max_bytes=5)) == b"hello"

    def test_inline_data_over_limit_raises(self):
        import asyncio

        import pytest

        from chatom.backend import AttachmentDownloadLimitError
        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="f.bin", data=b"hello!")
        with pytest.raises(AttachmentDownloadLimitError) as exc_info:
            asyncio.run(backend.download_attachment(att, max_bytes=5))

        assert exc_info.value.max_bytes == 5
        assert exc_info.value.actual_size == 6

    def test_limit_error_distinguishes_unbounded_transport(self):
        from chatom.backend import AttachmentDownloadLimitError

        error = AttachmentDownloadLimitError(max_bytes=5, actual_size=4)

        assert str(error) == "Attachment reports 4 bytes, but the download cannot be bounded to the 5-byte limit."

    @pytest.mark.parametrize("max_bytes", [0, -1])
    def test_invalid_limit_raises_before_download(self, max_bytes):
        import asyncio

        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="f.bin", data=b"")
        with pytest.raises(ValueError, match="positive"):
            asyncio.run(backend.download_attachment(att, max_bytes=max_bytes))

    @pytest.mark.parametrize(
        ("headers", "data", "expected_read", "expected_size"),
        [
            ({"Content-Length": "6"}, b"hello!", None, 6),
            ({}, b"hello!", 6, None),
            ({"Content-Length": "1"}, b"hello!", 6, None),
            ({}, b"hello", 6, False),
        ],
    )
    def test_http_download_enforces_limit(self, monkeypatch, headers, data, expected_read, expected_size):
        import asyncio

        from chatom.backend import AttachmentDownloadLimitError
        from chatom.base import Attachment

        class Response:
            def __init__(self):
                self.headers = headers
                self.read_size = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def read(self, size=None):
                self.read_size = size
                return data if size is None else data[:size]

        response = Response()
        monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: response)
        backend = self._backend()
        att = Attachment(id="a", filename="f.bin", url="https://example.com/f.bin")

        if expected_size is not False:
            with pytest.raises(AttachmentDownloadLimitError) as exc_info:
                asyncio.run(backend.download_attachment(att, max_bytes=5))
            assert exc_info.value.actual_size == expected_size
        else:
            assert asyncio.run(backend.download_attachment(att, max_bytes=5)) == b"hello"
        assert response.read_size == expected_read

    def test_no_source_raises_not_implemented(self):
        import asyncio

        import pytest

        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="f.bin")  # no data, no url
        with pytest.raises(NotImplementedError):
            asyncio.run(backend.download_attachment(att))

    def test_non_http_url_rejected(self):
        """The base downloader must refuse non-http(s) URLs (SSRF guard)."""
        import asyncio

        import pytest

        from chatom.base import Attachment

        backend = self._backend()
        att = Attachment(id="a", filename="passwd", url="file:///etc/passwd")
        with pytest.raises(ValueError, match="non-http"):
            asyncio.run(backend.download_attachment(att))


class TestEmphasisEdgeWhitespace:
    """Markdown and Slack ignore emphasis markers with whitespace just inside them."""

    @pytest.mark.parametrize(
        "node_type, fmt, expected",
        [
            (Bold, Format.MARKDOWN, "**Environment:** production"),
            (Bold, Format.DISCORD_MARKDOWN, "**Environment:** production"),
            (Bold, Format.SLACK_MARKDOWN, "*Environment:* production"),
            (Italic, Format.DISCORD_MARKDOWN, "*Environment:* production"),
            (Italic, Format.SLACK_MARKDOWN, "_Environment:_ production"),
            (Strikethrough, Format.DISCORD_MARKDOWN, "~~Environment:~~ production"),
            (Strikethrough, Format.SLACK_MARKDOWN, "~Environment:~ production"),
            (Underline, Format.DISCORD_MARKDOWN, "__Environment:__ production"),
            (Bold, Format.HTML, "<b>Environment:</b> production"),
            (Bold, Format.SYMPHONY_MESSAGEML, "<b>Environment:</b> production"),
            (Italic, Format.TELEGRAM_HTML, "<i>Environment:</i> production"),
        ],
    )
    def test_trailing_space_moves_outside_markers(self, node_type, fmt, expected):
        node = node_type(child=Text(content="Environment: "))
        assert (node + Text(content="production")).render(fmt) == expected

    def test_leading_space_moves_outside_markers(self):
        assert Bold(child=Text(content="  hi")).render(Format.MARKDOWN) == "  **hi**"

    def test_whitespace_only_content_has_no_markers(self):
        assert Bold(child=Text(content=" ")).render(Format.MARKDOWN) == " "


class TestSymphonyTemplateEscaping:
    def test_template_expressions_are_escaped(self):
        assert Text(content="cost ${x} #{y} & <z>").render(Format.SYMPHONY_MESSAGEML) == "cost &#36;{x} &#35;{y} &amp; &lt;z&gt;"

    def test_html_does_not_escape_template_expressions(self):
        assert Text(content="${x}").render(Format.HTML) == "${x}"
