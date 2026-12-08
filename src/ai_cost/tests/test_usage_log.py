"""The usage log: the schema, provider-native counters, validation as counted skips, event ids, windows."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from unittest import mock

from ..collectors.usage_log import collect_usage_log
from ..models import Billing, Provider, RowKind
from ..timeutil import iso
from .fixtures import BASE, WINDOW


def _line(**fields: object) -> str:
    entry: dict[str, object] = {
        "schema": 1,
        "at": iso(BASE + timedelta(minutes=3)),
        "provider": "openai",
        "model": "gpt-5.5",
    }
    entry.update(fields)
    return json.dumps(entry)


def _write(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _isolated(tmp_path: Path) -> mock._patch_dict:
    """Every path the CLI reads under ``tmp_path``: the developer's own config and prices never decide a test."""
    env = {
        "AI_COST_CONFIG_DIR": str(tmp_path / "cfg"),
        "AI_COST_CONFIG": str(tmp_path / "cfg" / "config.json"),
        "AI_COST_PRICES": str(tmp_path / "cfg" / "prices.json"),
        "AI_COST_STATE_DIR": str(tmp_path / "state"),
        "AI_COST_USAGE_LOG": str(tmp_path / "default-usage.jsonl"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude"),
        "CODEX_HOME": str(tmp_path / ".codex"),
        "GEMINI_CLI_HOME": str(tmp_path / ".gemini"),
        "AI_COST_OFFLINE": "1",
    }
    return mock.patch.dict(os.environ, env)


def test_lines_become_rows_with_their_providers_counters_billing_and_scope(tmp_path: Path) -> None:
    log = _write(
        tmp_path / "usage.jsonl",
        [
            _line(
                tokens={"input": 1200, "cached_input": 800, "output": 300},
                ref="job-42",
                branch="feat/x",
                pr="17",
                tags=["ci"],
            ),
            _line(
                provider="anthropic",
                model="claude-sonnet-5",
                tokens={"input": 10, "cache_read": 5},
                billing="subscription",
            ),
            _line(provider="google", model="gemini-3.8-flash", cost=0.0123, source="my-app"),
            _line(at=iso(BASE + timedelta(hours=5)), tokens={"input": 1}),  # outside the window
        ],
    )
    collected, warnings = collect_usage_log([log, tmp_path / "missing.jsonl"], WINDOW)
    assert warnings == [] and collected.skipped == []
    openai, anthropic, google = collected.rows
    assert openai.kind is RowKind.LOG and openai.provider is Provider.OPENAI
    assert openai.tokens.input == 1200 and openai.tokens.cached_input == 800 and openai.tokens.output == 300
    assert openai.billing is Billing.API and openai.ref == "job-42"
    assert openai.scope.branch == "feat/x" and openai.scope.pr == "17" and openai.scope.paths == ("ci",)
    assert anthropic.billing is Billing.SUBSCRIPTION and anthropic.tokens.cache_read == 5
    assert google.cost_reported == 0.0123 and google.billing is Billing.API and google.ref == "usage"


def test_a_repeated_event_id_counts_once(tmp_path: Path) -> None:
    log = _write(
        tmp_path / "u.jsonl",
        [_line(event_id="e1", tokens={"input": 1})] * 3 + [_line(tokens={"input": 1})] * 2,
    )
    collected, _ = collect_usage_log([log], None)
    assert len(collected.rows) == 3, "one for e1, two without an id"


def test_the_default_log_named_again_in_the_config_is_read_once(tmp_path: Path) -> None:
    from ..collectors.usage_log import _unique

    default = tmp_path / "data" / "ai-cost" / "usage.jsonl"
    same = tmp_path / "data" / ".." / "data" / "ai-cost" / "usage.jsonl"
    assert _unique([default, same, tmp_path / "other.jsonl"], []) == [default, tmp_path / "other.jsonl"]


def test_a_logged_alias_is_checked_by_the_lines_own_day(tmp_path: Path) -> None:
    """``log --at``: gemini-pro-latest is priced on 2026-05-12 (2.5 Pro's window), unpriced on 2026-05-10 (no window)."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from .. import cli

    target = str(tmp_path / "u.jsonl")
    line = ["log", "--provider", "google", "--model", "gemini-pro-latest", "--prompt", "10", "--log", target]
    with _isolated(tmp_path), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
        priced = cli.main([*line, "--at", "2026-05-12T09:00:00Z"])
        before = cli.main([*line, "--at", "2026-05-10T09:00:00Z"])
    assert (priced, before) == (
        0,
        2,
    ), "the reader prices each line by its own day; the writer checks the same day"


def test_thoughts_count_as_output_and_the_cli_offers_every_logged_counter(tmp_path: Path) -> None:
    with _isolated(tmp_path):
        _run_test_thoughts_count_as_output_and_the_cli_offers_every_logged_counter(tmp_path)


def _run_test_thoughts_count_as_output_and_the_cli_offers_every_logged_counter(tmp_path: Path) -> None:
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from .. import cli
    from ..collectors.usage_log import COUNTERS, LOG_COUNTERS

    log = _write(
        tmp_path / "usage.jsonl", [_line(provider="google", tokens={"prompt": 5, "output": 2, "thoughts": 7})]
    )
    collected, warnings = collect_usage_log([log], None)
    assert (
        collected.rows[0].tokens.output == 9 and not warnings
    ), "thoughts fold into output, no unknown-key warning"
    assert (
        set(LOG_COUNTERS) >= COUNTERS - {"requests", "web_search", "reviews"} and "thoughts" in LOG_COUNTERS
    )
    target = str(tmp_path / "u.jsonl")
    with redirect_stdout(io.StringIO()):
        for name in LOG_COUNTERS:  # every counter the reader knows has a flag the parser accepts
            flags = [
                "--provider",
                "acme",  # no formula of its own: any counter, with a cost
                "--model",
                "m",
                "--cost",
                "0.01",
                f"--{name.replace('_', '-')}",
                "1",
            ]
            assert cli.main(["log", *flags, "--log", target]) == 0, name
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        code = cli.main(
            ["log", "--provider", "openai", "--model", "gpt-99-unlisted", "--input", "1", "--log", target]
        )
    assert (
        code == 2 and "no list price" in err.getvalue()
    ), "a listed provider with an unpriced model is refused too"


def test_a_cost_only_line_reaches_the_api_group_and_a_bad_line_of_another_window_is_not_this_windows_skip(
    tmp_path: Path,
) -> None:
    from ..groups import api_group
    from .fixtures import defaults, paths_in

    config, book = defaults(paths_in(tmp_path))
    log = _write(
        tmp_path / "u.jsonl",
        [
            _line(provider="github", model="copilot-code-review", cost=0.04),
            _line(
                tokens={"input": -1}, at=iso(BASE - timedelta(days=40))
            ),  # malformed, and of another window
            _line(tokens={"input": -1}),  # malformed, in this window
        ],
    )
    collected, _ = collect_usage_log([log], WINDOW, book)
    assert len(collected.rows) == 1 and len(collected.skipped) == 1, [s.reason for s in collected.skipped]
    assert round(api_group(collected.rows, book, config).total_usd, 4) == 0.04, "the reported charge, not 0"


def test_the_reader_folds_native_deepseek_counters_of_a_tiers_priced_model_like_the_writer(
    tmp_path: Path,
) -> None:
    """A line an app wrote without the book still counts: hit + miss is input, hit is cached; both spellings are a skip."""
    from ..config import load_pricebook
    from .fixtures import paths_in

    paths = paths_in(tmp_path)
    paths.user_prices_file().parent.mkdir(parents=True, exist_ok=True)
    paths.user_prices_file().write_text(
        json.dumps(
            {
                "schema": 1,
                "providers": {"deepseek": {"models": {"deepseek-tiers": {"input": 1.0, "output": 2.0}}}},
            }
        )
    )
    book = load_pricebook(paths)
    log = _write(
        tmp_path / "u.jsonl",
        [
            _line(
                provider="deepseek",
                model="deepseek-tiers",
                tokens={"cache_hit": 4, "cache_miss": 15, "output": 10},
            ),
            _line(
                provider="deepseek",
                model="deepseek-tiers",
                tokens={"input": 19, "cache_hit": 4, "output": 10},
            ),
            _line(provider="acme", model="m1", tokens={"cached_input": 5, "output": 1}, cost=0.01),
        ],
    )
    collected, _ = collect_usage_log([log], None, book)
    assert [(r.tokens.input, r.tokens.cached_input, r.tokens.cache_hit) for r in collected.rows] == [
        (19, 4, 0),
        (0, 5, 0),
    ], "folded like the writer; an unlisted provider keeps every known counter"
    assert [s.reason for s in collected.skipped] == [
        "line 2: cache_hit/cache_miss and input/cached_input are two spellings of the same usage: give one"
    ], [s.reason for s in collected.skipped]


def test_a_repeated_event_that_only_lends_its_stamp_is_not_counted_twice(tmp_path: Path) -> None:
    log = _write(
        tmp_path / "usage.jsonl",
        [
            _line(tokens={"input": 1}, event_id="e-1", labels=["x"]),
            _line(tokens={"input": 1}, event_id="e-1", labels=["x"], origin_session="sess-1"),
        ],
    )
    collected, warnings = collect_usage_log([log], WINDOW)
    assert len(collected.rows) == 1 and collected.rows[0].origin_session == "sess-1"
    assert warnings == [
        f"{log}: 1 line(s) carry a `labels` key the reader does not use: usage counted, labels ignored"
    ], warnings
