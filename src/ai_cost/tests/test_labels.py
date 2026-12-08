"""An app's labels on its usage-log lines: written by ``log --label``, filtered by ``--where``, grouped by ``--by``."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from ..config import Paths
from ..groups import Report
from ..models import (
    Billing,
    Collected,
    Estimate,
    Provider,
    RowKind,
    Size,
    Tokens,
    UsageRow,
    WorkItem,
)
from ..ops import ReportRequest, build_report
from ..plugins import Context, Loaded, Plugin
from ..timeutil import iso
from .fixtures import BASE, WINDOW, defaults, paths_in, run_cli


def _line(tenant: str | None, feature: str = "chat", minutes: int = 3) -> str:
    entry: dict[str, object] = {
        "schema": 1,
        "at": iso(BASE + timedelta(minutes=minutes)),
        "provider": "openai",
        "model": "gpt-5.5",
        "tokens": {"input": 1000},
    }
    if tenant is not None:
        entry["labels"] = {"tenant": tenant, "feature": feature}
    return json.dumps(entry)


def _logged(tmp: Path, tenants: Sequence[str | None]) -> Paths:
    paths = paths_in(tmp)
    assert paths.usage_log is not None
    paths.usage_log.parent.mkdir(parents=True, exist_ok=True)
    paths.usage_log.write_text("\n".join(_line(tenant) for tenant in tenants) + "\n", encoding="utf-8")
    return paths


def _report(paths: Paths, where: Mapping[str, str] | None = None, by: str = "", **more: object) -> Report:
    config, book = defaults(paths)  # the test plans: OpenAI rows sit beside a plan share
    request = ReportRequest(
        all_projects="project" not in more,
        since=iso(WINDOW.start),
        until=iso(WINDOW.end),
        where=dict(where or {}),
        by=by,
        **{"groups": ("real", "api"), **more},  # type: ignore[arg-type]
    )
    return build_report(request, paths, config, book)


def test_where_keeps_the_exact_label_and_carries_no_plan_share(tmp_path: Path) -> None:
    paths = _logged(tmp_path, ["a", "b", "b", "A", None])
    whole, one = _report(paths), _report(paths, {"tenant": "a"})
    assert len(whole.rows) == 5 and len(one.rows) == 1
    assert whole.real is not None and whole.real.subscription_usd > 0, "the plan share of the whole period"
    assert one.real is not None and one.real.subscription_usd == 0 and one.real.total_usd == one.real.cash_usd
    assert one.sources[-2:] == [
        "usage-log ×1",
        "labels tenant=a: 1 row(s) — the real group is their cash only, no plan share; a filter selects usage "
        "rows: work items and estimates are left out",
    ], "no source line counts a row outside the filter"


def test_by_lists_one_line_per_value_then_the_rows_without_the_label(tmp_path: Path) -> None:
    group = _report(_logged(tmp_path, ["b", "a", "b", None]), by="tenant").attribution
    assert group is not None
    assert [(line.label, line.calls) for line in group.lines] == [("a", 1), ("b", 2), ("(no tenant)", 1)]
    assert group.heading == "by the label tenant"


def _users_files(tmp: Path) -> dict[str, str]:
    """Every file the command reads under ``tmp``: the developer's own config, prices and logs never decide a test."""
    return {
        "AI_COST_USAGE_LOG": str(tmp / "usage.jsonl"),
        "AI_COST_CONFIG_DIR": str(tmp / "cfg"),
        "AI_COST_CONFIG": str(tmp / "cfg" / "config.json"),
        "AI_COST_PRICES": str(tmp / "cfg" / "prices.json"),
        "AI_COST_STATE_DIR": str(tmp / "state"),
        "CLAUDE_CONFIG_DIR": str(tmp / ".claude"),
        "CODEX_HOME": str(tmp / ".codex"),
        "GEMINI_CLI_HOME": str(tmp / ".gemini"),
        "GROK_HOME": str(tmp / ".grok"),
        "AI_COST_OFFLINE": "1",
    }


