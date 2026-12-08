"""The library interface: its declared surface, instance isolation, record / price / report, segments, labels."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any
from unittest import mock

from .. import api
from ..log import MAX_LINE_BYTES
from .engine_fixtures import BOUNDARY, WHOLE, doctor_on, engine, leaky_home, log_line, surface, write_segment
from .engine_fixtures import raises_api as _raises
from .fixtures import BASE

AT = BASE + timedelta(minutes=10)
LEADS_OUT = "a link that leads outside the instance"  # the words a report and the doctor say


def _refs(report: api.Report) -> list[str]:
    return sorted(row.ref for row in report.rows)


def test_the_interface_matches_its_declared_surface() -> None:
    declared = json.loads(resources.files(__package__).joinpath("data/api-surface.json").read_text("utf-8"))
    found = surface()
    assert (
        found == declared
    ), "ai_cost.api changed — update tests/data/api-surface.json on purpose:\n" + json.dumps(
        found, indent=2, sort_keys=True
    )


def test_two_instances_do_not_see_each_other(tmp_path: Path) -> None:
    first, second = engine(tmp_path / "one"), engine(tmp_path / "two")
    first.record(api.Call("openai", "gpt-6-sol", {"input": 10}, at=AT, keys={"ref": "one"}))
    second.record(api.Call("openai", "gpt-6-sol", {"input": 10}, at=AT, keys={"ref": "two"}))
    assert _refs(first.report(WHOLE)) == ["one"] and _refs(second.report(WHOLE)) == ["two"]


def _round_trip(tmp_path: Path, provider: str, model: str, tokens: dict[str, int]) -> None:
    """record → price → report: the call's list price is the API group's figure for its one row."""
    app = engine(tmp_path / provider)
    call = api.Call(provider, model, tokens, at=AT)
    line = app.record(call)
    assert line["tokens"] == tokens and line["provider"] == provider
    quote = app.price(call)
    report = app.report(WHOLE)
    assert quote.usd is not None and quote.usd > 0 and report.api is not None
    assert abs(report.api.total_usd - quote.usd) < 1e-12, (report.api.total_usd, quote)


def test_an_anthropic_call_round_trips(tmp_path: Path) -> None:
    tokens = {"input": 1000, "output": 200, "cache_read": 5000, "cache_write_5m": 300}
    _round_trip(tmp_path, "anthropic", "claude-fable-5-2", tokens)


def test_an_openai_call_round_trips(tmp_path: Path) -> None:
    _round_trip(tmp_path, "openai", "gpt-6-sol", {"input": 1000, "cached_input": 400, "output": 200})


def test_a_google_call_round_trips(tmp_path: Path) -> None:
    _round_trip(tmp_path, "google", "gemini-3.8-flash", {"prompt": 1000, "cached": 400, "output": 200})


def test_a_deepseek_call_round_trips(tmp_path: Path) -> None:
    _round_trip(
        tmp_path, "deepseek", "deepseek-v4-pro", {"cache_hit": 1000, "cache_miss": 400, "output": 200}
    )


def test_a_refused_call_writes_nothing(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    _raises(lambda: app.record(api.Call("openai", "gpt-6-sol", {"cache_read": 5}, at=AT)), "invalid call")
    _raises(lambda: app.record(api.Call("nobody!", "m", {"input": 5}, at=AT)), "invalid call")
    _raises(lambda: app.record(api.Call("openai", "gpt-6-sol", {"input": 5}, at=AT, keys={"who": 1})), "who")
    assert not (tmp_path / "app" / "usage").exists()


def test_a_model_without_a_price_needs_the_calls_cost(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    unknown = api.Call("openai", "gpt-nowhere", {"input": 5}, at=AT)
    _raises(lambda: app.record(unknown), "no price", "give the call's cost")
    assert app.price(unknown) == api.Price(None, "no list price for openai/gpt-nowhere and no cost given")
    charged = api.Call("openai", "gpt-nowhere", {"input": 5}, cost=0.25, at=AT)
    assert app.record(charged)["cost"] == 0.25
    assert app.price(charged) == api.Price(0.25, "reported by the caller")


def test_a_call_a_provider_bills_per_unit_needs_its_cost_as_record_does(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    counted = api.Call("github", "actions", {"input": 1}, at=AT)
    _raises(lambda: app.price(counted), "invalid call", "github prices no token counter (give a cost)")
    _raises(lambda: app.record(counted), "no price", "give the call's cost")
    _raises(lambda: app.price(api.Call("github", "actions", {"bogus": 1}, at=AT)), "invalid call", "bogus")
    _raises(lambda: app.price(api.Call("github", "actions", at=AT)), "invalid call", "positive counter")


def test_a_calls_own_cost_is_its_price_for_every_provider(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    for provider, model in (("github", "actions"), ("openai", "gpt-6-sol"), ("openai", "gpt-nowhere")):
        assert app.price(api.Call(provider, model, cost=0.5, at=AT)) == api.Price(
            0.5, "reported by the caller"
        )


def test_segments_are_written_by_the_calls_utc_month(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    late = datetime(2026, 11, 1, 1, 30, tzinfo=timezone(timedelta(hours=2)))  # 2026-10-31 23:30 UTC
    app.record(api.Call("openai", "gpt-6-sol", {"input": 10}, at=late))
    app.record(api.Call("openai", "gpt-6-sol", {"input": 10}, at=BOUNDARY + timedelta(minutes=30)))
    names = sorted(path.name for path in (tmp_path / "app" / "usage").iterdir())
    assert names == ["2026-10.jsonl", "2026-11.jsonl"], names
    stored = json.loads((tmp_path / "app" / "usage" / "2026-10.jsonl").read_text("utf-8"))
    assert stored["at"] == "2026-10-31T23:30:00Z", "an aware call of another zone is stored in UTC"


def test_an_event_id_repeated_across_segments_is_read_once(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-10", [log_line(BOUNDARY - timedelta(hours=1), event_id="e-1", ref="first")])
    write_segment(root, "2026-11", [log_line(BOUNDARY + timedelta(hours=1), event_id="e-1", ref="again")])
    period = api.Period(since=BOUNDARY - timedelta(days=1), until=BOUNDARY + timedelta(days=1))
    assert _refs(engine(root).report(period)) == ["first"]


def test_a_line_over_the_atomic_write_limit_is_refused(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    probe = _encoded(_with_ref(app, "x"))  # a one-character ref: every other byte of the line is fixed
    fits = "x" * (MAX_LINE_BYTES - probe)  # one byte stays free for the newline that may precede the line
    assert _encoded(_with_ref(app, fits)) == MAX_LINE_BYTES - 1
    _raises(
        lambda: _with_ref(app, fits + "x"),
        "line too long",
        f"{MAX_LINE_BYTES} bytes",
        f"more than {MAX_LINE_BYTES}",
    )
    lines = (tmp_path / "app" / "usage" / "2026-09.jsonl").read_text("utf-8").splitlines()
    assert len(lines) == 2, "the probe and the line that fits; the longer one was never written"


def _with_ref(app: api.Engine, ref: str) -> object:
    return app.record(api.Call("openai", "gpt-6-sol", {"input": 1}, at=AT, keys={"ref": ref}))


def _encoded(line: object) -> int:
    return len((json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))


def test_a_deepseek_call_is_priced_by_its_utc_hour(tmp_path: Path) -> None:
    peak_in_utc = datetime(2026, 11, 16, 10, 30, tzinfo=timezone(timedelta(hours=8)))  # Monday 02:30 UTC
    quote = engine(tmp_path / "app").price(
        api.Call("deepseek", "deepseek-v4-pro", {"output": 1000}, at=peak_in_utc)
    )
    assert quote.note == "list price, peak", quote


def test_the_machine_users_prices_never_reach_an_instance(tmp_path: Path) -> None:
    call = api.Call("openai", "gpt-6-sol", {"input": 1_000_000}, at=AT)
    clean = engine(tmp_path / "app").price(call)
    with leaky_home(tmp_path, "leak_prices"):
        assert engine(tmp_path / "app").price(call) == clean == api.Price(2.0, "list price, standard tier")


def test_writes_open_the_file_for_appending(tmp_path: Path) -> None:
    opened = []
    real_open = os.open

    def spy(path: object, flags: int, *rest: object) -> int:
        opened.append(flags)
        return real_open(path, flags, *rest)  # type: ignore[arg-type]

    with mock.patch("os.open", side_effect=spy):
        engine(tmp_path / "app").record(api.Call("openai", "gpt-6-sol", {"input": 1}, at=AT))
    assert opened and all(
        flags & os.O_APPEND and flags & (os.O_WRONLY | os.O_RDWR) for flags in opened
    ), opened


def test_a_usage_logs_entry_naming_an_own_segment_is_read_once(tmp_path: Path) -> None:
    root = tmp_path / "app"
    engine(root).record(api.Call("openai", "gpt-6-sol", {"input": 10}, at=AT))
    (root / "config.json").write_text(json.dumps({"usage_logs": ["usage/2026-09.jsonl"]}), "utf-8")
    assert len(engine(root).report(WHOLE).rows) == 1
    for entry_name in ("", "."):
        (root / "config.json").write_text(json.dumps({"usage_logs": [entry_name]}), "utf-8")
        _raises(lambda: engine(root).report(WHOLE), "usage_logs entry", "names no log file")


def test_a_segment_that_links_out_of_the_instance_is_not_read(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-08", [])
    outside = tmp_path / "outside.jsonl"
    outside.write_text(log_line(AT, ref="outside") + "\n", encoding="utf-8")
    (root / "usage" / "2026-09.jsonl").symlink_to(outside)
    report = engine(root).report(WHOLE)
    assert report.rows == [] and [(s.path, s.reason) for s in report.skipped] == [
        (str(root / "usage" / "2026-09.jsonl"), f"{LEADS_OUT}: not read")
    ]
    assert (
        f"{root / 'usage'}/2026-09.jsonl: {LEADS_OUT}, not read" in engine(root).doctor()
    ), "doctor and reader agree"


def test_a_period_across_a_year_reads_both_years_segments(tmp_path: Path) -> None:
    app = engine(tmp_path / "app")
    new_year = datetime(2027, 1, 1, tzinfo=timezone.utc)
    for at in (new_year - timedelta(minutes=5), new_year + timedelta(minutes=5)):
        app.record(api.Call("openai", "gpt-6-sol", {"input": 1}, at=at))
    period = api.Period(since=new_year - timedelta(hours=1), until=new_year + timedelta(hours=1))
    assert len(app.report(period).rows) == 2
    assert sorted(p.name for p in (tmp_path / "app" / "usage").iterdir()) == [
        "2026-12.jsonl",
        "2027-01.jsonl",
    ]


def test_an_instance_root_that_names_nothing_is_refused_for_text_and_paths_alike(tmp_path: Path) -> None:
    make: Any = api.Instance  # a str is taken too: the type says Path
    for unnamed in ("", " ", ".", "./", "a/..", Path(""), Path("."), Path("a/..")):
        _raises(partial(make, unnamed), "must name a directory", "Path.cwd()")
    assert make(Path.cwd()).root == Path.cwd(), "the current directory, named"


def test_the_library_expands_no_home_and_names_a_log_file_for_outside_logs(tmp_path: Path) -> None:
    make: Any = api.Instance
    _raises(partial(make, "~/app"), "Instance.root", "never expanded")
    _raises(partial(make, tmp_path, outside_logs=("~/log.jsonl",)), "Instance.outside_logs", "never expanded")
    for unnamed in ("", Path("")):
        _raises(partial(make, tmp_path, outside_logs=(unnamed,)), "names a usage log file")


def test_a_linked_root_with_a_usage_link_inside_its_real_root_is_read_and_written(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "data").mkdir(parents=True)
    (real / "usage").symlink_to(real / "data")
    (tmp_path / "linked").symlink_to(real)
    app = engine(tmp_path / "linked")
    app.record(api.Call("openai", "gpt-6-sol", {"input": 1}, at=AT, keys={"ref": "kept"}))
    assert (real / "data" / "2026-09.jsonl").is_file()
    report = app.report(WHOLE)
    assert _refs(report) == ["kept"] and report.skipped == [], report.skipped


def test_the_doctor_names_a_configured_log_that_leads_nowhere(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-09", [])
    (root / "loop-a.jsonl").symlink_to(root / "loop-b.jsonl")
    (root / "loop-b.jsonl").symlink_to(root / "loop-a.jsonl")
    (root / "config.json").write_text(json.dumps({"usage_logs": ["loop-a.jsonl"]}), "utf-8")
    with doctor_on():
        problems = engine(root).doctor()
    assert (
        f"usage log {root / 'loop-a.jsonl'}: a link that leads nowhere — its lines are never read" in problems
    )


def test_an_instance_that_reads_the_clis_still_names_its_unread_month_entries(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-09", [])
    (root / "usage" / "2026-10.jsonl").mkdir()
    with doctor_on():
        problems = engine(root, read_clis=True).doctor()
    assert f"{root / 'usage'}/2026-10.jsonl: a directory named like a segment, not read" in problems, problems


def _record_at(root: Path) -> object:
    return engine(root).record(api.Call("openai", "gpt-6-sol", {"input": 1}, at=AT))


def test_record_refuses_a_segment_or_a_usage_directory_that_links_out(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "2026-09.jsonl").write_text("kept\n", "utf-8")
    segment_link = tmp_path / "one" / "usage"
    segment_link.mkdir(parents=True)
    (segment_link / "2026-09.jsonl").symlink_to(outside / "2026-09.jsonl")
    (tmp_path / "two").mkdir()
    (tmp_path / "two" / "usage").symlink_to(outside)
    for root in (tmp_path / "one", tmp_path / "two"):
        _raises(partial(_record_at, root), "cannot write", LEADS_OUT)
    assert (outside / "2026-09.jsonl").read_text("utf-8") == "kept\n", "the target outside is never written"


def test_a_dangling_and_a_looping_configured_log_are_skipped_beside_a_healthy_segment(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-09", [log_line(AT, ref="healthy")])
    (root / "dangling.jsonl").symlink_to(root / "gone.jsonl")
    (root / "loop-a.jsonl").symlink_to(root / "loop-b.jsonl")
    (root / "loop-b.jsonl").symlink_to(root / "loop-a.jsonl")
    config = {"usage_logs": ["dangling.jsonl", "loop-a.jsonl"]}
    (root / "config.json").write_text(json.dumps(config), "utf-8")
    report = engine(root).report(WHOLE)
    assert _refs(report) == ["healthy"]
    named = sorted(skip.path for skip in report.skipped)
    assert named == [str(root / "dangling.jsonl"), str(root / "loop-a.jsonl")], report.skipped


def test_a_writers_own_files_are_not_named_and_a_directory_like_a_segment_is(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-09", [log_line(AT, ref="here")])
    (root / "usage" / ".DS_Store").write_text("", "utf-8")
    (root / "usage" / "2026-09.jsonl.tmp").write_text("", "utf-8")
    (root / "usage" / "2026-10.jsonl").mkdir()  # outside the period: the doctor names it, the report does not
    report = engine(root).report(api.Period(since=BASE, until=datetime(2026, 10, 2, tzinfo=timezone.utc)))
    assert _refs(report) == ["here"]
    assert [(s.path, s.reason) for s in report.skipped] == [
        (str(root / "usage" / "2026-10.jsonl"), "a directory named like a segment: not read")
    ]
    assert engine(root).report(WHOLE).skipped == [], "a month outside the period is not the report's concern"
    assert not any("DS_Store" in w or "jsonl.tmp" in w for w in report.warnings), report.warnings
    doctor = engine(root).doctor()
    assert f"{root / 'usage'}/2026-10.jsonl: a directory named like a segment, not read" in doctor
    said = "\n".join(doctor)
    assert "DS_Store" not in said and "jsonl.tmp" not in said, said


def test_a_month_entry_that_leads_nowhere_is_a_counted_skip_never_a_silent_month(tmp_path: Path) -> None:
    root = tmp_path / "app"
    write_segment(root, "2026-08", [])
    (root / "usage" / "2026-09.jsonl").symlink_to(root / "usage" / "gone.jsonl")
    (root / "usage" / "2026-10.jsonl").symlink_to(root / "usage" / "2026-10.jsonl")
    report = engine(root).report(api.Period(since=BASE, until=datetime(2026, 10, 2, tzinfo=timezone.utc)))
    assert [(s.path, s.reason) for s in report.skipped] == [
        (str(root / "usage" / "2026-09.jsonl"), "a link that leads nowhere: not read"),
        (str(root / "usage" / "2026-10.jsonl"), "a link that leads nowhere: not read"),
    ], report.skipped
    doctor = engine(root).doctor()
    for month in ("2026-09", "2026-10"):
        assert f"{root / 'usage'}/{month}.jsonl: a link that leads nowhere, not read" in doctor, doctor
