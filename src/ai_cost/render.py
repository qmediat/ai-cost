"""Reports as markdown (for people), JSON (for machines) or plain text; every line of output is produced here."""

from __future__ import annotations

import dataclasses
import inspect
import json
import math
import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any

from .estimates import Estimates, amount
from .groups import (
    INVOICE_ATTRIBUTION,
    ApiGroup,
    AttributionGroup,
    Line,
    RealGroup,
    Report,
    SubscriptionShare,
    VendorGroup,
)
from .models import (
    STATED_PLACES,
    BillSubtotal,
    BillSummary,
    DayComparison,
    Estimate,
    Provider,
    ProviderSummary,
    Tokens,
)
from .remainder import interval, span_text
from .timeutil import iso

if TYPE_CHECKING:  # annotations only: the core's leaf modules import no report logic
    from .identity import SessionSelection
    from .permodel import ModelLine


def _fmt_usd(value: float) -> str:
    return f"{value:.2f}"


def _fmt_int(value: float) -> str:
    return f"{int(value):,}".replace(",", " ")


def _millions(value: float) -> str:
    return f"{value / 1e6:.2f} M"


def md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """A GFM table with no pipes inside cells."""
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell).replace("|", "/") for cell in row) + " |")
    return "\n".join(lines)


def tokens_brief(tokens: Tokens) -> str:
    """The non-zero counters of a line, in millions where they are tokens."""
    parts = []
    for name in (
        "input",
        "output",
        "cache_read",
        "cache_write_5m",
        "cache_write_1h",
        "cached_input",
        "prompt",
        "cached",
        "cache_hit",
        "cache_miss",
    ):
        value = getattr(tokens, name)
        if value:
            parts.append(f"{name} {_millions(value)}")
    if tokens.reviews:
        parts.append(f"reviews {tokens.reviews}")
    if tokens.minutes:
        parts.append(f"minutes {tokens.minutes}")
    return ", ".join(parts)


def _share_cells(share: SubscriptionShare) -> list[Any]:
    """A share's row; one the usage report states has no seat count and, after a price change, no single price."""
    invoice = share.attribution == INVOICE_ATTRIBUTION
    monthly = "—" if invoice and not share.monthly_usd else _fmt_usd(share.monthly_usd)
    return [share.plan, "—" if invoice else share.seats, monthly, share.attribution, _fmt_usd(share.usd)]


_ONE_SESSION = (
    "One session: no subscription fee is allocated to it (a plan row costs 0 here; its list price is in section 2) "
    "+ pay-per-token API keys at list price. No promos, no negotiated discounts."
)


_FILTERED = (
    "Labels {said}: a selection of the period carries no subscription fee (a plan row costs 0 here; its list price "
    "is in section 2) + pay-per-token API keys at list price. No promos, no negotiated discounts."
)


def _no_share_basis(report: Report) -> str:
    """Why the real group carries no plan share ("" when it does): one session, or a label filter."""
    if report.selection is not None:
        return _ONE_SESSION
    if report.where:
        said = ", ".join(f"{key}={value}" for key, value in sorted(report.where.items()))
        return _FILTERED.format(said=said)
    return ""


def _real_section(group: RealGroup, hours: float, no_share: str = "") -> list[str]:
    basis = (
        no_share
        or f"Subscriptions prorated to the window ({hours:.1f} h of a 730 h month) + pay-per-token API keys at list price. No promos, no negotiated discounts."
    )
    lines = [
        "",
        f"## 1. Real cost (what you paid): {_fmt_usd(group.total_usd)} USD",
        "",
        basis,
        "",
        md_table(
            ["Subscription", "Seats", "Monthly USD", "Attribution", "Share USD"],
            [_share_cells(s) for s in group.subscriptions],
        ),
        "",
        md_table(
            ["Provider", "Model / line", "Records", "USD", "Note"],
            [
                [
                    line.provider.value,
                    line.label,
                    line.calls,
                    _fmt_usd(line.usd),
                    "; ".join(sorted(line.notes)),
                ]
                for line in group.usage
            ],
        ),
        "",
        f"Cash (API keys): **{_fmt_usd(group.cash_usd)} USD** · subscriptions share: **{_fmt_usd(group.subscription_usd)} USD** · total: **{_fmt_usd(group.total_usd)} USD**",
    ]
    return lines