def test_the_command_writes_labels_and_reports_by_them(tmp_path: Path) -> None:
    log = ["log", "--provider", "openai", "--model", "gpt-5.5", "--input", "1000", "--at", iso(BASE)]
    window = ["--since", iso(WINDOW.start), "--until", iso(WINDOW.end), "--format", "json", "--no-auto-check"]
    with mock.patch.dict(os.environ, _users_files(tmp_path)):
        written = [run_cli([*log, "--label", f"tenant={tenant}"]) for tenant in ("a", "b")]
        twice = run_cli([*log, "--label", "tenant=a", "--label", "tenant=b"])
        code, out, _ = run_cli(["report", *window, "--where", "tenant=a", "--by", "tenant"])
    assert [json.loads(result[1])["labels"] for result in written] == [{"tenant": "a"}, {"tenant": "b"}]
    assert twice[0] == 2 and "tenant given twice" in twice[2], twice
    report = json.loads(out)
    assert code == 0 and report["row_count"] == 1
    assert [line["label"] for line in report["attribution"]["lines"]] == ["a", "(no tenant)"]


def _entry(minutes: int = 3, **keys: object) -> str:
    entry: dict[str, object] = {
        "schema": 1,
        "at": iso(BASE + timedelta(minutes=minutes)),
        "provider": "openai",
        "model": "gpt-5.5",
        "tokens": {"input": 1000},
    }
    entry.update(keys)
    return json.dumps(entry)


def _with_lines(tmp: Path, lines: Sequence[str]) -> Paths:
    paths = paths_in(tmp)
    assert paths.usage_log is not None
    paths.usage_log.parent.mkdir(parents=True, exist_ok=True)
    paths.usage_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return paths


def test_by_prices_at_list_like_attribute_so_an_unpriced_plan_row_is_skipped(tmp_path: Path) -> None:
    line = _entry(model="gpt-nowhere", billing="subscription", labels={"tenant": "acme"})
    report = _report(_with_lines(tmp_path, [line]), by="tenant", groups=("real",), unpriced="skip")
    assert report.rows == [] and [skip.source for skip in report.skipped] == ["pricing"]


def _plugin_row(source: str, labels: object) -> UsageRow:
    """One row as a plugin source hands it; the labels may be any shape: the boundary checks them."""
    tokens = Tokens(input=1000)
    return UsageRow(Provider.OPENAI, "gpt-5.5", RowKind.LOG, BASE, "p-1", Billing.API, tokens, source=source, labels=labels)  # type: ignore[arg-type]


class _Source:
    """A plugin source whose rows carry the labels it is given, and one work item and one estimate."""

    name = "app-plugin"

    def __init__(self, labels: object) -> None:
        self.labels = labels

    def collect(self, ctx: Context) -> Collected:
        row = _plugin_row(self.name, self.labels)
        item = WorkItem("i-1", "a scope", Size.S)
        estimate = Estimate(Provider.OPENAI, "run-1", BASE, Decimal("1.5"), "a run", "no meter")
        return Collected(rows=[row], items=[item], estimates=[estimate])


def _plugged(paths: Paths, labels: object, **more: object) -> Report:
    config, book = defaults(paths)
    request = ReportRequest(all_projects=True, since=iso(WINDOW.start), until=iso(WINDOW.end), **more)  # type: ignore[arg-type]
    loaded = Loaded(plugins=[Plugin(name="app", sources=(_Source(labels),))])
    return build_report(request, paths, config, book, loaded)


def test_a_filtered_report_leaves_work_items_and_estimates_out(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    whole = _plugged(paths, {"tenant": "a"}, groups=("real", "api", "vendor"))
    one = _plugged(paths, {"tenant": "a"}, groups=("real", "api", "vendor"), where={"tenant": "a"})
    assert whole.vendor is not None and whole.estimates is not None and whole.estimates.shown
    assert len(one.rows) == 1 and one.vendor is None and (one.estimates is None or not one.estimates.shown)


class _Named:
    """A plugin source named like a usage-log writer: its rows must be counted on its own line, once."""

    name = "app-a"

    def collect(self, ctx: Context) -> Collected:
        return Collected(rows=[_plugin_row(self.name, {"tenant": "a"})])
