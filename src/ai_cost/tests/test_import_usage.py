"""``ai-cost --instance DIR import usage FILE|-`` and ``Engine.import_usage``: a log stream's usage lines, replay-safe."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any
from unittest import mock

from .. import api
from ..collectors import usage_log
from ..timeutil import iso
from .engine_fixtures import BOUNDARY, WHOLE, engine, log_line, raises_api, write_segment
from .fixtures import BASE, run_cli

AT = BASE + timedelta(minutes=10)


def _stream(tmp: Path, lines: list[str]) -> Path:
    path = tmp / "stream.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _import(tmp: Path, *argv: str, root: str = "app") -> tuple[int, str, str]:
    return run_cli(["--instance", str(tmp / root), "import", "usage", *argv])


def _from_file(tmp: Path, data: bytes, root: str) -> tuple[int, str, str]:
    path = tmp / f"{root}.log"
    path.write_bytes(data)
    return _import(tmp, str(path), root=root)


class _FailsAfter(io.RawIOBase):
    """A pipe that gives ``data`` once, then fails the next read as a broken device would."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if not self.data:
            raise OSError(5, "Input/output error")
        data, self.data = self.data, b""
        buffer[: len(data)] = data
        return len(data)


def _segment(tmp: Path, month: str, root: str = "app") -> list[dict[str, Any]]:
    path = tmp / root / "usage" / f"{month}.jsonl"
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def test_a_stream_lands_in_the_segments_of_its_lines_own_months(tmp_path: Path) -> None:
    before, after = BOUNDARY - timedelta(hours=1), BOUNDARY + timedelta(hours=1)
    stream = _stream(
        tmp_path,
        [log_line(before, event_id="a", labels={"tenant": "acme"}), log_line(after, event_id="b")],
    )
    code, out, _ = _import(tmp_path, str(stream))
    october, november = _segment(tmp_path, "2026-10"), _segment(tmp_path, "2026-11")
    assert (code, out) == (0, "imported 2\n")
    assert [(line["event_id"], line["at"]) for line in october] == [("a", "2026-10-31T23:00:00Z")]
    assert [(line["event_id"], line["at"]) for line in november] == [("b", "2026-11-01T01:00:00Z")]
    assert october[0]["labels"] == {"tenant": "acme"}, "the line's labels are kept"


def test_the_same_stream_twice_imports_nothing_the_second_time(tmp_path: Path) -> None:
    stream = _stream(tmp_path, [log_line(AT, event_id="a"), log_line(AT, event_id="b")])
    _import(tmp_path, str(stream))
    written = _segment(tmp_path, "2026-09")
    code, out, _ = _import(tmp_path, str(stream))
    assert (code, out) == (0, "imported 0\nalready there 2\n")
    assert _segment(tmp_path, "2026-09") == written


def test_a_duplicate_inside_one_stream_is_written_once(tmp_path: Path) -> None:
    stream = _stream(tmp_path, [log_line(AT, event_id="a"), log_line(AT, event_id="a")])
    code, out, _ = _import(tmp_path, str(stream))
    assert (code, out) == (0, "imported 1\nalready there 1\n")
    assert len(_segment(tmp_path, "2026-09")) == 1


def test_a_line_without_an_event_id_is_skipped_and_fails_the_run(tmp_path: Path) -> None:
    stream = _stream(tmp_path, [log_line(AT, event_id="a"), log_line(AT)])
    code, out, _ = _import(tmp_path, str(stream))
    assert (code, out) == (1, "imported 1\nskipped 1 — no event_id: line 2\n")


def test_an_invalid_usage_line_is_one_class_with_the_validators_words(tmp_path: Path) -> None:
    bogus = log_line(AT, event_id="a", tokens={"bogus": 1})
    naive = log_line(AT, event_id="b").replace('Z"', '"')
    code, out, _ = _import(tmp_path, str(_stream(tmp_path, [bogus, naive])))
    call = api.Call("openai", "gpt-6-sol", {"bogus": 1}, at=AT)
    refused = raises_api(partial(engine(tmp_path / "other").record, call))
    assert (code, out) == (1, f"imported 0\nskipped 2 — invalid usage line: line 1: {refused}\n")
    assert not (tmp_path / "app" / "usage" / "2026-09.jsonl").exists()


def test_a_line_over_the_instances_limit_is_skipped(tmp_path: Path) -> None:
    long = log_line(AT, event_id="a", ref="r" * 5000)
    code, out, _ = _import(tmp_path, str(_stream(tmp_path, [long])))
    assert code == 1 and out.startswith("imported 0\nskipped 1 — line too long: line 1: the line is "), out
    assert not (tmp_path / "app" / "usage" / "2026-09.jsonl").exists()


def test_a_torn_usage_line_fails_the_run(tmp_path: Path) -> None:
    torn = log_line(AT, event_id="a")[:40]
    code, out, _ = _import(tmp_path, str(_stream(tmp_path, [torn])))
    assert code == 1 and out.startswith(
        "imported 0\nskipped 1 — a usage line that cannot be read: line 1: "
    ), out


def test_a_segment_that_links_out_of_the_instance_is_refused_as_record_refuses_it(tmp_path: Path) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text("kept\n", encoding="utf-8")
    (tmp_path / "app" / "usage").mkdir(parents=True)
    (tmp_path / "app" / "usage" / "2026-09.jsonl").symlink_to(outside)
    code, _, err = _import(tmp_path, str(_stream(tmp_path, [log_line(AT, event_id="a")])))
    raises_api(partial(engine(tmp_path / "app").import_usage, [log_line(AT, event_id="a")]), "cannot write")
    assert code == 1 and usage_log.LEADS_OUT in err, err
    assert outside.read_text("utf-8") == "kept\n", "the target outside is never written"


def test_a_row_the_reader_skips_reserves_no_id(tmp_path: Path) -> None:
    line = {"schema": 1, "event_id": "e2", "at": iso(AT), "provider": "openai", "model": "gpt-6-sol"}
    usage = json.dumps(line)
    write_segment(tmp_path / "app", "2026-09", [usage])  # no tokens and no cost: a counted skip, never a row
    app = engine(tmp_path / "app")
    result = app.import_usage([log_line(AT, event_id="e2")])
    report = app.report(WHOLE)
    assert (result.imported, result.already_there) == (1, 0), result
    assert len(report.rows) == 1 and len(report.skipped) == 1, report


def test_the_segment_holds_each_imported_call_once(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    app.record(api.Call("openai", "gpt-6-sol", {"input": 1000}, at=AT, keys={"event_id": "a"}))
    stream = [log_line(AT, event_id=name) for name in ("a", "b", "b", "c")]
    first, second = app.import_usage(stream), app.import_usage(stream)
    assert (first.imported, first.already_there, second.imported) == (2, 2, 0)
    assert [line["event_id"] for line in _segment(tmp_path, "2026-09")] == ["a", "b", "c"]


def test_a_read_that_fails_midway_is_a_usage_error_and_a_replay_finds_what_was_written(
    tmp_path: Path,
) -> None:
    line = (log_line(AT, event_id="a") + "\n").encode()
    with mock.patch("sys.stdin", io.TextIOWrapper(io.BufferedReader(_FailsAfter(line)))):
        code, out, err = _import(tmp_path, "-")
    assert (code, out) == (2, "") and "cannot read stdin: Input/output error" in err, err
    assert _from_file(tmp_path, line, "app") == (0, "imported 0\nalready there 1\n", "")