def _api_section(group: ApiGroup) -> list[str]:
    return [
        "",
        f"## 2. API-only cost (as if no subscription existed): {_fmt_usd(group.total_usd)} USD",
        "",
        "Every token at the provider's pay-per-use list price (cache tiers applied, since that is how the APIs bill). GitHub: the usage report's gross amounts (before included credits and minutes); without one a Copilot review is a count and Actions billable minutes are at the per-minute list price.",
        "",
        md_table(
            ["Provider", "Model", "Records", "Model calls", "Tokens", "USD", "Notes"],
            [
                [
                    line.provider.value,
                    line.label,
                    line.calls,
                    line.model_calls or "",
                    tokens_brief(line.tokens),
                    _fmt_usd(line.usd),
                    "; ".join(sorted(line.notes)),
                ]
                for line in group.lines
            ],
        ),
    ]


def _models_section(models: Sequence[ModelLine]) -> list[str]:
    """One row per model: its tokens once, the cash the real group counts and how it was paid, its list price."""
    if not models:
        return []
    rows = [
        [
            m.provider.value,
            m.model,
            m.records,
            m.model_calls or "",
            tokens_brief(m.tokens),
            _fmt_usd(m.paid_usd),
            "; ".join(payment.text for payment in m.payments),
            _fmt_usd(m.api_usd) + (" (no list price: reported)" if m.api_unlisted else ""),
        ]
        for m in models
    ]
    return [
        "",
        "## Per model",
        "",
        "Paid: the cash of the real group, split by how it was paid and what the amount rests on (list price, a "
        "figure the tool reported, a ledger, the usage report, a provider report, or no amount of its own). A plan row "
        "costs no cash here; its list price is beside it.",
        "",
        md_table(
            [
                "Provider",
                "Model",
                "Records",
                "Model calls",
                "Tokens",
                "Paid USD",
                "How it was paid",
                "API list USD",
            ],
            rows,
        ),
    ]


def _vendor_scope(group: VendorGroup) -> str:
    bands = ", ".join(
        f"{size.value}×{count}"
        for size, count in sorted(group.band_counts.items(), key=lambda kv: kv[0].value)
    )
    return (
        f"Scope: {len(group.items)} items ({bands}) → {group.base_hours[0]:.0f}–{group.base_hours[1]:.0f} base hours; "
        f"integration/review/release allowance +{group.integration_pct:.0f}%; package minimum "
        f"{group.package_min_hours:.0f} h, rounded to {group.package_round_hours:.0f} h. Junior/mid/senior differ in "
        "rate AND in time (time factor); juniors' work is reviewed by a senior (senior review)."
    )


def _vendor_table(group: VendorGroup) -> str:
    header = ["Staffing", f"Rate {group.currency}/h", "Time factor", "Senior review", "Hours", "Working days"]
    rows = [
        [
            o.staffing,
            o.rate,
            o.time_factor,
            f"{o.senior_review_pct:.0f}%",
            f"{o.hours[0]}–{o.hours[1]}",
            f"{o.days[0]}–{o.days[1]}",
            f"{_fmt_int(o.cost[0])}–{_fmt_int(o.cost[1])}",
        ]
        for o in group.options
    ]
    return md_table([*header, f"Quote {group.currency}"], rows)


def _vendor_section(group: VendorGroup) -> list[str]:
    title = f"## 3. Vendor quote (what an outside firm would charge): profile `{group.profile}`"
    lines = ["", title, "", group.description, "", _vendor_scope(group), "", _vendor_table(group)]
    if 0 < len(group.items) <= 60:
        items = md_table(["ID", "Size", "Title"], [[i.id, i.size.value, i.title] for i in group.items])
        lines += ["", "<details><summary>Items</summary>", "", items, "", "</details>"]
    return lines


def _attribution_section(group: AttributionGroup) -> list[str]:
    rows = [
        [
            line.label,
            line.calls,
            _fmt_usd(line.api_usd),
            _fmt_usd(line.usd_context),
            _fmt_usd(line.cash_usd),
            _fmt_usd(line.subscription_usd),
            _fmt_usd(line.real_usd),
            ", ".join(line.keys[:8]) + (f" +{len(line.keys) - 8} more" if len(line.keys) > 8 else ""),
        ]
        for line in group.lines
    ]
    return [
        "",
        f"## 4. Attribution ({group.heading})",
        "",
        f"Policy: {group.policy}.",
        "",
        md_table(
            [
                "Label",
                "Records",
                "API USD",
                "of which context",
                "Cash USD",
                "Subscription USD",
                "Real USD",
                "Keys",
            ],
            rows,
        ),
        "",
        f"Sum of the lines: API-only **{_fmt_usd(group.total_api_usd)} USD**, real **{_fmt_usd(group.total_real_usd)} USD** (the window's API-only and real totals).",
    ]


