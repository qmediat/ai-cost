"""The origin keys of a usage-log line: who launched the work — one validator for ``ai-cost log``, ``record()`` and the reader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..collectors.usage_log import collect_usage_log
from ..log import record
from ..origin import Origin, origin_of
from .fixtures import WINDOW
from .test_usage_log import _line, _write

SESSION = "11111111-2222-4333-8444-555555555555"
STAMP: dict[str, Any] = {
    "origin_session": SESSION,
    "origin_repo": "acme/widget",
    "origin_pr": 7,
    "run_id": "r1-reviewer-1",
}


def _refused(keys: dict[str, Any]) -> str:
    try:
        origin_of(keys)
    except ValueError as exc:
        return str(exc)
    raise AssertionError(f"{keys!r} must be refused")


def test_record_writes_the_origin_keys_and_the_reader_counts_the_line_without_a_warning(
    tmp_path: Path,
) -> None:
    log = tmp_path / "usage.jsonl"
    line = record("openai", "gpt-5.5", {"input": 10, "output": 2}, path=log, pr="PR-7 draft", **STAMP)
    assert {key: line[key] for key in STAMP} == STAMP and line["pr"] == "PR-7 draft"
    written = json.loads(log.read_text())
    assert origin_of(written) == Origin(SESSION, "acme/widget", 7, "r1-reviewer-1")
    collected, warnings = collect_usage_log([log], None)
    assert len(collected.rows) == 1 and collected.skipped == [] and warnings == []
    assert collected.rows[0].scope.pr == "PR-7 draft", "the schema-1 pr stays free text scope"


def test_the_writer_refuses_a_malformed_origin_and_writes_nothing(tmp_path: Path) -> None:
    log = tmp_path / "u.jsonl"
    try:
        record("openai", "gpt-5.5", {"input": 1}, path=log, origin_pr=7)
    except ValueError as exc:
        assert "origin_pr needs origin_repo" in str(exc), str(exc)
    else:
        raise AssertionError("a PR number without its repository must be refused by the writer")
    assert not log.exists()


def test_a_malformed_origin_keeps_the_lines_usage_and_is_one_counted_warning(tmp_path: Path) -> None:
    log = _write(
        tmp_path / "usage.jsonl",
        [
            _line(tokens={"input": 100}, origin_pr=7),
            _line(tokens={"input": 50}, origin_repo="acme/widget", origin_pr="8"),
            _line(tokens={"input": 25}, **STAMP),
        ],
    )
    collected, warnings = collect_usage_log([log], WINDOW)
    assert sum(row.tokens.input for row in collected.rows) == 175 and collected.skipped == []
    assert len(warnings) == 1 and "2 line(s) with a malformed origin" in warnings[0], warnings
    assert "line 1: origin_pr needs origin_repo" in warnings[0], warnings
