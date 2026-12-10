"""Parsing each backend's markup into chatom text nodes."""

import time

from chatom.format import Format, Spoiler, Text, convert_format, parse_markdown, parse_markup, render_safe_html


def R(text: str, fmt: str) -> str:
    return render_safe_html(parse_markup(text, fmt))


def test_spoiler_renders_per_format():
    node = Spoiler(child=Text(content="secret"))
    assert node.render(Format.DISCORD_MARKDOWN) == "||secret||"
    assert node.render(Format.TELEGRAM_HTML) == "<tg-spoiler>secret</tg-spoiler>"
    assert node.render(Format.PLAINTEXT) == "secret"


def test_markdown_link_keeps_formatted_text():
    assert convert_format("[**bold** text](http://x)", "markdown", "plaintext").strip() == "bold text (http://x)"


def test_markdown_table_cell_keeps_formatted_text():
    out = parse_markdown("| a |\n|---|\n| ~~s~~ x |").render(Format.PLAINTEXT)
    assert "s x" in out


def test_markdown_image_keeps_formatted_alt_text():
    assert "big cat" in convert_format("![**big** cat](http://x/c.png)", "markdown", "plaintext")


def test_zulip_mentions():
    assert R("hi @**Ann Lee**", "markdown") == '<p>hi <span class="chatom-mention">@Ann Lee</span></p>'
    assert '<span class="chatom-mention">@Ann</span>' in R("@_**Ann|42**", "markdown")
    assert '<span class="chatom-channel">#ops</span>' in R("see #**ops**", "markdown")
    assert '<span class="chatom-channel">#ops&gt;deploys</span>' in R("#**ops>deploys**", "markdown")


def test_zulip_mention_inside_code_stays_literal():
    assert "<code>@**Ann**</code>" in R("`@**Ann**`", "markdown")


def test_discord_extras():
    out = R("__u__ ||s|| <@123> <@!124> <@&9> <#55> <:blob:77> **b**", "discord-markdown")
    assert "<u>u</u>" in out and '<span class="chatom-spoiler">s</span>' in out
    assert '<span class="chatom-mention">@123</span>' in out and '<span class="chatom-mention">@124</span>' in out
    assert '<span class="chatom-mention">@9</span>' in out and '<span class="chatom-channel">#55</span>' in out
    assert '<span class="chatom-emoji">:blob:</span>' in out and "<strong>b</strong>" in out


def test_parse_markdown_unchanged_for_plain_markdown():
    assert parse_markup("**x**", "markdown") == parse_markdown("**x**")


def test_slack_inline_formatting():
    assert R("*b* _i_ ~s~ `c`", "slack-markdown") == "<strong>b</strong> <em>i</em> <s>s</s> <code>c</code>"


def test_slack_links_and_mentions():
    out = R("<https://e.com|notes> <https://e.com> <@U1> <#C1|ops> <!here> <!subteam^S1|@devs> :tada:", "slack-markdown")
    assert '<a href="https://e.com">notes</a>' in out and '<a href="https://e.com">https://e.com</a>' in out
    assert '<span class="chatom-mention">@U1</span>' in out and '<span class="chatom-channel">#ops</span>' in out
    assert '<span class="chatom-mention">@here</span>' in out and '<span class="chatom-mention">@devs</span>' in out
    assert '<span class="chatom-emoji">:tada:</span>' in out


def test_slack_blocks():
    out = R("> quoted\nline\n```\n*not bold*\n```", "slack-markdown")
    assert out.startswith("<blockquote>quoted</blockquote>")
    assert "<pre><code>*not bold*</code></pre>" in out


def test_slack_entities_decode_once():
    assert R("&lt;b&gt; &amp;lt;", "slack-markdown") == "&lt;b&gt; &amp;lt;"


def test_slack_literal_markers():
    assert R("2*3*4 snake_case_name a * b", "slack-markdown") == "2*3*4 snake_case_name a * b"


def test_slack_newlines_are_breaks():
    assert R("a\nb", "slack-markdown") == "a<br>b"


def test_slack_formatting_nests_and_keeps_mentions():
    assert R("*bold <@U1> _it_*", "slack-markdown") == '<strong>bold <span class="chatom-mention">@U1</span> <em>it</em></strong>'


def test_html_formatting():
    out = R("<p><b>b</b> <em>i</em> <u>u</u> <del>s</del> <code>c</code></p><ul><li>one</li></ul><pre>x&lt;y</pre>", "html")
    assert out == "<p><strong>b</strong> <em>i</em> <u>u</u> <s>s</s> <code>c</code></p><ul><li>one</li></ul><pre><code>x&lt;y</code></pre>"


