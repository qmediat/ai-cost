"""The three answers: real (what was paid), api (as if pay-per-use only), vendor (an outside quote). Pure functions."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import TYPE_CHECKING, Callable

from .config import Config, PriceBook, Staffing, Subscription, VendorProfile
from .errors import ConfigError, PricingError
from .models import (
    STATED_PLACES,
    Billing,
    BillSummary,
    Money,
    Provider,
    ProviderSummary,
    RowKind,
    Size,
    Skipped,
    Tokens,
    UsageRow,
    Window,
    WorkItem,
)
from .pricing import UNTRACKED_NOTE, price
from .timeutil import midnight

if TYPE_CHECKING:  # annotations only: the core's leaf modules import no report logic
    from .estimates import Estimates
    from .identity import SessionSelection
    from .permodel import ModelLine, Payment

HOURS_PER_MONTH = 730.0
ONE_DAY = timedelta(days=1)


@dataclass
class Line:
    """One aggregated line of a group table."""

    provider: Provider
    label: str
    calls: int = 0
    usd: float = 0.0
    tokens: Tokens = field(default_factory=Tokens)
    notes: set[str] = field(default_factory=set)

    def add(self, row: UsageRow, money: Money) -> None:
        """Fold one priced row in; a usage-report line and a provider day's difference are amounts, not runs."""
        self.calls += {RowKind.COPILOT: row.tokens.reviews, RowKind.INVOICE: 0, RowKind.UNTRACKED: 0}.get(
            row.kind, 1
        )
        self.usd += money.usd
        self.tokens = self.tokens.add(row.tokens)
        if money.note:
            self.notes.add(money.note)

    @property
    def model_calls(self) -> int:
        """API requests the sources reported (``Tokens.requests``); 0 where no source knows them."""
        return self.tokens.requests


@dataclass(frozen=True)
class SubscriptionShare:
    """A plan's cost attributed to the window."""

    plan: str
    provider: str
    seats: int
    monthly_usd: float
    attribution: str
    usd: float
    note: str = ""


@dataclass(frozen=True)
class RealGroup:
    """What was paid: prorated subscriptions + API keys at list price."""

    subscriptions: Sequence[SubscriptionShare]
    usage: Sequence[Line]
    unknown_billing: int = (
        0  # rows nobody could attribute to a plan or a key (the API group prices the ones with tokens)
    )
    unknown_by_provider: Mapping[str, int] = field(
        default_factory=dict
    )  # the rows a billing rule could place, per provider id
    unfigured_ledger: int = (
        0  # ledger rows without a figure; ``unknown_billing`` = these + the per-provider rows
    )

    @property
    def cash_usd(self) -> float:
        """Money that left the account through API keys."""
        return sum(line.usd for line in self.usage)

    @property
    def subscription_usd(self) -> float:
        """The window's share of the subscriptions."""
        return sum(share.usd for share in self.subscriptions)

    @property
    def total_usd(self) -> float:
        """Cash plus subscription share."""
        return self.cash_usd + self.subscription_usd


@dataclass(frozen=True)
class ApiGroup:
    """Every token at pay-per-use list price."""

    lines: Sequence[Line]

    @property
    def total_usd(self) -> float:
        """Sum of all lines."""
        return sum(line.usd for line in self.lines)


@dataclass(frozen=True)
class VendorOption:
    """One staffing option of a vendor quote, as a range."""

    staffing: str
    rate: float
    time_factor: float
    senior_review_pct: float
    blended_rate: float
    hours: tuple[float, float]
    days: tuple[float, float]
    cost: tuple[float, float]


@dataclass(frozen=True)
class VendorGroup:
    """What an outside firm would quote for the items."""

    profile: str
    currency: str
    description: str
    items: Sequence[WorkItem]
    band_counts: Mapping[Size, int]
    base_hours: tuple[float, float]
    integration_pct: float
    package_min_hours: float
    package_round_hours: float
    options: Sequence[VendorOption]


@dataclass(frozen=True)
class AttributionModel:
    """One model inside a label: its API-group line (list price) beside the cash the real group counted for it."""

    provider: Provider
    model: str
    calls: int
    model_calls: int  # API requests the sources reported; 0 where no source knows them
    tokens: Tokens
    api_usd: float
    cash_usd: float  # what the real group counts on this model's rows (a ledger's settlement included); 0 under a plan
    notes: tuple[str, ...]
    payments: tuple[Payment, ...] = ()  # how that cash was paid and on what evidence (permodel.payments_of)