def _exact(value: Decimal | None) -> str:
    return "?" if value is None else format(value, "f")


def _subtotal_rows(sums: Sequence[BillSubtotal]) -> list[list[Any]]:
    return [
        [
            s.product,
            s.sku,
            s.unit,
            s.lines,
            _exact(s.quantity),
            _exact(s.gross),
            _exact(s.discount),
            _exact(s.net),
        ]
        for s in sums
    ]


_SUBTOTAL_HEADERS = ["Product", "SKU", "Unit", "Lines", "Quantity", "Gross USD", "Included USD", "Net USD"]


def _bill_section(bill: BillSummary) -> list[str]:
    """The usage report's own figures, exact: what the GitHub lines above sum, what they leave out, what is missing."""
    span = (
        f"{bill.days[0].isoformat()}..{bill.days[-1].isoformat()} ({len(bill.days)})" if bill.days else "none"
    )
    out = [
        "",
        f"## GitHub usage report ({bill.account})",
        "",
        f"Read {iso(bill.read_at)}. Whole UTC days in the totals: {span}. The report's own figures, exact; "
        "the API-only group sums the gross amounts, the real group the net (seats as subscription shares).",
    ]
    if bill.counted:
        out += ["", md_table(_SUBTOTAL_HEADERS, _subtotal_rows(bill.counted))]
    if bill.left_out:
        out += [
            "",
            "Left out of the whole days (not AI-assisted work, or Actions of a repository not named with --github):",
        ]
        out += ["", md_table(_SUBTOTAL_HEADERS, _subtotal_rows(bill.left_out))]
    if bill.outside:
        rows = [
            [d.day.isoformat(), d.why, d.lines, _exact(d.gross), _exact(d.discount), _exact(d.net)]
            for d in bill.outside
        ]
        out += ["", "Days the window only touches — their counted lines, not in the totals:", ""]
        out += [md_table(["Day", "Why", "Lines", "Gross USD", "Included USD", "Net USD"], rows)]
    out += ["", *(f"- not read: {month}" for month in bill.missing)] if bill.missing else []
    return out


_DAY_HEADERS = [
    "Day",
    "Provider gross",
    "Provider net",
    "Local API",
    "Local real",
    "Untracked API",
    "Untracked real",
]


def _provider_section(summary: ProviderSummary) -> list[str]:
    """A provider's day reports, exact: each compared day and its differences, the days not compared, the spans without data."""
    out = [
        "",
        f"## Provider report: {summary.provider.value} ({summary.source})",
        "",
        f"The provider's own figures, exact{_converted_clause(summary)}, against this machine's records of the same "
        "interval. The provider's report covers the whole account — every machine, key and project — so a positive "
        "difference, booked as untracked (API: gross, real: net), is what this machine did not record; a negative "
        "one is only said (ADR-0008).",
    ]
    if summary.compared:
        out += ["", md_table(_DAY_HEADERS, [_compared_row(c) for c in summary.compared])]
        out += _request_lines(summary.compared)
    if summary.not_compared:
        rows = [
            [interval(c.day), c.why_not, _exact(c.day.gross), _exact(c.day.net), c.day.currency]
            for c in summary.not_compared
        ]
        out += ["", "Days not compared — their amounts, not in the totals:", ""]
        out += [md_table(["Day", "Why", "Gross", "Net", "Currency"], rows)]
    out += _rate_lines(summary)
    out += [f"- no data: {span_text(span)}" for span in summary.missing]
    out += [f"- could not read: {span_text(span)}" for span in summary.unreadable]
    return out


def _converted_clause(summary: ProviderSummary) -> str:
    """How a converted amount is rounded, for a report that converted one; nothing for one that did not."""
    converted = any(line.rate_note and not line.excluded for c in summary.days for line in c.day.lines)
    return (
        f" (another currency: at the provider's own rate, to {STATED_PLACES} decimals)" if converted else ""
    )


def _rate_lines(summary: ProviderSummary) -> list[str]:
    """The provider's own conversion of each day's usage lines: a converted amount is never shown without its rate."""
    lines = []
    for compared in summary.days:
        notes = sorted(
            {line.rate_note for line in compared.day.lines if line.rate_note and not line.excluded}
        )
        if notes:
            rates = "; ".join(notes)
            day, places = interval(compared.day), f"to {STATED_PLACES} decimals"
            lines.append(f"- {day} in USD by the provider's own rate, {places}: {rates}")
    return lines


