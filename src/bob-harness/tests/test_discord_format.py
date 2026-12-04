"""Pure Discord presentation helpers (no bot): the message splitter and the
final-reply rendering (response only, failed runs, empty replies)."""

from __future__ import annotations

from bob_harness.gateway.discord_format import (
    code_block,
    placeholder,
    render_final,
    route_title,
    split_for_discord,
)

_FOOTER = (
    "Resume this session with:\n"
    "  hermes --resume 20261130_152549_924281 -p simple\n"
    "Session:        20261130_152549_924281\n"
    "Messages:       2 (1 user, 0 tool calls)"
)


# ----------------------------------------------------------------------
# split_for_discord
# ----------------------------------------------------------------------


def test_split_short_text_is_one_part() -> None:
    assert split_for_discord("hello\nworld") == ["hello\nworld"]
    assert split_for_discord("x" * 1900) == ["x" * 1900]


def test_split_empty_text_has_no_parts() -> None:
    assert split_for_discord("") == []


def test_split_prefers_paragraph_breaks() -> None:
    para_a = "\n".join(["a" * 90] * 12)  # ~1100 chars, many line breaks
    para_b = "\n".join(["b" * 90] * 12)
    text = f"{para_a}\n\n{para_b}"
    parts = split_for_discord(text)
    assert len(parts) == 2
    assert parts[0].rstrip("\n") == para_a  # cut at the paragraph, not mid-para
    assert parts[1] == para_b
    assert "".join(parts) == text


def test_split_falls_back_to_line_breaks() -> None:
    lines = [f"{index:03d} " + "y" * 60 for index in range(80)]  # ~5200 chars
    text = "\n".join(lines)
    parts = split_for_discord(text)
    assert len(parts) >= 3
    assert all(len(part) <= 1900 for part in parts)
    for part in parts:  # every part holds whole lines only
        for line in part.rstrip("\n").split("\n"):
            assert line in lines
    assert "".join(parts) == text


def test_split_hard_cuts_a_long_single_line() -> None:
    text = "z" * 4200
    parts = split_for_discord(text)
    assert [len(part) for part in parts] == [1900, 1900, 400]
    assert "".join(parts) == text


def test_split_respects_custom_limit() -> None:
    text = "\n".join(["w" * 30] * 20)
    parts = split_for_discord(text, limit=100)
    assert len(parts) > 1 and all(len(part) <= 100 for part in parts)
    assert "".join(parts) == text


def _unmark(parts: list[str], lang: str) -> list[str]:
    """Drop the fence markers the splitter added at part boundaries."""
    out: list[str] = []
    for index, part in enumerate(parts):
        if index > 0 and part.startswith(f"```{lang}\n") and parts[index - 1].endswith("```"):
            part = part[len(f"```{lang}\n") :]
        if index < len(parts) - 1 and parts[index + 1].startswith(f"```{lang}\n"):
            assert part.endswith("```")
            part = part[: -len("```")]
        out.append(part)
    return out


def test_split_closes_and_reopens_a_code_fence() -> None:
    intro = "Here is the script:\n\n"
    code_lines = [f"print('line {index:03d} {'q' * 60}')" for index in range(80)]
    text = intro + "```python\n" + "\n".join(code_lines) + "\n```\n\nThat's all."
    parts = split_for_discord(text)
    assert len(parts) >= 3
    assert all(len(part) <= 1900 for part in parts)
    # every part is self-contained: an even number of fence lines
    for part in parts:
        fences = [line for line in part.split("\n") if line.strip().startswith("```")]
        assert len(fences) % 2 == 0, part[:80]
    # the continuation parts reopen with the same language tag
    assert parts[1].startswith("```python\n")
    assert parts[0].endswith("```")
    # no content lost: joined parts minus the added markers == the original
    assert "".join(_unmark(parts, "python")) == text


def test_split_max_parts_truncates_with_an_ellipsis() -> None:
    text = code_block("\n".join(f"row {index:04d} " + "c" * 50 for index in range(200)))
    parts = split_for_discord(text, max_parts=3)
    assert len(parts) == 3
    assert all(len(part) <= 1900 for part in parts)
    assert parts[-1].endswith("…\n```")
    assert all(part.startswith("```text\n") and part.endswith("```") for part in parts)


def test_code_block_wraps_text() -> None:
    assert code_block("a  b\nc  d") == "```text\na  b\nc  d\n```"


# ----------------------------------------------------------------------
# render_final / placeholder
# ----------------------------------------------------------------------


def test_render_final_uses_meta_response() -> None:
    meta = {"response": "Yo!", "info": _FOOTER, "activity": ["┊ thinking"]}
    assert render_final(f"Yo!\n{_FOOTER}", meta) == "Yo!"