@dataclass(frozen=True)
class AttributionLine:
    """One label's share of the window; ``keys`` are the branches / workspaces / PRs it absorbed."""

    label: str
    calls: int
    api_usd: float
    usd_context: float  # cache reads: the context the session carried into the turns, not their own work
    cash_usd: float
    subscription_usd: float
    keys: tuple[str, ...]
    models: tuple[
        AttributionModel, ...
    ] = ()  # every model the label's rows name ("untracked": a provider report)

    @property
    def usd_work(self) -> float:
        """API-equivalent cost minus the context tax."""
        return self.api_usd - self.usd_context

    @property
    def real_usd(self) -> float:
        """Cash plus the label's subscription share."""
        return self.cash_usd + self.subscription_usd


@dataclass(frozen=True)
class AttributionGroup:
    """Per-label lines (the rules' labels, then ``mixed``, then ``unattributed``); they sum to the window totals."""

    policy: str
    lines: Sequence[AttributionLine]
    heading: str = (
        "by branch / workspace / PR, then by the paths a turn touched"  # what the lines are split by
    )

    @property
    def total_api_usd(self) -> float:
        """Sum of every line's API-equivalent cost."""
        return sum(line.api_usd for line in self.lines)

    @property
    def total_real_usd(self) -> float:
        """Sum of every line's real cost."""
        return sum(line.real_usd for line in self.lines)


@dataclass(frozen=True)
class Report:
    """Everything a run produced; rendered by ``render.py``."""

    version: str
    generated_at: str
    window: Window
    window_iso: tuple[str, str]
    sources: Sequence[str]
    warnings: Sequence[str]
    skipped: Sequence[Skipped]
    prices_checked_at: str
    rows: Sequence[UsageRow]
    real: RealGroup | None
    api: ApiGroup | None
    vendor: VendorGroup | None
    attribution: AttributionGroup | None = None
    github_bill: BillSummary | None = None  # what the GitHub amounts rest on, exact (ADR-0007)
    provider_reports: Sequence[ProviderSummary] = ()  # the provider day reports compared, exact (ADR-0008)
    models: Sequence[
        ModelLine
    ] = ()  # one row per model: tokens, how it was paid and on what evidence, list price
    selection: SessionSelection | None = None  # a session report: what it kept and what it left out
    estimates: Estimates | None = None  # amounts that are no cost, apart from every group (ADR-0010)
    where: Mapping[str, str] = field(
        default_factory=dict
    )  # a label filter: its rows, their cash, no plan share

    @property
    def window_hours(self) -> float:
        """Length of the window in hours (also in JSON)."""
        return self.window.hours()

    @property
    def row_count(self) -> int:
        """Number of usage rows in the window, priced or not (in JSON even when ``rows`` is left out)."""
        return len(self.rows)


# ---- api --------------------------------------------------------------------------------------------------------


def api_group(rows: Sequence[UsageRow], book: PriceBook, config: Config) -> ApiGroup:
    """Aggregate by (provider, model); every LEDGER row is skipped, a plugin's too.

    A ledger row is cash only — its tokens sit on the session rows it settles — so pricing it at list would count the
    same calls twice.
    """
    lines: dict[tuple[Provider, str], Line] = {}
    for row in rows:
        if row.kind is RowKind.LEDGER or is_seat(row):  # a seat is a subscription: no pay-per-use equivalent
            continue
        line = lines.setdefault((row.provider, row.model), Line(row.provider, row.model))
        line.add(row, price(row, book, config))
    return ApiGroup(sorted(lines.values(), key=lambda line: -line.usd))


# ---- real -------------------------------------------------------------------------------------------------------

RealRule = Callable[[UsageRow, PriceBook, Config], tuple[str, Money]]


def _rule_anthropic(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money]:
    """The row's own billing decides (the configured rule on a transcript, a log line's key): plan rows cost nothing."""
    if row.billing is Billing.SUBSCRIPTION:
        return "plan", Money(0.0, "Claude plan")
    return "api", _reported_or_list(row, book, config)


def _rule_openai(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money]:
    if (
        row.billing is Billing.API
    ):  # each row of a session carries its part of the reported cost, else the list price
        if row.cost_reported is not None:
            return "api-key (rollout)", Money(float(row.cost_reported), "pay-per-token, source-reported")
        return "api-key (rollout)", price(row, book, config)
    return "plan", Money(0.0, "ChatGPT plan")


