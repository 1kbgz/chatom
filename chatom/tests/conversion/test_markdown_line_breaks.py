"""Tests that line breaks in Markdown survive conversion to each chat format."""

import pytest

from chatom.format import Format, convert_format

LINES = "Roses are red,\nviolets are blue."


@pytest.mark.parametrize("fmt", [Format.DISCORD_MARKDOWN, Format.SLACK_MARKDOWN, Format.TELEGRAM_HTML])
def test_single_newline_stays_a_newline_in_text_formats(fmt):
    assert convert_format(LINES, Format.MARKDOWN, fmt).strip() == LINES


@pytest.mark.parametrize("fmt", [Format.HTML, Format.SYMPHONY_MESSAGEML])
def test_single_newline_becomes_a_line_break_in_markup_formats(fmt):
    # HTML collapses a bare newline into a space, so lines would run together.
    assert "Roses are red,<br/>violets are blue." in convert_format(LINES, Format.MARKDOWN, fmt)


@pytest.mark.parametrize("fmt", [Format.HTML, Format.SYMPHONY_MESSAGEML])
def test_blank_line_between_blocks_adds_no_line_break_in_markup_formats(fmt):
    assert "<br/>" not in convert_format("para\n\n- item", Format.MARKDOWN, fmt)


def test_blank_line_between_paragraphs_is_kept_in_text_formats():
    assert convert_format("one\n\ntwo", Format.MARKDOWN, Format.DISCORD_MARKDOWN).strip() == "one\n\ntwo"


def test_nested_list_keeps_its_indentation():
    rendered = convert_format("1. one\n   - a\n2. two", Format.MARKDOWN, Format.SLACK_MARKDOWN)
    assert rendered.strip() == "1. one\n   - a\n2. two"
