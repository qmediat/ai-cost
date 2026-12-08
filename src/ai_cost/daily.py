"""Daily reports (ADR-0006): one run writes a day's global report and one per project touched that day.

``ai-cost daily`` — the job ``install --schedule-reports`` registers — prices the UTC day ``[00:00, 24:00)`` once
over every project and once per Claude project directory whose transcripts were written in it; each project report
is the ``--project`` scope over every source (rows of other working directories left out and counted). It writes
``<reports dir>/<date>/global.{md,json}``, ``<project dir name>.{md,json}`` and ``index.json`` (the totals per
file and the notes: a project whose working directory no transcript names, a report that failed). ``doctor`` shows
the newest index. Unpriced rows are skipped and counted, so a new model never fails the job.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Any

from .config import Config, Paths, PriceBook
from .errors import ToolError
from .groups import Report, SubscriptionShare, is_seat
from .models import ProviderSummary, Window
from .ops import ReportRequest, bill_unreadable, build_report
from .output import Emit, ensure_dir
from .remainder import NOT_CLOSED
from .render import plain, render_json, render_markdown
from .timeutil import iso, now

HEAD_LINES = 500  # transcript lines read to find the working directory: every entry carries ``cwd``


@dataclass(frozen=True)
class ProjectReport:
    """One project's files of a daily run and its two totals."""

    project_dir: str  # the Claude project directory name
    path: str  # the working directory it stands for
    markdown: str
    json_file: str
    real_usd: float
    api_usd: float
    rows: int


@dataclass(frozen=True)
class DailyIndex:
    """What one run wrote: the ``index.json`` of the day's directory."""

    day: str
    generated_at: str
    window: tuple[str, str]
    directory: str
    real_usd: float
    api_usd: float
    cash_usd: float
    rows: int
    projects: tuple[ProjectReport, ...]
    notes: tuple[str, ...]
    failures: tuple[str, ...] = ()  # a project whose report or files failed: said on stderr, exit 1
    # The day, when its GitHub usage report was read too soon after it ended or not read: the next run reads it again.
    github_provisional: tuple[str, ...] = ()
    # The providers whose day report was not closed, not read, or not asked (offline): the next runs read it again.
    providers_pending: tuple[str, ...] = ()


@dataclass(frozen=True)
class Output:
    """Where a run speaks: ``emit`` for the summary and the notes (``--quiet`` drops them), ``err`` for failures."""

    emit: Emit
    err: Emit


@dataclass
class _Built:
    """One project's report before its files are written (the plan shares are split across all of them first)."""

    folder: Path
    path: Path
    report: Report


def day_window(day: date) -> Window:
    """The UTC day, half-open: ``[00:00, 24:00)``."""
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return Window(start, start + timedelta(days=1))


def yesterday() -> date:
    """The default day of a run: the UTC day before today (a job in the morning prices the finished day)."""
    return (now() - timedelta(days=1)).date()