def _rule_github(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money]:
    """A usage-report line is what it bills (net); with the report set, anything else is a count (ADR-0007).

    Without ``providers.github.bill``: a figure is cash; ``--github`` Actions minutes of a plan are within the
    allowance until the config says it is exhausted; a Copilot review is a count either way.
    """
    return row.model, _github_money(row, book, config)


def _github_money(row: UsageRow, book: PriceBook, config: Config) -> Money:
    if row.invoice is not None:
        return Money(row.invoice.net, "usage report, net")
    if row.cost_reported is not None:
        return Money(float(row.cost_reported), "source-reported")
    within = row.kind is RowKind.ACTIONS and not config.github.actions_plan_exhausted
    return (
        Money(0.0, "within plan allowance")
        if within and row.billing is not Billing.API
        else price(row, book, config)
    )


def _rule_xai(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money]:
    """A plan row is the plan's; a reported cost is what was paid — a CLI's own estimate only when the config trusts it.

    A ``REVIEW`` or ``SESSION`` row's figure is what the Grok CLI computed (``costUsdTicks``, a review wrapper's
    ``cost_usd``), never an invoice: ``xai.trust_cli_cost`` decides; a log line's figure is a charge the program saw.
    """
    if row.billing is Billing.SUBSCRIPTION:
        return "plan", Money(0.0, "xai plan")
    estimate = row.kind in (
        RowKind.REVIEW,
        RowKind.SESSION,
    )  # the CLI's own figure: xai.trust_cli_cost decides
    if row.cost_reported is not None and (config.xai_trust_cli_cost or not estimate):
        return row.model, Money(float(row.cost_reported), "CLI-reported" if estimate else "source-reported")
    return row.model, price(row, book, config)


def _rule_api(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money]:
    """Pay-per-token at list — the rule of every provider without one of its own (a plugin's included).

    A row a plan paid for (``Billing.SUBSCRIPTION``, from the provider's configured rule or the source's evidence)
    is the plan's: no cash.
    """
    if row.billing is Billing.SUBSCRIPTION:
        return "plan", Money(0.0, f"{row.provider.value} plan")
    return row.model, _reported_or_list(row, book, config)


def _reported_or_list(row: UsageRow, book: PriceBook, config: Config) -> Money:
    """What the source says the request was charged, else the list price (the api group prices at list regardless)."""
    if row.cost_reported is not None:
        return Money(float(row.cost_reported), "source-reported")
    return price(row, book, config)


def real_rule(provider: Provider) -> RealRule:
    """The real-billing rule of a provider; one without a rule of its own (a plugin's) is pay-per-token at list."""
    return REAL_RULES.get(provider, _rule_api)


REAL_RULES: Mapping[Provider, RealRule] = {
    Provider.ANTHROPIC: _rule_anthropic,
    Provider.OPENAI: _rule_openai,
    Provider.GITHUB: _rule_github,
    Provider.XAI: _rule_xai,
    Provider.GOOGLE: _rule_api,
    Provider.DEEPSEEK: _rule_api,
}


UNTRACKED_LABEL = "untracked (provider report)"


def row_cash(row: UsageRow, book: PriceBook, config: Config) -> tuple[str, Money] | None:
    """The real group's line label and cash for one row; ``None`` when the row is no cash of its own.

    Not cash: unknown billing (a figure without a rule is an estimate — a plan session's "what it would have cost"; a
    source that knows what the key was charged says API), cash settled on another row (a ledger line, a sibling row,
    the usage report), a seat (a subscription share), a charge record without a figure (unknown, never booked as 0).
    A ledger row is cash by its own figure whoever the provider is; a provider day's difference by its real amount.
    """
    if row.billing in (Billing.UNKNOWN, Billing.API_SETTLED) or is_seat(row):
        return None
    if row.kind is RowKind.LEDGER:
        return _ledger_cash(row)
    if row.untracked is not None:
        return UNTRACKED_LABEL, Money(row.untracked.real, UNTRACKED_NOTE)
    return real_rule(row.provider)(row, book, config)


def _ledger_cash(row: UsageRow) -> tuple[str, Money] | None:
    """A ledger row is cash by its own figure; one without a figure is unknown, never booked as 0."""
    if row.cost_reported is None:
        return None
    return "api-key (ledger)", Money(float(row.cost_reported), "pay-per-token, ledgered")


