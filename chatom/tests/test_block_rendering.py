"""Tests for line breaks around block nodes and for tables on platforms without them."""

import pytest

from chatom.format import Bold, CodeBlock, Format, FormattedMessage, Heading, OrderedList, Paragraph, Quote, Span, Table, Text, UnorderedList
from chatom.format.text import ListItem


def _status_message() -> FormattedMessage:
    message = FormattedMessage()
    message.content.append(Bold(child=Text(content="Bot Status")))
    message.content.append(Table.from_dict_list([{"Metric": "Host", "Value": "nuc2"}], columns=["Metric", "Value"]))
    return message


def _sequence() -> FormattedMessage:
    message = FormattedMessage()
    message.content.extend(
        [
            Text(content="intro"),
            Heading(child=Text(content="H"), level=2),
            UnorderedList(items=[ListItem(child=Text(content="li"))]),
            CodeBlock(content="one"),
            CodeBlock(content="two"),
            Text(content="outro"),
        ]
    )
    return message


class TestBlockSeparation:
    def test_markdown_table_has_a_blank_line_on_each_side(self):
        message = _status_message()
        message.content.append(Text(content="outro"))
        assert message.render(Format.MARKDOWN) == "**Bot Status**\n\n| Metric | Value |\n|--------|-------|\n| Host   | nuc2  |\n\noutro"

    @pytest.mark.parametrize(
        "fmt, expected",
        [
            (Format.MARKDOWN, "intro\n## H\n\n- li\n\n```\none\n```\n```\ntwo\n```\noutro"),
            (Format.DISCORD_MARKDOWN, "intro\n## H\n- li\n```\none\n```\n```\ntwo\n```\noutro"),
            (Format.SLACK_MARKDOWN, "intro\n*H*\n- li\n```\none\n```\n```\ntwo\n```\noutro"),
            (Format.TELEGRAM_HTML, "intro\n<b>H</b>\n- li\n<pre>one</pre>\n<pre>two</pre>\noutro"),
            (Format.PLAINTEXT, "intro\nH\n• li\none\ntwo\noutro"),
        ],
    )
    def test_blocks_start_on_their_own_line_in_text_formats(self, fmt, expected):
        assert _sequence().render(fmt) == expected

    @pytest.mark.parametrize("fmt", [Format.HTML, Format.SYMPHONY_MESSAGEML])
    def test_markup_formats_add_no_line_breaks(self, fmt):
        assert "\n" not in _sequence().render(fmt)

    def test_existing_line_break_is_not_doubled(self):
        message = FormattedMessage()
        message.content.extend([Paragraph(children=[Text(content="para")]), Heading(child=Text(content="H"))])
        assert message.render(Format.MARKDOWN) == "para\n# H\n"

    def test_inline_nodes_still_join_directly(self):
        assert Span(children=[Text(content="a"), Bold(child=Text(content="b")), Text(content="c")]).render(Format.MARKDOWN) == "a**b**c"

    def test_span_separates_a_block_child(self):
        assert Span(children=[Text(content="a"), CodeBlock(content="b")]).render(Format.MARKDOWN) == "a\n```\nb\n```"


class TestListsAndQuotes:
    def test_markdown_list_ends_before_the_next_line(self):
        # Without the blank line, Markdown reads the heading after a list as part of its last item.
        message = FormattedMessage()
        message.content.extend(
            [Bold(child=Text(content="A")), UnorderedList(items=[ListItem(child=Text(content="x"))]), Bold(child=Text(content="B"))]
        )
        assert message.render(Format.MARKDOWN) == "**A**\n\n- x\n\n**B**"

    @pytest.mark.parametrize(
        "fmt, expected",
        [
            # A list is spaced in Markdown, which makes the outer item loose but keeps the nesting.
            (Format.MARKDOWN, "1. one\n\n   - a\n   - b\n2. two"),
            (Format.DISCORD_MARKDOWN, "1. one\n   - a\n   - b\n2. two"),
            (Format.SLACK_MARKDOWN, "1. one\n   - a\n   - b\n2. two"),
            (Format.TELEGRAM_HTML, "1. one\n   - a\n   - b\n2. two"),
            (Format.PLAINTEXT, "1. one\n   • a\n   • b\n2. two"),
        ],
    )
    def test_nested_list_is_indented_under_its_item(self, fmt, expected):
        nested = UnorderedList(items=[ListItem(child=Text(content="a")), ListItem(child=Text(content="b"))])
        items = [ListItem(child=Span(children=[Text(content="one"), nested])), ListItem(child=Text(content="two"))]
        assert OrderedList(items=items).render(fmt) == expected

    @pytest.mark.parametrize("fmt", [Format.MARKDOWN, Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN])
    def test_quote_has_no_trailing_empty_line(self, fmt):
        quote = Quote(child=Paragraph(children=[Text(content="one\n\ntwo")]))
        assert quote.render(fmt) == "> one\n>\n> two"


class TestTablesWithoutTableSupport:
    @pytest.mark.parametrize("fmt", [Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN])
    def test_table_renders_as_code_block(self, fmt):
        rendered = Table.from_data(data=[["a", 1]], headers=["k", "v"]).render(fmt)
        assert rendered == "```\nk | v\n--+--\na | 1\n```"

    def test_discord_status_message(self):
        assert _status_message().render(Format.DISCORD_MARKDOWN) == "**Bot Status**\n```\nMetric | Value\n-------+------\nHost   | nuc2 \n```"


def test_html_table_escapes_cell_text():
    table = Table.from_data(data=[["Mets <&>"]], headers=["<Name>"], caption="A & B")
    assert table.render(Format.HTML) == (
        "<table><caption>A &amp; B</caption><thead><tr><th>&lt;Name&gt;</th></tr></thead><tbody><tr><td>Mets &lt;&amp;&gt;</td></tr></tbody></table>"
    )