def _stamp(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def projects_touched(claude_home: Path, window: Window) -> list[Path]:
    """Claude project directories with a transcript written at or after the window start (a session ran in it)."""
    since = (window.start - timedelta(minutes=1)).timestamp()
    folders = sorted(p for p in (claude_home / "projects").glob("*") if p.is_dir())
    return [folder for folder in folders if any(_stamp(f) >= since for f in folder.rglob("*.jsonl"))]


def _head(path: Path, limit: int) -> Iterator[str]:
    """The first ``limit`` lines of a file; an unreadable file is no lines."""
    try:
        with path.open(errors="replace") as handle:
            yield from islice(handle, limit)
    except OSError:
        return


def _cwd_of(line: str) -> str:
    """The ``cwd`` of one transcript entry, or ``""``."""
    if '"cwd"' not in line:
        return ""
    try:
        record = json.loads(line)
    except ValueError:
        return ""
    cwd = record.get("cwd") if isinstance(record, Mapping) else None
    return cwd if isinstance(cwd, str) else ""


def _encodes_to(cwd: str, folder: Path) -> bool:
    """Whether a recorded ``cwd`` is the one the project directory's name encodes (``/`` and ``.`` as ``-``).

    The raw string or its real path (a symlinked home) must match: a stray entry from another directory never
    scopes a project (Grok, PR #90 r1).
    """
    return any(re.sub(r"[/\\.]", "-", c) == folder.name for c in {cwd, os.path.realpath(cwd)})


def project_path(project_dir: Path) -> Path | None:
    """The working directory a Claude project directory stands for: the ``cwd`` its newest transcripts record.

    The directory name encodes the path with every ``/`` and ``.`` as ``-``, which cannot be reversed; the entries
    inside carry it verbatim, and only a ``cwd`` that encodes back to this directory's name counts. ``None`` when
    none of the three newest transcripts says.
    """
    transcripts = sorted(project_dir.glob("*.jsonl"), key=_stamp, reverse=True)
    for transcript in transcripts[:3]:
        for line in _head(transcript, HEAD_LINES):
            cwd = _cwd_of(line)
            if cwd and _encodes_to(cwd, project_dir):
                return Path(cwd)
    return None


def _request(window: Window, project: Path | None) -> ReportRequest:
    """The day's request: real and api groups; unpriced rows skipped and counted (a job never fails on a new model)."""
    return ReportRequest(
        project=project,
        all_projects=project is None,
        since=iso(window.start),
        until=iso(window.end),
        groups=("real", "api"),
        unpriced="skip",
    )


def _write_pair(report: Report, base: Path) -> tuple[Path, Path]:
    """``<base>.md`` and ``<base>.json``; a directory that cannot be written is a ``ToolError``."""
    markdown, machine = base.with_suffix(".md"), base.with_suffix(".json")
    try:
        markdown.write_text(render_markdown(report), encoding="utf-8")
        machine.write_text(render_json(report, detail=False), encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"cannot write {base}.md / .json: {exc}") from exc
    return markdown, machine


def _totals(report: Report) -> tuple[float, float, float]:
    """``(real, cash, api)`` of a report; 0 for a group that was not built."""
    real = report.real.total_usd if report.real else 0.0
    cash = report.real.cash_usd if report.real else 0.0
    api = report.api.total_usd if report.api else 0.0
    return real, cash, api


def _empty_reason(report: Report) -> str:
    """Why a project's day has no rows: nothing was used, or everything it used has no price."""
    if any(skip.source == "pricing" for skip in report.skipped):
        return (
            "every row of the day is unpriced (add the models to your prices file) — not reported per project"
        )
    return "no usage rows in the day — not reported per project"


def _build_projects(
    paths: Paths, config: Config, book: PriceBook, window: Window
) -> tuple[list[_Built], list[str], list[str]]:
    """One report per project touched in the window: built, or a note (nothing to report), or a failure (an error)."""
    built: list[_Built] = []
    notes: list[str] = []
    failures: list[str] = []
    for folder in projects_touched(paths.claude_home, window):
        path = project_path(folder)
        if path is None:
            notes.append(
                f"{folder.name}: no transcript names its working directory — not reported per project"
            )
            continue
        try:
            report = build_report(_request(window, path), paths, config, book)
        except ToolError as exc:
            failures.append(f"{folder.name}: {exc}")
            continue
        if not [row for row in report.rows if not is_seat(row)]:  # a usage-report seat alone is no usage
            notes.append(f"{folder.name}: {_empty_reason(report)}")
            continue
        built.append(_Built(folder, path, report))
    return built, notes, failures


def _api_by_provider(report: Report) -> dict[str, float]:
    """The project's API-equivalent cost per provider: its weight in the split of that provider's plan."""
    usd: dict[str, float] = {}
    for line in report.api.lines if report.api else []:
        usd[line.provider.value] = usd.get(line.provider.value, 0.0) + line.usd
    return usd


def _scaled(share: SubscriptionShare, weight: float, total: float) -> SubscriptionShare:
    """The share's part for one project; the share's own note (an unknown plan, say) stays in front of the split's."""
    if total <= 0:
        text = "no project used this provider that day: the share is in global.md"
        return replace(share, usd=0.0, note=_joined(share.note, text))
    text = "the project's part, by its API-equivalent share"
    return replace(share, usd=share.usd * weight / total, note=_joined(share.note, text))


def _joined(first: str, second: str) -> str:
    return f"{first}; {second}" if first else second


def _share_plans(built: list[_Built]) -> None:
    """Split each plan's day share between the projects by their API-equivalent cost of the plan's provider.

    ADR-0003's policy, applied across the day's projects so their files sum to the global share instead of each
    repeating it (DeepSeek, PR #90 r1): to within one unit of the ninth decimal per file, each number being rounded
    on its own. A provider no project used keeps its share in the global report only.
    """
    weights = [_api_by_provider(item.report) for item in built]
    totals: dict[str, float] = {}
    for by_provider in weights:
        for provider, usd in by_provider.items():
            totals[provider] = totals.get(provider, 0.0) + usd
    note = "subscription shares here are this project's part of the day's plans (split by API-equivalent share); the whole shares are in global.md"
    for item, by_provider in zip(built, weights):
        real = item.report.real
        if real is None:
            continue
        shares = [
            _scaled(s, by_provider.get(s.provider, 0.0), totals.get(s.provider, 0.0))
            for s in real.subscriptions
        ]
        item.report = replace(
            item.report, real=replace(real, subscriptions=shares), warnings=[*item.report.warnings, note]
        )


def _write_projects(built: list[_Built], directory: Path) -> tuple[list[ProjectReport], list[str]]:
    """The files of every built project; a project whose files cannot be written is a failure, the others still land."""
    reports: list[ProjectReport] = []
    failures: list[str] = []
    for item in built:
        try:
            markdown, machine = _write_pair(item.report, directory / item.folder.name)
        except ToolError as exc:
            failures.append(f"{item.folder.name}: {exc}")
            continue
        real, _, api = _totals(item.report)
        reports.append(
            ProjectReport(
                item.folder.name,
                str(item.path),
                str(markdown),
                str(machine),
                real,
                api,
                len(item.report.rows),
            )
        )
    return reports, failures


REREAD_DAYS = (
    7  # how far back a not-final day is read again; an older one keeps its mark (daily --date re-reads it)
)


def daily_reports(paths: Paths, config: Config, book: PriceBook, day: date, out: Path, output: Output) -> int:
    """The day's reports; first every recent day whose GitHub usage report was not final when written (ADR-0007)."""
    run = _Run(paths, config, book, out, output)
    status = 0
    for earlier, written in _provisional_days(out, day, output):
        status = max(status, _reread(run, earlier, written))
    return max(status, _write_day(run, day))


def _reread(run: _Run, earlier: date, written: DailyIndex) -> int:
    """Read a not-final day again — only once its usage report can be read, so a lost access costs no rebuild."""
    failure = bill_unreadable(run.paths, run.config, earlier) if written.github_provisional else ""
    if failure:
        run.output.emit(
            f"daily {earlier}: kept as written — the GitHub usage report cannot be read ({failure})"
        )
        return 0
    reasons = ["its GitHub usage report"] if written.github_provisional else []
    reasons += [f"the {name} provider report" for name in written.providers_pending]
    run.output.emit(f"daily {earlier}: {' and '.join(reasons)} was not final when written — reading it again")
    return _write_day(run, earlier)


def _provisional_days(out: Path, day: date, output: Output) -> list[tuple[date, DailyIndex]]:
    """The last ``REREAD_DAYS`` days before ``day`` whose GitHub or provider part was not final (a missed run too)."""
    found = []
    for index in sorted(out.glob("*/index.json")) if out.is_dir() else []:
        try:
            earlier = date.fromisoformat(index.parent.name)
        except ValueError:
            continue  # not a day directory
        written = _provisional(index, output) if 0 < (day - earlier).days <= REREAD_DAYS else None
        if written is not None:
            found.append((earlier, written))
    return found


def _provisional(index: Path, output: Output) -> DailyIndex | None:
    """The written index when its day was not final, else ``None``."""
    try:
        written = read_index(index)
    except ToolError as exc:
        output.err(f"daily: {exc} — not checked for a provisional GitHub or provider report")
        return None
    return written if written.github_provisional or written.providers_pending else None


def providers_pending(report: Report) -> tuple[str, ...]:
    """The providers whose day report the next runs should read again.

    A day still open, a span not read, not asked (offline) or without data yet (an export that has not reached it) —
    for a provider whose days are the day's UTC day — a failed read too. One whose days never fit a UTC day (Alibaba's,
    a DeepSeek import taken in another zone) is never pending: reading it again cannot make it comparable.
    """
    pending = []
    for summary in report.provider_reports:
        still_open = any(c.why_not == NOT_CLOSED for c in summary.days)
        unfinished = still_open or summary.unreadable or summary.offline or summary.missing
        if unfinished and summary.utc_days:
            pending.append(summary.provider.value)
    return tuple(pending)


def _not_final(report: Report, day: date) -> tuple[str, ...]:
    """The day, when its GitHub usage report was read too soon, could not be read, or had lines it could not read."""
    bill = report.github_bill
    unsure = bill is not None and (bill.provisional or bill.missing or bill.unreadable_lines)
    return (day.isoformat(),) if unsure else ()


@dataclass(frozen=True)
class _Run:
    """What every day of one ``daily`` run shares."""

    paths: Paths
    config: Config
    book: PriceBook
    out: Path
    output: Output


def _write_day(run: _Run, day: date) -> int:
    """Write the day's global report, one per project and the index; exit 1 when a project failed (said on ``err``).

    A day already written whose usage report cannot be read now keeps its files — a re-read or a hand-run
    ``daily --date``: a failed read never replaces one that worked.
    """
    window = day_window(day)
    directory = run.out / day.isoformat()
    ensure_dir(directory, "reports directory")
    overall = build_report(_request(window, None), run.paths, run.config, run.book)
    keep = (
        _why_keep(overall, directory / "global.json", run.output)
        if (directory / "index.json").is_file()
        else ""
    )
    if keep:
        run.output.emit(f"daily {day}: kept as written — {keep}")
        return 0
    _write_pair(overall, directory / "global")
    built, notes, failures = _build_projects(run.paths, run.config, run.book, window)
    _share_plans(built)
    projects, write_failures = _write_projects(built, directory)
    failures += write_failures
    real, cash, api = _totals(overall)
    index = DailyIndex(
        day=day.isoformat(),
        generated_at=iso(now()),
        window=overall.window_iso,
        directory=str(directory),
        real_usd=real,
        api_usd=api,
        cash_usd=cash,
        rows=len(overall.rows),
        projects=tuple(projects),
        notes=tuple(notes),
        failures=tuple(failures),
        github_provisional=_not_final(overall, day),
        providers_pending=providers_pending(overall),
    )
    _write_index(directory / "index.json", index)
    _say_day(day, index, run.output)
    return 1 if failures else 0


def _why_keep(overall: Report, written: Path, output: Output) -> str:
    """Why the written day keeps its files ("" when the new report may replace it).

    A failed read never replaces one that worked: the GitHub usage report that could not be read again, or a provider
    whose day the written report compared and the new one cannot (unreadable, not asked, no data now). A provider that
    had nothing before has nothing to lose, so it never holds back what the others add; nor does a written report that
    cannot be read (said on ``err``), which is no report that worked.
    """
    bill = overall.github_bill
    if bill is not None and bill.missing:
        return "the GitHub usage report could not be read again"
    had = compared_providers(written)
    if had is None:
        output.err(f"daily: {written} cannot be read — the new report replaces it")
        had = set()
    lost = sorted(
        {s.provider.value for s in overall.provider_reports if s.provider.value in had and _unread(s)}
    )
    return f"the provider report of {', '.join(lost)} compared this day before and cannot now" if lost else ""


def _unread(summary: ProviderSummary) -> bool:
    """Whether the new report compares nothing of a provider because its day could not be read.

    A span not read, not asked or without data is a loss. A day read but not compared for a local reason (a ledger
    row, a row without a price) is what the local records say now: the new report replaces the written one.
    """
    return not summary.compared and bool(summary.unreadable or summary.offline or summary.missing)


def compared_providers(report_json: Path) -> set[str] | None:
    """The providers whose day a written report compared; ``None`` when the file cannot be read."""
    try:
        data = json.loads(report_json.read_text(encoding="utf-8"))
        summaries = data.get("provider_reports") or []
        return {str(s["provider"]) for s in summaries if any(not d.get("why_not") for d in s.get("days", []))}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


def _say_day(day: date, index: DailyIndex, output: Output) -> None:
    output.emit(
        f"daily {day}: real {index.real_usd:.2f} USD, api-only {index.api_usd:.2f} USD, {index.rows} row(s), "
        f"{len(index.projects)} project(s) → {index.directory}"
    )
    for note in index.notes:
        output.emit(f"  note: {note}")
    for failure in index.failures:
        output.err(f"daily {day}: FAIL {failure}")


def _write_index(path: Path, index: DailyIndex) -> None:
    try:
        path.write_text(json.dumps(plain(index), indent=2), encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"cannot write {path}: {exc}") from exc


def newest_index_file(reports_dir: Path) -> Path | None:
    """The ``index.json`` of the latest day directory (dates sort as names), or ``None`` when there is none."""
    files = sorted(reports_dir.glob("*/index.json")) if reports_dir.is_dir() else []
    return files[-1] if files else None


def read_index(path: Path) -> DailyIndex:
    """An ``index.json`` back as a ``DailyIndex``; a file that is not one is a ``ToolError`` naming it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        projects = tuple(ProjectReport(**_fields(ProjectReport, item)) for item in data["projects"])
        own = {**_fields(DailyIndex, data), "window": tuple(data["window"]), "notes": tuple(data["notes"])}
        own["failures"] = tuple(data.get("failures", ()))
        own["github_provisional"] = tuple(data.get("github_provisional", ()))
        own["providers_pending"] = tuple(data.get("providers_pending", ()))
        return DailyIndex(**{**own, "projects": projects})
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ToolError(f"{path} is not a daily index: {exc.__class__.__name__}: {exc}") from exc


def _fields(kind: type[Any], data: Any) -> dict[str, Any]:
    """The dataclass's own keys of a JSON object (``plain`` also wrote the properties); a non-object is a TypeError.

    A key the file lacks is left to the dataclass: a default fills it, a required one is the constructor's TypeError.
    """
    if not isinstance(data, Mapping):
        raise TypeError(f"expected an object, got {type(data).__name__}")
    return {field.name: data[field.name] for field in fields(kind) if field.name in data}
