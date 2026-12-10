"""Safe HTML output: a fixed set of tags, with everything else escaped."""

import re

import pytest

from chatom import Attachment, Embed, EmbedField, Message, User
from chatom.format import (
    SAFE_HTML_TAGS,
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
    Spoiler,
    Strikethrough,
    Text,
    Underline,
    UnorderedList,
    UserMention,
    message_to_safe_html,
    parse_markdown,
    render_safe_html,
)
from chatom.format.text import Raw


def test_escapes_text():
    assert render_safe_html(Text(content='<b>"x"</b> & y')) == "&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; y"


def test_formatting_tags():
    doc = Document(children=[Paragraph(children=[Bold(child=Text(content="hi")), Text(content=" "), Code(content="<x>")])])
    assert render_safe_html(doc) == "<p><strong>hi</strong> <code>&lt;x&gt;</code></p>"


def test_inline_and_block_tags():
    t = Text(content="x")
    assert render_safe_html(Italic(child=t)) == "<em>x</em>"
    assert render_safe_html(Strikethrough(child=t)) == "<s>x</s>"
    assert render_safe_html(Underline(child=t)) == "<u>x</u>"
    assert render_safe_html(Quote(child=t)) == "<blockquote>x</blockquote>"
    assert render_safe_html(Heading(child=t, level=2)) == "<h2>x</h2>"
    assert render_safe_html(LineBreak()) == "<br>"
    assert render_safe_html(HorizontalRule()) == "<hr>"
    assert render_safe_html(UnorderedList(items=[ListItem(child=t)])) == "<ul><li>x</li></ul>"
    assert render_safe_html(OrderedList(items=[ListItem(child=t), ListItem(child=t)])) == "<ol><li>x</li><li>x</li></ol>"


def test_table():
    out = render_safe_html(parse_markdown("| a | b |\n|---|---|\n| 1 | <2> |"))
    assert out == "<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td>&lt;2&gt;</td></tr></tbody></table>"


def test_code_block_has_no_language_attribute():
    assert render_safe_html(CodeBlock(content="a<b", language="py")) == "<pre><code>a&lt;b</code></pre>"


def test_links_only_for_safe_schemes():
    assert render_safe_html(Link(text="ok", url="https://e.com/?a=1&b=2")) == '<a href="https://e.com/?a=1&amp;b=2">ok</a>'
    assert render_safe_html(Link(text="bad", url="javascript:alert(1)")) == "bad"
    assert render_safe_html(Link(text="bad", url=" JaVaScRiPt:alert(1)")) == "bad"
    assert render_safe_html(Link(text="mail", url="mailto:a@b.c")) == '<a href="mailto:a@b.c">mail</a>'


def test_mentions_emoji_spoiler_are_classed_spans():
    assert render_safe_html(UserMention(user_id="U1", display_name="Ann")) == '<span class="chatom-mention">@Ann</span>'
    assert render_safe_html(UserMention(user_id="U1")) == '<span class="chatom-mention">@U1</span>'
    assert render_safe_html(ChannelMention(channel_id="C1", display_name="ops")) == '<span class="chatom-channel">#ops</span>'
    assert render_safe_html(Emoji(name="tada", unicode="🎉")) == "🎉"
    assert render_safe_html(Emoji(name="party")) == '<span class="chatom-emoji">:party:</span>'
    assert render_safe_html(Spoiler(child=Text(content="s"))) == '<span class="chatom-spoiler">s</span>'


def test_raw_and_unknown_nodes_are_escaped_text():
    assert render_safe_html(Raw(content="<script>x</script>")) == "&lt;script&gt;x&lt;/script&gt;"


def test_empty_document_is_empty_string():
    assert render_safe_html(Document(children=[])) == ""


def test_message_uses_content_not_formatted_content():
    msg = Message(backend="slack", content="*real*", formatted_content="harmless")
    assert message_to_safe_html(msg) == "<strong>real</strong>"


def test_message_fills_mention_names():
    msg = Message(backend="slack", content="hi <@U1>", mentions=[User(id="U1", name="Ann")])
    assert message_to_safe_html(msg) == 'hi <span class="chatom-mention">@Ann</span>'


def test_message_attachments_and_embeds():
    msg = Message(
        backend="discord",
        content="x",
        attachments=[Attachment(filename="a.txt", url="https://e.com/a.txt"), Attachment(filename="b.bin", url="file:///etc/passwd")],
        embeds=[Embed(title="T", url="https://e.com", description="**d**", fields=[EmbedField(name="k", value="v")])],
    )
    out = message_to_safe_html(msg)
    assert '<div class="chatom-attachment"><a href="https://e.com/a.txt">a.txt</a></div>' in out
    assert '<div class="chatom-attachment">b.bin</div>' in out
    assert '<div class="chatom-embed">' in out and '<a href="https://e.com">T</a>' in out and "<strong>d</strong>" in out
    assert "<div><strong>k</strong> v</div>" in out


def test_empty_content_is_empty():
    assert message_to_safe_html(Message(backend="slack", content="")) == ""
    assert message_to_safe_html(Message(backend="matrix", content="  \n ")) == ""


HOSTILE = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    '<a href="javascript:alert(1)">x</a>',
    '<a href="data:text/html,<script>">x</a>',
    "[x](javascript:alert(1))",
    "<javascript:alert(1)|x>",
    '<https://e.com/?a="b"|t<x>>',
    '[a](https://e.com/"onmouseover=alert(1))',
    '<b onclick="x()">y</b>',
    '<iframe src="https://e.com"></iframe>',
    "<svg onload=alert(1)>",
    '"><script>alert(1)</script>',
]


@pytest.mark.parametrize("backend", ["slack", "discord", "zulip", "matrix", "telegram", "symphony", "irc"])
@pytest.mark.parametrize("content", HOSTILE)
def test_hostile_content_is_inert(backend, content):
    out = message_to_safe_html(Message(backend=backend, content=content))
    assert set(re.findall(r"</?([a-zA-Z0-9-]+)", out)) <= SAFE_HTML_TAGS
    for href in re.findall(r'href="([^"]*)"', out):
        assert href.startswith(("http://", "https://", "mailto:"))
    assert not re.search(r"<[a-z0-9]+[^>]*\s(on\w+|style|src)=", out)


DEEP = ["> " * 2000 + "x", "* " * 2000 + "x", "<b>" * 2000 + "x", "*a* " * 3000 + "x", "**" * 2000 + "x", "\x02\x1d" * 2000 + "x", "[" * 2000 + "x"]


@pytest.mark.parametrize("backend", ["slack", "discord", "zulip", "matrix", "telegram", "symphony", "irc"])
def test_deep_or_long_content_renders(backend):
    for content in DEEP:
        assert "x" in message_to_safe_html(Message(backend=backend, content=content))