def test_matrix_mentions_and_reply():
    out = R(
        '<mx-reply><blockquote>old</blockquote></mx-reply><a href="https://matrix.to/#/@ann:x.org">Ann</a> '
        '<a href="https://matrix.to/#/#ops:x.org">ops</a>',
        "html",
    )
    assert "old" not in out
    assert '<span class="chatom-mention">@Ann</span>' in out and '<span class="chatom-channel">#ops</span>' in out


def test_telegram_mentions_and_spoilers():
    out = R('<a href="tg://user?id=5">Ann</a> <tg-spoiler>s</tg-spoiler> <span class="tg-spoiler">t</span>', "telegram-html")
    assert '<span class="chatom-mention">@Ann</span>' in out
    assert '<span class="chatom-spoiler">s</span>' in out and '<span class="chatom-spoiler">t</span>' in out


def test_symphony_entities():
    out = R(
        '<messageML>Hi <mention uid="123"/> <mention email="a@b.c"/> <hash tag="ops"/> <cash tag="AAPL"/> &#36;{x}</messageML>',
        "symphony-messageml",
    )
    assert '<span class="chatom-mention">@123</span>' in out and '<span class="chatom-mention">@a@b.c</span>' in out
    assert "#ops" in out and "$AAPL" in out and "${x}" in out and "messageML" not in out


def test_html_drops_script_and_images_become_links():
    out = R('<script>alert(1)</script><style>p{}</style><img src="https://e.com/c.png" alt="cat" onerror="x()">', "html")
    assert "alert" not in out and "p{}" not in out
    assert out == '<a href="https://e.com/c.png">cat</a>'


def test_html_unknown_tags_keep_text():
    assert R("<card><header>Title</header><body>Body</body></card>", "symphony-messageml") == "TitleBody"


def test_html_misnested_and_unclosed_keep_text():
    out = R("<b><i>x</b></i> <b>open", "html")
    assert "x" in out and "open" in out
    assert out.count("<strong>") == out.count("</strong>") and out.count("<em>") == out.count("</em>")


def test_html_entities_decode_once():
    assert R("&lt;b&gt; &amp;lt;", "html") == "&lt;b&gt; &amp;lt;"


def test_html_tables_and_line_breaks():
    out = R("a<br/>b<table><tr><th>h</th></tr><tr><td>1</td></tr></table>", "html")
    assert out == "a<br>b<table><thead><tr><th>h</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>"


def test_irc_control_codes():
    assert R("\x02b\x02 \x1di\x1d \x1fu\x1f \x1es\x1e \x11c\x11", "plaintext") == ("<strong>b</strong> <em>i</em> <u>u</u> <s>s</s> <code>c</code>")


def test_irc_colors_stripped_and_reset_closes():
    assert R("\x0304,01red\x03 \x02bold\x0f plain", "plaintext") == "red <strong>bold</strong> plain"


def test_irc_text_is_escaped_with_breaks():
    assert R("<b>not bold</b>\nnext", "plaintext") == "&lt;b&gt;not bold&lt;/b&gt;<br>next"


def test_irc_overlapping_codes_keep_text():
    assert R("\x02a\x1db\x02c\x1d", "plaintext") == "<strong>a<em>b</em></strong><em>c</em>"


def test_telegram_newlines_are_breaks():
    assert R("<b>a</b>\nb", "telegram-html") == "<strong>a</strong><br>b"
    assert R("<pre>x\ny</pre>", "telegram-html") == "<pre><code>x\ny</code></pre>"


def test_matrix_newlines_are_not_breaks():
    assert "<br>" not in R("<p>a</p>\n<p>b</p>", "html")


def test_slack_long_lines_parse_quickly_without_deep_recursion():
    start = time.monotonic()
    assert R("*a* " * 5000, "slack-markdown").count("<strong>a</strong>") == 5000
    assert R("*x " * 20000, "slack-markdown").count("*x") == 20000
    assert time.monotonic() - start < 5


def test_html_deep_nesting_keeps_text():
    for tag in ("b", "div", "blockquote", "span"):
        assert "deep" in R(f"<{tag}>" * 2000 + "deep", "html")


def test_matrix_plain_text_keeps_newlines():
    # Matrix sends content with no tags or entities as a plain body, where newlines show
    assert R("line1\nline2", "html") == "line1<br>line2"


def test_html_newline_between_tags_is_a_space():
    assert R("<messageML>\n<b>Alert:</b>\n<i>disk full</i>\n</messageML>", "symphony-messageml") == " <strong>Alert:</strong> <em>disk full</em> "
