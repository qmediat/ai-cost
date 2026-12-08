"""Every collector against the synthetic sources: what is counted, what is windowed, what is skipped."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

from ..collectors import collect_codex, collect_github, find_session_files
from ..models import Billing, Window
from ..timeutil import iso
from .fixtures import (
    BASE,
    WINDOW,
    fake_gh,
    paths_in,
    write_claude_session,
    write_rollout,
)


def test_codex_model_switch_prices_each_turn_with_its_model(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    write_rollout(
        paths,
        "2026-09-19",
        "sid-switch",
        BASE + timedelta(minutes=8),
        "gpt-6-astra",
        [(BASE + timedelta(minutes=8), 1000, 10, 0), (BASE + timedelta(minutes=9), 2000, 20, 0)],
        switch_to="gpt-5.5",
    )
    rows = {
        r.model: r
        for r in collect_codex(paths.codex_home, WINDOW, "gpt-6-astra").rows
        if r.ref == "sid-switch"
    }
    assert rows["gpt-6-astra"].tokens.input == 1000 and rows["gpt-5.5"].tokens.input == 2000


def test_session_by_path_brings_its_subagents(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    session = write_claude_session(paths, tmp_path / "proj")
    files = find_session_files(paths.claude_home, None, str(session), False, [])
    assert [p.name for _, p in files] == ["sess-1.jsonl", "agent-a.jsonl"]


def test_github_failed_queries_are_skipped_not_zero(tmp_path: Path) -> None:
    """``gh`` that cannot list runs or PRs must not produce zero-cost rows."""
    folder = tmp_path / "bin"
    folder.mkdir()
    stub = folder / "gh"
    stub.write_text('#!/bin/bash\ncase "$*" in *"repo view"*) echo true ;; *) exit 1 ;; esac\n')
    stub.chmod(0o755)
    original = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{folder}{os.pathsep}{original}"
    try:
        collected = collect_github(["acme/private"], WINDOW)
    finally:
        os.environ["PATH"] = original
    assert collected.rows == []
    assert sorted(s.reason[:14] for s in collected.skipped) == ["gh pr list fai", "gh run list fa"]


def test_github_misshapen_json_is_unknown_not_zero(tmp_path: Path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    stub = folder / "gh"
    stub.write_text(
        '#!/bin/bash\ncase "$*" in *"repo view"*) echo true ;; *"run list"*) echo \'{"runs":[]}\' ;; '
        '*"pr list"*) echo \'[{"id":7}]\' ;; *) exit 1 ;; esac\n'
    )
    stub.chmod(0o755)
    original = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{folder}{os.pathsep}{original}"
    try:
        collected = collect_github(["acme/private"], WINDOW)
    finally:
        os.environ["PATH"] = original
    assert collected.rows == [] and len(collected.skipped) == 2


def test_github_reviews_and_billable_minutes(tmp_path: Path) -> None:
    folder = fake_gh(tmp_path)
    original = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{folder}{os.pathsep}{original}"
    try:
        collected = collect_github(["acme/private"], WINDOW)
    finally:
        os.environ["PATH"] = original
    actions = next(r for r in collected.rows if r.model == "actions")
    copilot = next(r for r in collected.rows if r.model == "copilot-code-review")
    assert copilot.tokens.reviews == 1, "only reviews submitted inside the window"
    assert actions.tokens.by_os == {"linux": 3.5, "macos": 1.0, "elapsed": 2.0} and actions.tokens.billable
    assert any("no /timing — elapsed time shown, not priced" in s.reason for s in collected.skipped)


def test_a_rollout_whose_only_turn_is_rejected_never_falls_back_to_its_total(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    started, later = BASE + timedelta(minutes=10), BASE + timedelta(hours=5)
    write_rollout(paths, "2026-09-19", "sid-only-bad", started, "gpt-6-astra", [])
    rollout = next((paths.codex_home / "sessions").rglob("*sid-only-bad*.jsonl"))
    info = {
        "total_token_usage": {"input_tokens": 5000, "output_tokens": 50},
        "last_token_usage": {"input_tokens": "many", "output_tokens": 50},
    }
    payload = {"type": "token_count", "info": info}
    with rollout.open("a") as handle:
        handle.write(json.dumps({"timestamp": iso(later), "type": "event_msg", "payload": payload}) + "\n")
    collected = collect_codex(paths.codex_home, WINDOW, "gpt-6-astra")
    assert "sid-only-bad" not in {
        r.ref for r in collected.rows
    }, "the total is not placed at the session start"
    assert any("input_tokens" in s.reason and "sid-only-bad" in s.path for s in collected.skipped)


def test_a_weightless_session_splits_its_shares_by_turns_so_windows_inside_one_day_never_double_count(
    tmp_path: Path,
) -> None:
    paths = paths_in(tmp_path)
    ten, eleven = BASE.replace(hour=10, minute=10), BASE.replace(hour=11, minute=10)
    turns = [
        (ten, 0, 0, 5),
        (eleven, 0, 0, 7),
        (eleven + timedelta(minutes=5), 0, 0, 0),
    ]  # the last: no tokens
    write_rollout(paths, "2026-09-19", "sid-same-day", ten, "gpt-6-astra", turns)
    shares = []
    for window in (Window(ten - timedelta(minutes=1), eleven), Window(eleven, eleven + timedelta(hours=1))):
        rows = [
            r for r in collect_codex(paths.codex_home, window, "gpt-6-astra").rows if r.ref == "sid-same-day"
        ]
        shares.append(round(sum(r.share for r in rows), 9))
    assert shares == [0.5, 0.5], "one bucket per window, each half by turns: the empty turn counts nowhere"


def test_a_codex_session_that_switches_to_the_key_half_way_is_billed_per_turn(tmp_path: Path) -> None:
    from ..collectors.codex import collect_codex
    from ..models import Billing

    paths = paths_in(tmp_path)
    day = paths.codex_home / "sessions" / "2026" / "09" / "21"
    day.mkdir(parents=True)

    def turn(minutes: int, plan: str | None) -> dict[str, object]:
        usage = {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 10}
        return {
            "timestamp": iso(WINDOW.start + timedelta(minutes=minutes)),
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": usage},
                "rate_limits": {"plan_type": plan},
            },
        }

    lines = [
        {"type": "session_meta", "timestamp": iso(WINDOW.start), "payload": {"session_id": "sw-1"}},
        {"type": "turn_context", "payload": {"model": "gpt-5.5"}},
        turn(1, "team"),
        turn(2, None),  # the plan ran out and the API key took over: no plan on this turn
        turn(3, None),
    ]
    (day / "rollout-sw.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    rows = collect_codex(paths.codex_home, WINDOW, "gpt-5.5", Billing.API).rows
    by_billing = {row.billing: row.tokens.input for row in rows}
    assert by_billing == {Billing.SUBSCRIPTION: 100, Billing.API: 200}, rows
    assert round(sum(row.share for row in rows), 6) == 1.0, "the session's cost is still split once"


def test_a_rule_never_bills_a_client_outside_scope(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    turn = [(BASE + timedelta(minutes=5), 1_000, 10, 0)]
    app = "codex_work_desktop"
    write_rollout(paths, "2026-09-19", "sid-app", BASE, "gpt-5.6-sol", turn, originator=app, limits=False)
    write_rollout(
        paths, "2026-09-19", "sid-exec", BASE, "gpt-6-astra", turn, originator="codex_exec", limits=False
    )
    write_rollout(paths, "2026-09-19", "sid-app-plan", BASE, "gpt-5.6-sol", turn, originator=app, plan="team")
    rows = collect_codex(paths.codex_home, WINDOW, "", Billing.API, (app,)).rows
    billing = {row.ref: row.billing for row in rows}
    assert billing == {
        "sid-app": Billing.UNKNOWN,
        "sid-exec": Billing.API,
        "sid-app-plan": Billing.SUBSCRIPTION,
    }, "the rule is for the tracked work; a plan the file names still counts"


def test_github_actions_minutes_are_one_row_per_utc_day_of_the_runs(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from unittest import mock

    from ..collectors import github as github_module
    from ..models import Skipped, Window

    across = Window(
        datetime(2026, 8, 31, 22, tzinfo=timezone.utc), datetime(2026, 9, 1, 2, tzinfo=timezone.utc)
    )
    runs = [
        {"databaseId": 1, "createdAt": "2026-08-31T23:00:00Z", "updatedAt": "2026-08-31T23:05:00Z"},
        {"databaseId": 2, "createdAt": "2026-09-01T01:00:00Z", "updatedAt": "2026-09-01T01:03:00Z"},
    ]
    skipped: list[Skipped] = []
    with mock.patch.object(
        github_module, "gh", return_value=None
    ):  # no /timing: elapsed minutes, never priced
        rows = github_module._actions_rows("acme/widgets", across, skipped, runs, "true")
    assert [(row.at.isoformat() if row.at else "", row.tokens.by_os) for row in rows] == [
        ("2026-08-31T22:00:00+00:00", {"elapsed": 5.0}),
        ("2026-09-01T00:00:00+00:00", {"elapsed": 3.0}),
    ], "each day's minutes are settled by that day's month of the usage report"
    assert github_module._actions_rows("acme/widgets", across, skipped, [], "true")[0].tokens.minutes == 0