def test_render_final_falls_back_to_split_reply() -> None:
    assert render_final(f"Yo!\n{_FOOTER}", {}) == "Yo!"
    assert render_final(f"Yo!\n{_FOOTER}", None) == "Yo!"
    assert render_final("Yo!", {"response": None}) == "Yo!"


def test_render_final_empty_reply() -> None:
    assert render_final("", {"response": ""}) == "(empty reply)"
    assert render_final(_FOOTER, None) == "(empty reply)"


def test_render_final_stopped_is_not_a_failure() -> None:
    meta = {"failed": True, "stopped": True}
    assert render_final("[stopped] stopped by user", meta) == "⏹️ [stopped] stopped by user"
    assert render_final("", meta) == "⏹️ [stopped] stopped by user"


def test_render_final_failed() -> None:
    assert render_final("[run failed] boom", {"failed": True}) == "⚠️ run failed: boom"
    assert render_final("timeout after 30s", {"failed": True}) == "⚠️ run failed: timeout after 30s"
    assert render_final("[run failed] ", {"failed": True}) == "⚠️ run failed: unknown error"


def test_placeholder_from_route_title() -> None:
    assert placeholder("Casual greeting") == "-# ⏳ working on: Casual greeting"
    assert placeholder(None) == "-# ⏳ working…"
    assert placeholder("  ") == "-# ⏳ working…"


# ----------------------------------------------------------------------
# split_for_discord: empty code-block parts, limit clamping
# ----------------------------------------------------------------------


def _is_opener_only(part: str) -> bool:
    """A part that holds nothing but a fence opener (and the close we add)."""
    lines = [line for line in part.split("\n") if line.strip()]
    return bool(lines) and all(line.strip().startswith("```") for line in lines)


def test_split_never_yields_an_empty_code_block_part() -> None:
    fenced = "```python\n" + "y" * 5000 + "\n```"
    for text in (fenced, "Intro paragraph.\n\n" + fenced):
        parts = split_for_discord(text)
        assert all(part != "```python\n```" for part in parts), parts[:2]
        assert not any(_is_opener_only(part) for part in parts), [p[:40] for p in parts]
        assert all(len(part) <= 1900 for part in parts)
        # no content lost (ignoring the added fence markers / line breaks)
        def strip(value: str) -> str:
            return value.replace("```python\n", "").replace("```", "").replace("\n", "")

        assert strip("".join(parts)) == strip(text)


def test_split_paragraph_then_fence_cuts_before_the_opener() -> None:
    text = "Intro paragraph.\n\n```python\n" + "y" * 5000 + "\n```"
    parts = split_for_discord(text)
    assert parts[0] == "Intro paragraph.\n\n"
    assert parts[1].startswith("```python\nyyy")


def _split_guarded(text: str, limit: int) -> list[str]:
    """split_for_discord in a daemon thread: a regression must fail, not hang."""
    import threading

    box: list[list[str]] = []
    worker = threading.Thread(target=lambda: box.append(split_for_discord(text, limit)), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert box, f"split_for_discord(limit={limit}) did not terminate"
    return box[0]


def test_split_long_language_tag_parts_fit_the_limit() -> None:
    tag = "averyveryverylonglanguagetagname"
    text = "Intro.\n\n```" + tag + "\n" + "\n".join(f"line {i:03d} " + "k" * 40 for i in range(60)) + "\n```"
    for limit in (64, 100, 300, 1900):
        parts = _split_guarded(text, limit)
        assert parts and all(len(part) <= limit for part in parts), (limit, max(map(len, parts)))


def test_split_tiny_limit_is_clamped_to_a_sane_minimum() -> None:
    tag = "averyveryverylonglanguagetagname"
    text = "```" + tag + "\n" + "\n".join(f"row {i:03d} " + "m" * 30 for i in range(30)) + "\n```"
    for limit in (0, 5, 20, 27):
        parts = _split_guarded(text, limit)
        assert parts and all(len(part) <= 64 for part in parts), (limit, max(map(len, parts)))
        assert not any(_is_opener_only(part) for part in parts)


def test_route_title_strips_pipeline_suffix() -> None:
    assert route_title("[routed to opencode] news app [pipeline coding]") == "news app"
    assert route_title("[routed to hermes] markets [pipeline research]") == "markets"
    assert route_title("[routed to hermes] plain") == "plain"


def test_placeholder_with_status_milestone() -> None:
    assert (
        placeholder("news app", "phase plan finished in 5s")
        == "-# ⏳ working on: news app\n-# phase plan finished in 5s"
    )
    assert placeholder("news app", None) == "-# ⏳ working on: news app"