def _unfigured_ledger(row: UsageRow) -> int:
    """1 for a charge record without a figure (counted, never booked as 0), else 0."""
    settled = row.billing is Billing.API_SETTLED or is_seat(row)
    return int(row.kind is RowKind.LEDGER and row.cost_reported is None and not settled)


def is_seat(row: UsageRow) -> bool:
    """A usage-report seat line: a subscription share, never usage."""
    return row.invoice is not None and row.invoice.is_seat


INVOICE_ATTRIBUTION = "invoice"  # a share the usage report states, not one prorated from a configured plan
REPLACED_BY_THE_BILL = "replaced by the seats of the GitHub usage report"


def billed_plans(rows: Sequence[UsageRow], sub: Subscription) -> set[str]:
    """The plan names the usage report bills seats of on the plan's own days: its SKU in the price list's spelling.

    Copilot Business → copilot-business. Only such a plan gives way to the report; any other GitHub plan (a personal
    one the organization's report does not bill) stays as configured.
    """
    return {
        row.model.lower().replace(" ", "-")
        for row in rows
        if row.invoice is not None and row.invoice.is_seat and sub.holds(row.invoice.day)
    }


def invoice_shares(rows: Sequence[UsageRow]) -> list[SubscriptionShare]:
    """The seat lines of a usage report, one share per SKU: the net they bill, the user-months in the note.

    The report states amounts to nine decimals, so a sum rounded to nine is the report's own figure, not an estimate.
    """
    by_sku: dict[tuple[str, str], list[UsageRow]] = {}
    for row in rows:
        if is_seat(row):
            by_sku.setdefault((row.provider.value, row.model), []).append(row)
    shares = []
    for (provider, sku), seats in sorted(by_sku.items()):
        amounts = [row.invoice for row in seats if row.invoice is not None]
        months = round(sum(line.quantity for line in amounts), STATED_PLACES)
        net = round(sum(line.net for line in amounts), STATED_PLACES)
        prices = sorted(
            {line.unit_price for line in amounts}
        )  # a price change inside the window: every price said
        monthly = prices[0] if len(prices) == 1 else 0.0
        note = f"{months} user-months at {' / '.join(str(p) for p in prices)} USD, from the usage report"
        shares.append(SubscriptionShare(sku, provider, 0, monthly, INVOICE_ATTRIBUTION, net, note))
    return shares


def plan_window(sub: Subscription, window: Window) -> Window | None:
    """The part of the window inside the plan's days; None when they do not meet. An undated plan has it whole."""
    if sub.start is None and sub.until is None:
        return window
    start, end = window.start, window.end
    if sub.start is not None:
        start = max(start, midnight(sub.start))
    if sub.until is not None and sub.until < date.max:
        end = min(end, midnight(sub.until + ONE_DAY))
    return Window(start, end) if start < end else None


def plans_in(config: Config, window: Window) -> Config:
    """The config with only the plans whose days meet the window: what a check of "a plan pays for it" reads."""
    held = tuple(sub for sub in config.subscriptions if plan_window(sub, window) is not None)
    return replace(config, subscriptions=held)


def subscription_shares(
    config: Config, book: PriceBook, window: Window, rows: Sequence[UsageRow] = ()
) -> list[SubscriptionShare]:
    """Each plan's fee for the part of the window inside its days; a plan whose days miss the window is not listed.

    A plan whose seats the usage report bills in ``rows`` stays listed at 0: the report states them (ADR-0007).
    """
    parts = ((sub, plan_window(sub, window)) for sub in config.subscriptions)
    return [_plan_share(sub, part, book, billed_plans(rows, sub)) for sub, part in parts if part is not None]


def _plan_share(sub: Subscription, part: Window, book: PriceBook, billed: Set[str]) -> SubscriptionShare:
    """Attribution ``time``: the part's hours / 730; ``full``: the whole month; ``none``: nothing."""
    plan = book.plans.get(sub.plan)
    if plan is None:
        unknown = "unknown plan — add it to prices.json plans"
        return SubscriptionShare(sub.plan, "?", sub.seats, 0.0, sub.attribution, 0.0, unknown)
    monthly = plan.monthly_usd * (sub.seats if plan.per_seat else 1)
    if sub.plan in billed:
        return SubscriptionShare(
            sub.plan, plan.provider, sub.seats, monthly, sub.attribution, 0.0, REPLACED_BY_THE_BILL
        )
    usd = {"full": monthly, "none": 0.0}.get(sub.attribution, monthly * part.hours() / HOURS_PER_MONTH)
    return SubscriptionShare(sub.plan, plan.provider, sub.seats, monthly, sub.attribution, usd)