def _compared_row(compared: DayComparison) -> list[Any]:
    day = compared.day
    return [
        interval(day),
        _exact(day.gross),
        _exact(day.net),
        _exact(compared.local_api),
        _exact(compared.local_real),
        _exact(compared.api_diff),
        _exact(compared.real_diff),
    ]


def _nothing_counted(compared: DayComparison) -> bool:
    """0 requests on both sides and no local row without a count: nothing to set side by side."""
    return compared.day.requests == 0 and compared.local_requests == 0 and compared.uncounted_rows == 0


def _request_lines(compared: Sequence[DayComparison]) -> list[str]:
    """The provider's request count beside the local rows that count requests (the others are counted apart)."""
    lines = []
    for c in compared:
        if c.day.requests is None or _nothing_counted(c):
            continue
        rest = f", {c.uncounted_rows} local row(s) without a request count" if c.uncounted_rows else ""
        unknown = f", {c.unknown_rows} of unknown billing" if c.unknown_rows else ""
        lines.append(
            f"- {interval(c.day)}: provider {c.day.requests} request(s), local {c.local_requests}{rest}{unknown}"
        )
    return ["", *lines] if lines else []


def _unstamped_section(selection: SessionSelection | None) -> list[str]:
    """A session report's rows without a session stamp: listed, never summed."""
    if selection is None or not selection.unstamped:
        return []
    rows = [[u.source, u.provider, u.model, u.rows] for u in selection.unstamped]
    return [
        "",
        f"## Not in this session's sum — {selection.unstamped_rows} row(s) of its span without a session stamp",
        "",
        md_table(["Source", "Provider", "Model", "Rows"], rows),
    ]


def _estimates_cell(estimates: Estimates | None) -> list[str]:
    """The cell under a cost table: one line per kind of estimated run, headed so it cannot be read as a cost."""
    if estimates is None or not estimates.shown:
        return []
    kinds: dict[tuple[str, str, str], list[Estimate]] = {}
    for item in estimates.shown:
        kinds.setdefault((item.provider.value, item.what, item.why), []).append(item)
    lines: list[str] = []
    for (provider, what, why), items in sorted(kinds.items()):
        total = amount(sum((item.usd for item in items), Decimal(0)))
        lines += [
            "",
            f"Estimated, not measured ({provider}: {what}): {len(items)} run(s), {total} USD — {why}; "
            "in no sum of this report",
        ]
    return lines


def _title(report: Report, hours: float) -> str:
    window = f"{report.window_iso[0]} → {report.window_iso[1]} ({hours:.1f} h)"
    if report.selection is None:
        return f"# AI cost report — {window}"
    first, last = report.selection.turns
    turns = f"turns {first} → {last}, " if first else ""
    return f"# AI cost report — session {report.selection.session} — {turns}read {window}"


def render_markdown(report: Report) -> str:
    """The human report."""
    hours = report.window.hours()
    out = [
        _title(report, hours),
        "",
        f"Sources: {', '.join(report.sources) or 'nothing found'}. Prices checked {report.prices_checked_at}. Generated by ai-cost {report.version} on {report.generated_at}.",
    ]
    if report.skipped:
        out += [
            "",
            f"- ⚠ {len(report.skipped)} file(s) or record(s) skipped (see `doctor` / `--format json` for the list)",
        ]
    out += [f"- ⚠ {warning}" for warning in report.warnings]
    out += _cost_sections(report, hours)
    if report.vendor:
        out += _vendor_section(report.vendor)
    if report.attribution:
        out += _attribution_section(report.attribution)
    if report.github_bill:
        out += _bill_section(report.github_bill)
    for summary in report.provider_reports:
        out += _provider_section(summary)
    out += _unstamped_section(report.selection) + _summary_section(report)
    return "\n".join(out) + "\n"


def _cost_sections(report: Report, hours: float) -> list[str]:
    """Real cost, API-only and per model, with the estimates' cell directly under the first cost table shown."""
    cell, out = _estimates_cell(report.estimates), []
    if report.real:
        out += _real_section(report.real, hours, _no_share_basis(report)) + cell
        cell = []
    if report.api:
        out += _api_section(report.api) + cell
        cell = []
    return out + _models_section(report.models) + cell


