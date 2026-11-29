"""Split message content that is too long to send as one message."""

import re

__all__ = ("split_content",)

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_PRE_OPEN = re.compile(r"<pre\b[^>]*>(?:<code\b[^>]*>)?")
_PRE_CLOSE = re.compile(r"</pre>")

# An open code block: the text that reopens it, the text that closes it, and
# whether it is an HTML <pre> block (joined inline) or a Markdown fence (its own line).
_Block = tuple[str, str, bool]


def _block_after(line: str, block: _Block | None) -> _Block | None:
    """Return the code block still open after ``line``."""
    if block is not None and not block[2]:
        return None if line.strip() == block[1] else block
    fence = _FENCE.match(line)
    if block is None and fence:
        return (line, fence.group(1), False)
    opens = list(_PRE_OPEN.finditer(line))
    closes = list(_PRE_CLOSE.finditer(line))
    if opens and (not closes or opens[-1].start() > closes[-1].start()):
        opener = opens[-1].group(0)
        return (opener, "</code></pre>" if "<code" in opener else "</pre>", True)
    if closes:
        return None
    return block


def _opener(block: _Block | None) -> str:
    return "" if block is None else block[0]


def _closer(block: _Block | None) -> str:
    if block is None:
        return ""
    return block[1] if block[2] else "\n" + block[1]


def _join(current: str, line: str, block: _Block | None) -> str:
    if not current:
        return line
    if block is not None and block[2] and current == block[0]:
        return current + line
    return current + "\n" + line


def split_content(content: str, limit: int) -> list[str]:
    """Split ``content`` into pieces of at most ``limit`` characters.

    Splits at line breaks, and inside a line only when the line alone is longer
    than ``limit``, preferring a space. A Markdown code fence or an HTML
    ``<pre>`` block cut by a split is closed at the end of one piece and
    reopened at the start of the next, so each piece renders on its own.
    """
    if len(content) <= limit:
        return [content]

    pieces: list[str] = []
    current = ""
    block: _Block | None = None
    for line in content.split("\n"):
        after = _block_after(line, block)
        while True:
            candidate = _join(current, line, block)
            if len(candidate) + len(_closer(after)) <= limit:
                current = candidate
                break
            if current.strip() and current != _opener(block):
                pieces.append(current + _closer(block))
                current = _opener(block)
                continue
            room = max(limit - len(_join(current, "", block)) - len(_closer(block)), 1)
            space = line.rfind(" ", 0, room)
            cut = space + 1 if space > 0 else room
            pieces.append(_join(current, line[:cut], block) + _closer(block))
            current = _opener(block)
            line = line[cut:]
            if not line:
                current = _opener(after)
                break
        block = after
    if current.strip() and current != _opener(block):
        pieces.append(current)
    return pieces
