"""Tests for splitting content too long to send as one message."""

import pytest

from chatom.backend import BackendBase
from chatom.backend.split import split_content
from chatom.base import BackendCapabilities, Channel, Embed, EmbedField, Message
from chatom.discord.testing import MockDiscordBackend
from chatom.format import ComponentContainer, Format
from chatom.irc.testing import MockIRCBackend
from chatom.symphony import SymphonyBackend


class TestSplitContent:
    def test_short_content_is_one_piece(self):
        assert split_content("hello\nworld", 100) == ["hello\nworld"]

    def test_splits_at_line_breaks(self):
        lines = [f"line {i}" for i in range(50)]
        pieces = split_content("\n".join(lines), 40)
        assert len(pieces) > 1
        assert all(len(piece) <= 40 for piece in pieces)
        assert "\n".join(pieces).split("\n") == lines

    def test_long_line_is_cut_at_a_space(self):
        pieces = split_content("word " * 30, 32)
        assert all(len(piece) <= 32 for piece in pieces)
        assert all(not piece.startswith(" ") for piece in pieces)
        assert "".join(pieces) == "word " * 30

    def test_line_without_spaces_is_cut_at_the_limit(self):
        assert split_content("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]

    def test_markdown_fence_is_closed_and_reopened(self):
        content = "Logs:\n```python\n" + "\n".join(f"entry {i}" for i in range(40)) + "\n```\ndone"
        pieces = split_content(content, 60)
        assert len(pieces) > 2
        for piece in pieces:
            assert len(piece) <= 60
            assert piece.count("```") % 2 == 0
        assert pieces[1].startswith("```python\n")
        assert pieces[-1].endswith("done")

    def test_html_pre_block_is_closed_and_reopened(self):
        content = '<b>Logs</b>\n<pre><code class="language-text">' + "\n".join(f"entry {i}" for i in range(40)) + "</code></pre>\nend"
        pieces = split_content(content, 80)
        assert len(pieces) > 2
        for piece in pieces:
            assert len(piece) <= 80
            assert piece.count("<pre>") + piece.count("<pre ") == piece.count("</pre>")
        assert pieces[1].startswith('<pre><code class="language-text">entry')

    def test_plain_pre_block_is_closed_with_pre_only(self):
        pieces = split_content("<pre>" + "\n".join("row" for _ in range(30)) + "</pre>", 40)
        assert all(piece.startswith("<pre>") and piece.endswith("</pre>") for piece in pieces)
        assert "</code>" not in "".join(pieces)


class _RecordingBackend(BackendBase):
    name = "recording"
    display_name = "Recording"
    capabilities: BackendCapabilities | None = BackendCapabilities(max_message_length=20)

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def fetch_user(self, identifier=None, **kwargs):
        return None

    async def fetch_channel(self, identifier=None, **kwargs):
        return Channel(id=str(identifier))

    async def fetch_messages(self, channel, **kwargs):
        return []

    async def _send_message(self, channel, content, **kwargs):
        self.__dict__.setdefault("calls", []).append((content, kwargs))
        return Message(id=str(len(self.__dict__["calls"])), content=content)


class TestSendMessage:
    @pytest.mark.asyncio
    async def test_short_message_passes_kwargs_through(self):
        backend = _RecordingBackend()
        sent = await backend.send_message("C1", "short", reply_to="M0", embeds=["e"])
        assert backend.calls == [("short", {"reply_to": "M0", "embeds": ["e"]})]
        assert sent.id == "1"

    @pytest.mark.asyncio
    async def test_long_message_is_sent_in_pieces(self):
        backend = _RecordingBackend()
        content = "\n".join(f"line {i}" for i in range(10))
        sent = await backend.send_message("C1", content, reply_to="M0", thread="T1", embeds=["e"])
        assert len(backend.calls) > 1
        assert all(len(piece) <= 20 for piece, _ in backend.calls)
        assert backend.calls[0][1] == {"thread": "T1", "reply_to": "M0"}
        assert all(kwargs == {"thread": "T1"} for _, kwargs in backend.calls[1:-1])
        assert backend.calls[-1][1] == {"thread": "T1", "embeds": ["e"]}
        assert sent.id == "1"

    @pytest.mark.asyncio
    async def test_backend_without_capabilities_sends_one_message(self):
        backend = _RecordingBackend(capabilities=None)
        await backend.send_message("C1", "x" * 100)
        assert len(backend.calls) == 1


class TestBackendSplitting:
    @pytest.mark.asyncio
    async def test_discord_splits_at_its_2000_character_limit(self):
        backend = MockDiscordBackend()
        backend.add_mock_channel(id="123", name="general")
        await backend.connect()
        content = "**Bot Commands Help**\n" + "\n".join(f"- `/command{i}` **Command**: does thing {i}." for i in range(60))
        assert len(content) > 2000
        await backend.send_message("123", content)
        sent = backend.sent_messages
        assert len(sent) == 2
        assert all(len(message.content) <= 2000 for message in sent)
        assert "\n".join(message.content for message in sent) == content

    def test_irc_sends_content_whole(self):
        assert MockIRCBackend().split_content("x " * 500) == ["x " * 500]

    def test_symphony_sends_content_whole(self):
        content = "<messageML>" + "a\n" * 30000 + "</messageML>"
        assert SymphonyBackend().split_content(content) == [content]


def test_matrix_limit_leaves_room_in_a_matrix_event():
    from chatom.base import MATRIX_CAPABILITIES

    # body and formatted_body both carry the text inside a 65536-byte event
    assert 4000 < MATRIX_CAPABILITIES.max_message_length * 2 < 65536


class TestEmbedsAndComponents:
    """Arguments of send_message that only some backends take as they are."""

    EMBED = Embed(title="Status", description="CPU & memory", fields=[EmbedField(name="Host", value="<db1>")])

    @staticmethod
    def _backend(fmt: Format) -> _RecordingBackend:
        backend = _RecordingBackend()
        backend.__dict__["capabilities"] = BackendCapabilities(max_message_length=4000)
        backend.__class__ = type("Recording", (_RecordingBackend,), {"format": fmt})
        return backend

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fmt", "expected"),
        [
            (Format.MARKDOWN, "Report\n\n**Status**\nCPU & memory\n**Host**: <db1>"),
            (Format.PLAINTEXT, "Report\n\nStatus\nCPU & memory\nHost: <db1>"),
            (Format.TELEGRAM_HTML, "Report\n\n<b>Status</b>\nCPU &amp; memory\n<b>Host</b>: &lt;db1&gt;"),
            (Format.HTML, "Report<br/><br/><b>Status</b><br/>CPU &amp; memory<br/><b>Host</b>: &lt;db1&gt;"),
            (
                Format.SYMPHONY_MESSAGEML,
                (
                    'Report<card accent="tempo-bg-color--blue"><header>Status</header><body><p>CPU &amp; memory</p>'
                    "<table><thead><tr><td>Field</td><td>Value</td></tr></thead><tbody><tr><td>Host</td><td>&lt;db1&gt;</td></tr></tbody></table>"
                    "</body></card>"
                ),
            ),
        ],
    )
    async def test_embed_is_sent_as_text_where_the_backend_has_no_embeds(self, fmt, expected):
        backend = self._backend(fmt)
        await backend.send_message("C1", "Report", embeds=[self.EMBED])
        assert backend.calls == [(expected, {})]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fmt", [Format.SLACK_MARKDOWN, Format.DISCORD_MARKDOWN])
    async def test_embed_is_left_to_a_backend_that_shows_embeds(self, fmt):
        backend = self._backend(fmt)
        await backend.send_message("C1", "Report", embeds=[self.EMBED])
        assert backend.calls == [("Report", {"embeds": [self.EMBED]})]

    @pytest.mark.asyncio
    async def test_components_are_rendered_for_the_backend(self):
        buttons = ComponentContainer(form_id="poll").add_button("Go", "go")

        symphony, discord, slack = (self._backend(fmt) for fmt in (Format.SYMPHONY_MESSAGEML, Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN))
        for backend in (symphony, discord, slack):
            await backend.send_message("C1", "Deploy?", components=buttons)
        rendered = self._backend(Format.DISCORD_MARKDOWN)
        await rendered.send_message("C1", "Deploy?", components=buttons.render(Format.DISCORD_MARKDOWN))

        assert symphony.calls == [('Deploy?\n<form id="poll"><button name="go" >Go</button></form>', {})]
        assert discord.calls == rendered.calls == [("Deploy?", {"components": buttons.render(Format.DISCORD_MARKDOWN)})]
        [(content, kwargs)] = slack.calls
        assert content == "Deploy?"
        assert [block["type"] for block in kwargs["blocks"]] == ["section", "actions"]