def needs_list_price(row: UsageRow, book: PriceBook, config: Config) -> bool:
    """Whether the real group would price this row at list — the rules themselves decide, nothing is duplicated."""
    if row.billing in (Billing.UNKNOWN, Billing.API_SETTLED) or row.kind is RowKind.LEDGER:
        return False  # left out, skipped, or cash by its own figure
    try:
        real_rule(row.provider)(row, book, config)
    except PricingError:
        return True
    return False


def real_group(rows: Sequence[UsageRow], book: PriceBook, config: Config, window: Window) -> RealGroup:
    """Subscriptions prorated + the rules table per provider.

    A Codex API call is cash once: by its ledger row when a plugin supplied one, else by the session cost the
    source reported — split across the session's rows by their share of its usage, so the parts sum to that cost
    across rows and windows — else at list price; rows whose cash sits on a ledger row are ``API_SETTLED`` and
    skipped here.
    """
    lines: dict[tuple[Provider, str], Line] = {}
    unknown: Counter[str] = Counter()
    unfigured = 0
    for row in rows:
        if row.billing is Billing.UNKNOWN:
            unknown[row.provider.value] += 1
            continue
        cash = row_cash(row, book, config)
        if cash is None:
            unfigured += _unfigured_ledger(row)
            continue
        label, money = cash
        lines.setdefault((row.provider, label), Line(row.provider, label)).add(row, money)
    usage = sorted(lines.values(), key=lambda line: -line.usd)
    shares = subscription_shares(config, book, window, rows) + invoice_shares(rows)
    return RealGroup(shares, usage, sum(unknown.values()) + unfigured, dict(unknown), unfigured)


# ---- vendor -----------------------------------------------------------------------------------------------------


def _package(hours: float, profile: VendorProfile) -> float:
    hours = max(hours, profile.package_min_hours)
    step = profile.package_round_hours
    return math.ceil(hours / step) * step if step else hours


def _option(
    name: str, staffing: Staffing, base: tuple[float, float], profile: VendorProfile, hours_per_day: float
) -> VendorOption:
    senior_rate = profile.staffing["senior"].rate if "senior" in profile.staffing else staffing.rate
    hours: list[float] = []
    cost: list[float] = []
    blended = staffing.rate
    for base_hours in base:
        staffed = base_hours * staffing.time_factor
        review = staffed * staffing.senior_review_pct / 100.0
        blended = (
            ((staffed * staffing.rate + review * senior_rate) / (staffed + review))
            if staffed + review
            else staffing.rate
        )
        packaged = _package((staffed + review) * (1 + profile.integration_pct / 100.0), profile)
        hours.append(round(packaged, 1))
        cost.append(round(packaged * blended))
    return VendorOption(
        staffing=name,
        rate=staffing.rate,
        time_factor=staffing.time_factor,
        senior_review_pct=staffing.senior_review_pct,
        blended_rate=round(blended, 1),
        hours=(hours[0], hours[1]),
        days=(round(hours[0] / hours_per_day, 1), round(hours[1] / hours_per_day, 1)),
        cost=(cost[0], cost[1]),
    )


def vendor_group(items: Sequence[WorkItem], config: Config, profile_name: str | None = None) -> VendorGroup:
    """Band hours × staffing options, packaged the way agencies sell (references/vendor-pricing.md)."""
    name = profile_name or config.vendor_default_profile
    profile = config.vendor_profiles.get(name)
    if profile is None:
        raise ConfigError(
            f"unknown vendor profile {name!r}; known: {', '.join(sorted(config.vendor_profiles))}"
        )
    counts: dict[Size, int] = {}
    for item in items:
        counts[item.size] = counts.get(item.size, 0) + 1
    base = (
        sum(profile.bands_hours[item.size][0] for item in items),
        sum(profile.bands_hours[item.size][1] for item in items),
    )
    options = [
        _option(label, staffing, base, profile, config.hours_per_day)
        for label, staffing in profile.staffing.items()
    ]
    return VendorGroup(
        profile=name,
        currency=profile.currency,
        description=profile.description,
        items=list(items),
        band_counts=counts,
        base_hours=base,
        integration_pct=profile.integration_pct,
        package_min_hours=profile.package_min_hours,
        package_round_hours=profile.package_round_hours,
        options=options,
    )
