"""What the tool tells a new user to set up: install's next steps, the help texts and the doctor's setup lines."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from .. import cli
from .. import ops as ops_module
from ..config import Config, PriceBook, builtin_config, load_pricebook, parse_config
from ..models import Billing, Provider, RowKind, Tokens, UsageRow
from ..onboarding import (
    SETUP_GUIDE,
    START_HERE,
    Check,
    Found,
    Mark,
    SourceFiles,
    init_config_lines,
    setup_checks,
    source_checks,
    source_files,
)
from ..ops import ReportRequest, build_report, init_config
from .fixtures import defaults, paths_in, write_recent_claude_session


def _row(
    provider: Provider,
    billing: Billing,
    ref: str = "r",
    kind: RowKind = RowKind.SESSION,
    source: str = "cli",
    client: str = "",
) -> UsageRow:
    tokens = Tokens(input=10, output=2)
    return UsageRow(provider, "model-x", kind, None, ref, billing, tokens, source=source, client=client)


def _config(
    rules: dict[str, str],
    plans: list[dict[str, object]] | None = None,
    outside: tuple[str, ...] = (),
    **github: object,
) -> Config:
    raw = builtin_config()
    raw["subscriptions"] = plans or []
    raw["outside_scope_clients"] = list(outside)
    for name, rule in rules.items():
        raw["providers"].setdefault(name, {})["billing"] = rule
    raw["providers"]["github"].update(github)
    return parse_config(raw, "test")


def _book() -> PriceBook:
    return load_pricebook(paths_in(Path("/nonexistent-ai-cost-home")))


def _problem_texts(checks: list[Check]) -> list[str]:
    return [c.text for c in checks if c.mark is Mark.PROBLEM]


def test_init_config_prints_the_file_then_what_to_put_in_it(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    lines: list[str] = []
    assert init_config(paths, False, lines.append) == 0
    assert lines[0] == f"written {paths.user_config_file()}"
    text = "\n".join(lines)
    for needed in (
        '"subscriptions"',
        '"covers"',
        "ai-cost prices show",
        '"providers"',
        "billing",
        "ai-cost doctor",
    ):
        assert needed in text, needed
    assert lines[-1] == f"guide: {SETUP_GUIDE}"
    lines.clear()
    assert init_config(paths, False, lines.append) == 0
    assert lines == init_config_lines(paths.user_config_file(), written=False)
    assert (
        "ai-cost doctor" in lines[0] and SETUP_GUIDE in lines[0]
    ), "an existing file still says where to go next"


def test_the_help_keeps_the_guide_url_whole_at_every_terminal_width() -> None:
    for columns in ("40", "70", "80", "100", "200"):
        with mock.patch.dict(os.environ, {"COLUMNS": columns}):
            top = cli.build_parser().format_help()
        lines = top.splitlines()
        assert f"guide: {SETUP_GUIDE}" in lines, (columns, top)
        assert all(line in lines for line in START_HERE), (columns, top)


def test_a_plan_without_covers_pays_for_the_provider_the_registry_names() -> None:
    plan = [
        {"plan": "claude-max-20x", "seats": 1}
    ]  # covers is optional: the registry says the plan is anthropic's
    rows = [_row(Provider.ANTHROPIC, Billing.SUBSCRIPTION)]
    assert _problem_texts(setup_checks([], _config({"anthropic": "subscription"}, plan), _book(), rows)) == []


def test_a_cli_home_that_cannot_be_listed_is_counted_never_a_crash(tmp_path: Path) -> None:
    if os.geteuid() == 0:  # root lists any directory: the case cannot be made here
        return
    paths = paths_in(tmp_path)
    (paths.codex_home / "sessions").mkdir(parents=True)
    (paths.claude_home / "projects").mkdir(parents=True)
    for home in (paths.codex_home, paths.claude_home):
        home.chmod(0)
    try:
        found = {f.label: f.found for f in source_files(paths)}
        config, book = defaults(paths)
        report = build_report(ReportRequest(all_projects=True, hours=24.0, groups=()), paths, config, book)
    finally:
        for home in (paths.codex_home, paths.claude_home):
            home.chmod(0o755)
    assert found["Codex rollouts"] is Found.UNREADABLE and found["Claude transcripts"] is Found.UNREADABLE
    listed = [s for s in report.skipped if s.reason.startswith("cannot list")]
    assert {s.source for s in listed} == {"codex", "claude"}, "the names each collector's own skips carry"
    unread = [SourceFiles("x", "openai", 0, paths.codex_home, True, "CODEX_HOME", Found.UNREADABLE, "codex")]
    assert not [t for t in _problem_texts(source_checks(unread, [], 0)) if t.startswith("no usage found")]


def test_one_project_that_cannot_be_listed_leaves_the_others_read(tmp_path: Path) -> None:
    if os.geteuid() == 0:  # root lists any directory: the case cannot be made here
        return
    paths = paths_in(tmp_path)
    write_recent_claude_session(paths, tmp_path / "readable", messages=2)
    locked = write_recent_claude_session(paths, tmp_path / "locked", messages=1).parent
    locked.chmod(0)
    try:
        config, book = defaults(paths)
        request = ReportRequest(all_projects=True, hours=24.0, groups=("api",))
        report = build_report(request, paths, config, book)
    finally:
        locked.chmod(0o755)
    assert len(report.rows) == 2, "the readable project's rows are all there"
    assert [(s.source, s.path) for s in report.skipped if s.reason.startswith("cannot list")] == [
        ("claude", str(locked))
    ], report.skipped


def test_a_plan_with_covers_pays_only_for_what_they_name() -> None:
    plan = [{"plan": "claude-max-20x", "seats": 1, "covers": ["openai"], "attribution": "time"}]
    rows = [_row(Provider.ANTHROPIC, Billing.SUBSCRIPTION)]
    red = _problem_texts(setup_checks([], _config({}, plan), _book(), rows))
    assert [
        t for t in red if t.startswith("anthropic: used on a plan")
    ], "covers given: the registry does not add"


def test_github_rows_on_a_plan_are_paid_for_by_the_usage_report_or_the_allowance_switch() -> None:
    rows = [_row(Provider.GITHUB, Billing.SUBSCRIPTION)]
    unpaid = _problem_texts(setup_checks([], _config({}), _book(), rows))
    assert [t for t in unpaid if t.startswith("github: used on a plan")], unpaid
    for paid in ({"actions_plan_exhausted": True}, {"bill": {"scope": "user", "name": "someone"}}):
        assert _problem_texts(setup_checks([], _config({}, **paid), _book(), rows)) == [], paid


_APP = "codex_work_desktop"


def test_a_plugin_row_of_a_client_outside_scope_keeps_its_unknown_billing() -> None:
    config = _config({"xai": "api"}, outside=(_APP,))
    rows = [_row(Provider.XAI, Billing.UNKNOWN, "a", client=_APP), _row(Provider.XAI, Billing.UNKNOWN, "b")]
    billed = {row.ref: row.billing for row in ops_module._with_billing_rules(rows, config)}
    assert billed == {"a": Billing.UNKNOWN, "b": Billing.API}
