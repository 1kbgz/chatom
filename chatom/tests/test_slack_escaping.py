"""Tests for escaping text sent to Slack and unescaping text received from it."""

import pytest

from chatom.format import Code, CodeBlock, Format, FormattedMessage, Link, Table, Text
from chatom.slack.message import SlackMessage, unescape_slack


@pytest.mark.parametrize(
    "node,expected",
    [
        (Text(content="a < b & c > d"), "a &lt; b &amp; c &gt; d"),
        (Code(content="x<y"), "`x&lt;y`"),
        (CodeBlock(content="if a < b && c:"), "```\nif a &lt; b &amp;&amp; c:\n```"),
        (Link(text="Q&A <now>", url="https://example.com/?a=1&b=2"), "<https://example.com/?a=1&b=2|Q&amp;A &lt;now&gt;>"),
        (Table.from_data(data=[["<x>"]], headers=["h"]), "```\nh  \n---\n&lt;x&gt;\n```"),
    ],
)
def test_slack_output_escapes_markup_characters(node, expected):
    assert node.render(Format.SLACK_MARKDOWN) == expected


def test_other_markdown_formats_are_unchanged():
    assert Text(content="a < b").render(Format.DISCORD_MARKDOWN) == "a < b"
    assert Code(content="x<y").render(Format.MARKDOWN) == "`x<y`"


@pytest.mark.parametrize(
    "received,expected",
    [
        ("a &lt; b &amp;&amp; c &gt; d", "a < b && c > d"),
        ("<@U123> hi &lt;there&gt;", "<@U123> hi <there>"),
        ("<https://example.com/?a=1&amp;b=2|site>", "<https://example.com/?a=1&b=2|site>"),
        ("&amp;lt;", "&lt;"),
    ],
)
def test_unescape_keeps_slack_markup_and_restores_typed_characters(received, expected):
    assert unescape_slack(received) == expected


def test_text_round_trips_through_slack():
    sent = FormattedMessage(content=[Text(content="1 < 2 & 3 > 2")]).render(Format.SLACK_MARKDOWN)
    assert unescape_slack(sent) == "1 < 2 & 3 > 2"


def test_messages_from_the_api_are_unescaped():
    message = SlackMessage.from_api_response({"ts": "1.0", "text": "a &lt; b", "channel": "C1", "user": "U1"})
    assert message.content == "a < b"
    assert message.text == "a < b"