def _summary_section(report: Report) -> list[str]:
    if not (report.real and report.api):
        return []
    real = (
        "Real (API keys; no subscription share for one session)"
        if report.selection
        else "Real (API keys; no subscription share for a label filter)" if report.where else None
    )
    rows: list[list[Any]] = [
        [real or "Real (subscriptions share + API keys)", _fmt_usd(report.real.total_usd)],
        ["API-only equivalent", _fmt_usd(report.api.total_usd)],
    ]
    if report.vendor:
        rows += [
            [
                f"Vendor quote, {o.staffing} option",
                f"{_fmt_int(o.cost[0])}–{_fmt_int(o.cost[1])} {report.vendor.currency}",
            ]
            for o in report.vendor.options
        ]
    return ["", "## Summary", "", md_table(["Group", "USD"], rows)]


def render_text(report: Report) -> str:
    """Markdown without the pipes: readable in a terminal that drops tables."""
    text = render_markdown(report)
    return re.sub(r"^\|", "", text, flags=re.M).replace(" | ", "  ").replace("|", "")


# the precision a usage report states: every computed fraction leaves a JSON output at nine decimals
_AMOUNT_STEP = Decimal((0, (1,), -STATED_PLACES))  # built without a context: the host's never reaches it
# its own context, so a host application's precision and traps never reach the rounding
_AMOUNT_CONTEXT = Context(prec=34, rounding=ROUND_HALF_EVEN, traps=[])
# beyond it a float has no decimals left to round, and the quantize would overflow its context
_AMOUNT_LIMIT = 1e15


def amount_float(value: float) -> float:
    """A computed number as a JSON number of nine decimals, half-even: no ``17.361805999999998`` in a file.

    An int (``sum`` of nothing is ``0``) and a float subclass are read as the plain float they hold; a result that
    rounds to zero is ``0.0``, never ``-0.0``. NaN and the infinities are left as they are: they are no amount, and
    rounding must not hide them.
    """
    number = float(value)
    if not math.isfinite(number) or abs(number) >= _AMOUNT_LIMIT:
        return number
    rounded = float(Decimal(repr(number)).quantize(_AMOUNT_STEP, context=_AMOUNT_CONTEXT))
    return rounded if rounded else 0.0


_SCALAR_CONVERTERS: list[tuple[type, Callable[[Any], Any]]] = [
    (Decimal, lambda v: format(v, "f")),  # an amount of a usage report, exact as text
    (Enum, lambda v: v.value),  # before float: a float-mixin enum is written as its value
    (float, amount_float),
    (datetime, lambda v: v.isoformat()),
    (date, lambda v: v.isoformat()),
]


def _properties(value: Any) -> list[str]:
    return [name for name, attr in inspect.getmembers(type(value)) if isinstance(attr, property)]


def plain(value: Any) -> Any:
    """Dataclasses (fields AND properties, so computed totals survive), enums, dates and containers → JSON-ready."""
    result: Any = value
    if isinstance(value, Provider):  # a dataclass, but serialised as its id like the enum it replaced
        result = value.value
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        names = [f.name for f in dataclasses.fields(value) if not f.metadata.get("internal")] + _properties(
            value
        )
        result = {name: plain(getattr(value, name)) for name in names}
    elif isinstance(value, dict):
        result = {str(k.value if isinstance(k, (Enum, Provider)) else k): plain(v) for k, v in value.items()}
    elif isinstance(value, set):
        result = [plain(v) for v in sorted(value, key=str)]  # a set has no order: sorted, so two runs match
    elif isinstance(value, (list, tuple)):
        result = [plain(v) for v in value]
    else:
        for kind, convert in _SCALAR_CONVERTERS:
            if isinstance(value, kind):
                result = convert(value)
                break
    return result


def render_json(report: Report, detail: bool) -> str:
    """The machine report; ``detail`` adds every usage row."""
    data = plain(report)
    if not detail:
        data.pop("rows", None)
    for row in data.get("rows", ()):
        if not row["labels"]:
            del row["labels"]  # a row without an app's labels reads as it always did
    if data.get("estimates") is None:
        data.pop("estimates", None)  # a report without an estimate reads as it always did
    if not data.get("where"):
        data.pop("where", None)  # nor does one without a label filter
    return json.dumps(data, indent=2)


def line_summary(line: Line) -> str:
    """One-line form used by ``monitor``."""
    return f"{line.provider.value}/{line.label}: {_fmt_usd(line.usd)}"
