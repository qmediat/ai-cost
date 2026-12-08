"""A session report: the rows stamped with the session, from every project; the rest counted, never summed."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from ..identity import inherit_origin_by_ref, select_session
from ..models import Billing, Provider, RowKind, Tokens, UsageRow, Window
from ..ops import ReportRequest, build_report
from ..render import render_json, render_markdown
from ..timeutil import iso
from .fixtures import BASE, defaults, paths_in, write_claude_session, write_codex

SESSION = "sess-1"  # the fixture transcript's id


def _log(paths_usage: Path | None, *lines: dict[str, object]) -> None:
    assert paths_usage is not None, "the fixture paths name a usage log"
    paths_usage.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "schema": 1,
        "provider": "openai",
        "model": "gpt-5.5",
        "billing": "api",
        "tokens": {"input": 1000},
    }
    paths_usage.write_text("".join(json.dumps({**base, **line}) + "\n" for line in lines), encoding="utf-8")


def _at(minutes: int) -> str:
    return iso(BASE + timedelta(minutes=minutes))


def _report(tmp_path: Path, **request: object):  # type: ignore[no-untyped-def]
    paths = paths_in(tmp_path)
    config, book = defaults(paths)
    fields: dict[str, object] = {"session": SESSION, "groups": ("real", "api")}
    return build_report(ReportRequest(**{**fields, **request}), paths, config, book)  # type: ignore[arg-type]


def _row(ref: str, source: str, origin: str = "", kind: RowKind = RowKind.LOG, minutes: int = 0) -> UsageRow:
    return UsageRow(
        provider=Provider.OPENAI,
        model="gpt-5.5",
        kind=kind,
        at=BASE + timedelta(minutes=minutes),
        ref=ref,
        billing=Billing.API_SETTLED if kind is RowKind.SESSION else Billing.API,
        tokens=Tokens(input=10),
        source=source,
        origin_session=origin,
    )


def test_a_session_report_sums_only_the_rows_stamped_with_it(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    write_claude_session(paths, tmp_path / "proj")
    _log(
        paths.usage_log,
        {"at": _at(3), "ref": "mine", "origin_session": SESSION, "cost": 0.5},
        {"at": _at(4), "ref": "theirs", "origin_session": "sess-other", "cost": 7.0},
        {"at": _at(5), "ref": "nobody", "cost": 3.0},
    )
    report = _report(tmp_path)
    logged = [row for row in report.rows if row.kind is RowKind.LOG]
    assert [row.ref for row in logged] == [
        "mine"
    ], "another session's and the unstamped line are not in the sum"
    assert report.selection and report.selection.other_sessions == {"usage-log": 1}
    assert [(u.source, u.rows) for u in report.selection.unstamped] == [("usage-log", 1)]
    assert report.real and abs(report.real.total_usd - 0.5) < 1e-9, "cash of the session's own line only"


def test_rows_of_the_span_without_a_stamp_are_listed_not_summed(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    write_claude_session(paths, tmp_path / "proj")
    write_codex(paths)  # rollouts nobody stamped: in the span, not provably the session's
    report = _report(tmp_path)
    assert not [row for row in report.rows if row.provider is Provider.OPENAI]
    assert report.selection and report.selection.unstamped_rows > 0
    text = render_markdown(report)
    assert f"# AI cost report — session {SESSION} — turns" in text
    assert "## Not in this session's sum" in text and "codex" in text
    assert "no subscription fee is allocated to it" in text and "prorated to the window" not in text


def test_a_stamped_line_hours_after_the_last_turn_is_counted(tmp_path: Path) -> None:
    """Collection runs a day past the last turn: a round with a longer cap, or a late charge, is in."""
    paths = paths_in(tmp_path)
    write_claude_session(paths, tmp_path / "proj")  # the last stamped turn is at +55 min
    _log(paths.usage_log, {"at": _at(55 + 5 * 60), "ref": "late", "origin_session": SESSION, "cost": 1.0})
    report = _report(tmp_path, groups=("api",))
    assert [row.ref for row in report.rows if row.kind is RowKind.LOG] == ["late"]


def test_no_subscription_share_is_allocated_to_a_session(tmp_path: Path) -> None:
    write_claude_session(paths_in(tmp_path), tmp_path / "proj")
    report = _report(tmp_path)
    assert report.real is not None
    assert all(share.usd == 0 and share.attribution == "none" for share in report.real.subscriptions)
    data = json.loads(render_json(report, detail=False))
    assert data["selection"]["session"] == SESSION and data["real"]["total_usd"] == 0


SESSION_ROW, LEDGER_ROW = RowKind.SESSION, RowKind.LEDGER


def test_a_ledger_row_takes_the_stamp_of_the_session_it_charges() -> None:
    rows = [
        _row("cx-1", "codex-rollouts", SESSION, SESSION_ROW),
        _row("cx-1", "ledger", kind=LEDGER_ROW),
        _row("cx-2", "ledger", kind=LEDGER_ROW),
    ]
    assert [row.origin_session for row in inherit_origin_by_ref(rows)] == [SESSION, SESSION, ""]


def test_only_the_span_is_counted_around_the_session() -> None:
    span = Window(BASE, BASE + timedelta(minutes=30))
    rows = [
        _row("in", "x", "sess-2", minutes=10),
        _row("after", "x", "sess-2", minutes=600),
        _row("late", "x", SESSION, minutes=600),
    ]
    kept, selection = select_session(rows, SESSION, span)
    assert [row.ref for row in kept] == ["late"], "the session's own rows count from the whole collection"
    assert selection.other_sessions == {"x": 1}, "another session's rows only within the span"


def test_a_session_report_quotes_no_vendor_work_from_the_sources(tmp_path: Path) -> None:
    """A work item names no session: the quote needs --items."""
    write_claude_session(paths_in(tmp_path), tmp_path / "proj")
    report = _report(tmp_path, groups=("api", "vendor"))
    assert report.vendor is None
    assert any("the sources' work items name no session" in w for w in report.warnings)
