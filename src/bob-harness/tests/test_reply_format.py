"""split_reply: hermes reply -> user response / technical info / activity."""
from __future__ import annotations

from pathlib import Path

import pytest

from bob_harness.gateway.reply_format import SplitReply, split_reply

FOOTER = (
    "Resume this session with:\n"
    "  hermes --resume 20261130_152549_924281 -p simple\n"
    '  hermes -c "Friendly greeting" -p simple\n'
    "Session:        20261130_152549_924281\n"
    "Title:          Friendly greeting\n"
    "Duration:       4s\n"
    "Messages:       2 (1 user, 0 tool calls)"
)
REPLY = "Yo! 👋 What can I help you with — web search, browsing, document tasks, quick summaries? Just say the word."


def test_task_example() -> None:
    result = split_reply(f"{REPLY}\n{FOOTER}")
    assert result == SplitReply(response=REPLY, info=FOOTER, activity=[])


def test_resumed_run_moves_resume_marker_to_activity() -> None:
    text = (
        "↻ Resumed session 20261112_223916_4f2531 (1 user message, 2 total messages)\n"
        "CONT_OK\n" + FOOTER
    )
    result = split_reply(text)
    assert result.response == "CONT_OK"
    assert result.activity == ["↻ Resumed session 20261112_223916_4f2531 (1 user message, 2 total messages)"]
    assert result.info == FOOTER


def test_tool_progress_lines_are_activity() -> None:
    text = "  ┊ 🐍 preparing execute_code…\n17 * 23 = 391.\n" + FOOTER
    result = split_reply(text)
    assert result.response == "17 * 23 = 391."
    assert result.activity == ["┊ 🐍 preparing execute_code…"]


def test_footer_without_resume_help() -> None:
    text = "answer line\nSession:        X1\nDuration:       9s\nMessages:       2 (1 user, 0 tool calls)"
    result = split_reply(text)
    assert result.response == "answer line"
    assert result.info == "Session:        X1\nDuration:       9s\nMessages:       2 (1 user, 0 tool calls)"


def test_no_footer_is_all_response() -> None:
    assert split_reply("plain answer\nsecond line") == SplitReply("plain answer\nsecond line", None, [])


def test_footer_like_line_mid_reply_is_not_split() -> None:
    text = "Plan:\nSession: kickoff on Monday\nThen we ship."
    assert split_reply(text) == SplitReply(text, None, [])


def test_trailing_non_hermes_key_line_is_not_split() -> None:
    text = "Plan:\nMessages: 3 queued"
    assert split_reply(text) == SplitReply(text, None, [])


def test_trailing_prose_session_line_is_not_split() -> None:
    text = "Plan:\nSession: kickoff on Monday"
    assert split_reply(text) == SplitReply(text, None, [])


def test_multiline_response_kept_verbatim() -> None:
    body = "Line one\n\n- bullet a\n- bullet b"
    assert split_reply(f"{body}\n{FOOTER}").response == body


@pytest.mark.parametrize("text", ["", "   \n  "])
def test_empty(text: str) -> None:
    assert split_reply(text) == SplitReply("", None, [])


_FIXTURES = Path(__file__).parent / "fixtures"
WRAPPED_RESUME = (
    '↻ Resumed session 20261130_212004_fd251f "Friendly greeting to Bob"'
    " (1 user message, 2 total messages)"
)


def test_wrapped_resume_line_fixture_is_one_activity_entry() -> None:
    # Live hermes output wraps the long "↻ Resumed session" line: the
    # continuation must not leak into the response.
    text = (_FIXTURES / "hermes-resume-wrapped.txt").read_text(encoding="utf-8")
    result = split_reply(text)
    assert result.activity == [WRAPPED_RESUME]
    assert result.response == 'Your first message was: "hi bob"'
    assert result.info is not None and result.info.startswith("Resume this session with:")
    assert result.info.endswith("Messages:       4 (2 user, 0 tool calls)")


def test_wrapped_resume_line_over_three_lines() -> None:
    text = "↻ Resumed session X1 (1\nuser message,\n2 total\nmessages)\nOK"
    result = split_reply(text)
    # at most 3 lines are absorbed even if the parenthesis never closes
    assert result.activity == ["↻ Resumed session X1 (1 user message, 2 total"]
    assert result.response == "messages)\nOK"


def test_closed_resume_line_absorbs_nothing() -> None:
    text = "↻ Resumed session X1 (1 user message, 2 total messages)\n(aside) answer"
    result = split_reply(text)
    assert result.activity == ["↻ Resumed session X1 (1 user message, 2 total messages)"]
    assert result.response == "(aside) answer"


def test_quoted_resume_help_followed_by_prose_is_not_split() -> None:
    text = "When done, hermes prints:\nResume this session with:\nand then the command lines."
    assert split_reply(text) == SplitReply(text, None, [])


def test_last_resume_help_is_the_footer() -> None:
    body = "hermes prints:\nResume this session with:\nand then the command lines."
    result = split_reply(f"{body}\n{FOOTER}")
    assert result.response == body
    assert result.info == FOOTER


def test_trailing_blank_lines_before_footer_scan() -> None:
    footer = "Session:        X1\nDuration:       9s\nMessages:       2 (1 user, 0 tool calls)"
    result = split_reply(f"answer line\n{footer}\n\n  \n")
    assert result.response == "answer line"
    assert result.info == footer


def test_response_keeps_first_line_indentation() -> None:
    body = "    indented code\n  more\n\ntext"
    assert split_reply(f"\n\n{body}  \n\n{FOOTER}").response == body
