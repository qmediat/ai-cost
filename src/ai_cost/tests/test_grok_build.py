"""Grok Build sessions: per-turn rows per model, the CLI's counters and cost ticks, windowing, counted skips."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..collectors import BUILTIN
from ..collectors.grok_build import TICKS_PER_USD, GrokBuildSource, collect_grok_build
from ..groups import real_group
from ..models import Billing, Window
from ..pricing import price
from ..timeutil import iso
from .fixtures import BASE, WINDOW, defaults, paths_in

CWD = "/Users/me/Projects/app"


def _usage(
    model: str, inputs: int, cached: int, out: int, reasoning: int, calls: int, ticks: int
) -> dict[str, Any]:
    return {
        "inputTokens": inputs,
        "outputTokens": out,
        "cachedReadTokens": cached,
        "cacheCreationTokens": 0,
        "reasoningTokens": reasoning,
        "totalTokens": inputs + out,
        "modelCalls": calls,
        "costUsdTicks": ticks,
        "primaryModelId": model,
    }


def _turn(number: int, minutes: int, usages: dict[str, dict[str, Any]]) -> dict[str, Any]:
    first = next(iter(usages.values()))
    return {
        **first,
        "turnNumber": number,
        "endedAt": iso(BASE + timedelta(minutes=minutes)),
        "modelUsage": usages,
    }


def _write(home: Path, cwd: str, session: str, document: Any) -> Path:
    folder = home / ".grok" / "sessions" / quote(cwd, safe="") / session
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "usage.json"
    path.write_text(document if isinstance(document, str) else json.dumps(document))
    return path


def test_the_xai_rule_trusts_the_cli_estimate_only_when_the_config_says_so(tmp_path: Path) -> None:
    from dataclasses import replace

    ticks = 3_564_980_000
    turn = _turn(1, 5, {"grok-4.7": _usage("grok-4.7", 165_943, 5_248, 173, 5_241, 1, ticks)})
    _write(tmp_path, CWD, "s", {"sessionId": "s", "turns": [turn]})
    paths = paths_in(tmp_path)
    config, book = defaults(paths)
    rows = collect_grok_build(paths.grok_home, WINDOW, Billing.API).rows
    trusted = real_group(rows, book, config, WINDOW)
    assert config.xai_trust_cli_cost and abs(trusted.cash_usd - ticks / TICKS_PER_USD) < 1e-9
    assert any("CLI-reported" in note for line in trusted.usage for note in line.notes)
    at_list = real_group(rows, book, replace(config, xai_trust_cli_cost=False), WINDOW)
    expected = price(rows[0], book, config).usd
    assert (
        abs(at_list.cash_usd - expected) < 1e-9 and abs(expected - 0.3565) < 0.0005
    ), "the list price of grok-4.7"


def test_the_source_is_built_in_and_follows_the_xai_billing_rule(tmp_path: Path) -> None:
    from ..config import builtin_config, parse_config
    from ..ops import ReportRequest
    from ..plugins import Context

    assert any(isinstance(source, GrokBuildSource) for source in BUILTIN)
    turn = _turn(1, 5, {"grok-4.7": _usage("grok-4.7", 10, 0, 1, 0, 1, 100)})
    _write(tmp_path, CWD, "s", {"sessionId": "s", "turns": [turn]})
    paths = paths_in(tmp_path)
    for rule, expected in (
        ("api", Billing.API),
        ("subscription", Billing.SUBSCRIPTION),
        ("mixed", Billing.UNKNOWN),
    ):
        raw = builtin_config()
        raw["providers"]["xai"]["billing"] = rule
        config = parse_config(raw, "cfg")
        assert Billing.rule(config.xai_billing) is expected
        ctx = Context(paths, config, WINDOW, ReportRequest())
        assert [r.billing for r in GrokBuildSource().collect(ctx).rows] == [expected], rule
    assert parse_config(builtin_config(), "cfg").xai_billing == "api", "the shipped rule is read, not dead"
    assert Window(BASE, BASE + timedelta(hours=1)).contains(BASE)


def _aborted_turn() -> dict[str, Any]:
    """The real shape: every counter 0, no modelUsage, no primaryModelId (the collector names it ``unknown``)."""
    counters = (
        "inputTokens",
        "outputTokens",
        "cachedReadTokens",
        "cacheCreationTokens",
        "reasoningTokens",
        "totalTokens",
    )
    return {"turnNumber": 1, "endedAt": iso(BASE + timedelta(minutes=5)), **dict.fromkeys(counters, 0)}


def test_an_aborted_turn_costs_nothing_and_is_no_unpriced_row_under_skip(tmp_path: Path) -> None:
    from ..ops import ReportRequest, build_report
    from ..permodel import Evidence

    _write(tmp_path, CWD, "s-aborted", {"sessionId": "s-aborted", "turns": [_aborted_turn()]})
    (collected,) = collect_grok_build(tmp_path / ".grok", WINDOW, Billing.API).rows
    assert (collected.model, collected.cost_reported) == (
        "unknown",
        0.0,
    ), "the collector says it cost nothing"
    paths = paths_in(tmp_path)
    config, book = defaults(paths)
    since, until = iso(WINDOW.start), iso(WINDOW.end)
    request = ReportRequest(
        since=since, until=until, all_projects=True, groups=("real", "api"), unpriced="skip"
    )
    report = build_report(request, paths, config, book)
    assert any(row.model == "unknown" for row in report.rows), "kept: it used nothing, it costs nothing"
    assert not any("unpriced" in warning for warning in report.warnings)
    (line,) = [m for m in report.models if m.model == "unknown"]
    assert (
        line.api_usd == 0 and line.payments[0].evidence is Evidence.REPORTED
    ), "its own 0, no list price claimed"


def test_only_the_clis_own_zero_counters_are_a_zero_cost(tmp_path: Path) -> None:
    aborted = _aborted_turn()
    drifted = {
        key: value for key, value in aborted.items() if key != "totalTokens"
    }  # a counter renamed or dropped
    creation = {**aborted, "cacheCreationTokens": 40, "totalTokens": 40}  # a cache write alone is usage
    _write(tmp_path, CWD, "s", {"sessionId": "s", "turns": [drifted, creation]})
    rows = collect_grok_build(tmp_path / ".grok", WINDOW, Billing.API).rows
    assert [row.cost_reported for row in rows] == [None, None], "not the CLI's own zero: priced, or loud"
