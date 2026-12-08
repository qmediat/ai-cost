"""The live provider day readers (ADR-0008, decision 11): xAI's Management API and Google's billing export."""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from importlib import resources
from pathlib import Path

from ..daily import Output
from ..models import Provider, ProviderDays, Window
from ..providers import google_billing, xai_usage
from ..providers.google_billing import GoogleRequest
from ..providers.xai_usage import XaiRequest

READ_AT = datetime(2026, 9, 26, 12, tzinfo=timezone.utc)
TABLE = "billing-project-1.billing_export.gcp_billing_export_v1_000000_000000_000000"


def _data(name: str) -> str:
    return resources.files(__package__).joinpath(f"data/{name}").read_text(encoding="utf-8")


def _xai(window: Window, answer: str = "", key: str = "k", offline: bool = False) -> ProviderDays:
    sent: list[bytes] = []

    def send(url: str, token: str, body: bytes) -> str:
        sent.append(body)
        return answer or _data("xai-usage-days.json")

    request = XaiRequest("team-1", key, window, READ_AT, offline)
    days = xai_usage.read_days(request, send)
    assert len(sent) <= 1
    return days


def test_xai_days_are_utc_days_with_every_line_of_the_team_exact() -> None:
    window = Window(datetime(2026, 9, 20, tzinfo=timezone.utc), datetime(2026, 9, 23, tzinfo=timezone.utc))
    report = _xai(window)
    assert [(d.start.isoformat(), d.gross, d.closed) for d in report.days] == [
        ("2026-09-20T00:00:00+00:00", Decimal("46.28813632"), True),
        ("2026-09-21T00:00:00+00:00", Decimal("117.50240232"), True),
        ("2026-09-22T00:00:00+00:00", Decimal("26.02198632"), True),
    ], "the answer's own decimal text, summed exactly; File Storage is usage too"
    labels = [line.label for line in report.days[1].lines]
    assert labels == ["API grok-4.6", "API grok-4.7", "File Storage"]
    assert all(line.gross == line.net for day in report.days for line in day.lines)


def test_an_xai_answer_cut_at_its_limit_or_of_another_shape_is_never_used() -> None:
    window = Window(datetime(2026, 9, 20, tzinfo=timezone.utc), datetime(2026, 9, 21, tzinfo=timezone.utc))
    cut = json.loads(_data("xai-usage-days.json")) | {"limitReached": True}
    for answer in (
        json.dumps(cut),
        '{"series": []}',
        '{"timeSeries": [{"groupLabels": ["x"], "dataPoints": [{"timestamp": "2026-09-20T00:00:00Z", "values": ["n/a"]}]}]}',
    ):
        report = _xai(window, answer=answer)
        assert report.days == () and "not the documented shape" in report.unreadable[0].why


def _google(window: Window, answer: str | None = None, table: str = TABLE) -> ProviderDays:
    commands: list[Sequence[str]] = []

    def run(command: Sequence[str]) -> str:
        commands.append(command)
        return _data("google-billing-days.json") if answer is None else answer

    request = GoogleRequest(table, google_billing.DEFAULT_SERVICES, window, READ_AT)
    days = google_billing.read_days(request, run)
    assert all(c[0] == "bq" and f"`{table}`" in c[-1] for c in commands)
    return days


def test_google_days_convert_by_each_lines_own_rate_and_count_only_the_services_named() -> None:
    window = Window(datetime(2026, 7, 31, tzinfo=timezone.utc), datetime(2026, 8, 3, tzinfo=timezone.utc))
    report = _google(window)
    first = report.days[0]
    usage = [line for line in first.lines if not line.excluded]
    storage = [line for line in first.lines if line.excluded]
    assert {line.label.split(" / ")[0] for line in usage} == {"Gemini API"}
    assert {line.label.split(" / ")[0] for line in storage} == {
        "Cloud Storage"
    }, "another service is listed, excluded"
    assert sorted(line.gross for line in usage) == [
        Decimal(x) for x in ("0.003260652", "0.006527965", "0.607090587", "0.729952449", "0.907763230")
    ], "each line: PLN ÷ its rate, to nine decimals (2.740132 ÷ 3.75385 = 0.729952449…)"
    assert first.gross == Decimal("2.254594883")
    rates = {line.rate_note for line in report.days[1].lines if not line.excluded}
    assert rates == {"PLN ÷ 3.80055"}, "August's rate for August's lines, never another"
    assert report.days[2].gross == 0 and len(report.days) == 3


def test_alibaba_bills_are_read_page_by_page_per_beijing_day() -> None:
    from ..providers import alibaba_bills

    pages = {
        "": {
            "Items": [
                {
                    "ProductCode": "sfm",
                    "Item": "PayAsYouGoBill",
                    "Currency": "USD",
                    "PretaxGrossAmount": Decimal("1.25"),
                    "PretaxAmount": Decimal("1.00"),
                }
            ],
            "NextToken": "p2",
        },
        "p2": {
            "Items": [
                {
                    "ProductCode": "sfm",
                    "Item": "PayAsYouGoBill",
                    "Currency": "USD",
                    "PretaxGrossAmount": 2,
                    "PretaxAmount": Decimal("2.00"),
                }
            ]
        },
    }
    asked: list[str] = []

    def send(url: str, headers: Mapping[str, str]) -> str:
        token = url.split("NextToken=")[1].split("&")[0] if "NextToken=" in url else ""
        asked.append(url)
        assert headers["Authorization"].startswith("ACS3-HMAC-SHA256 Credential=id,")
        return json.dumps({"Success": True, "Code": "Success", "Data": pages[token]}, default=str)

    window = Window(
        datetime(2026, 9, 20, 16, tzinfo=timezone.utc), datetime(2026, 9, 21, 16, tzinfo=timezone.utc)
    )
    request = alibaba_bills.AlibabaRequest("id", "secret", window, READ_AT)
    (day,) = alibaba_bills.read_days(request, send).days
    assert (day.start.isoformat(), day.gross, day.net, day.closed) == (
        "2026-09-21T00:00:00+08:00",
        Decimal("3.25"),
        Decimal("3.00"),
        False,
    )
    assert len(asked) == 2 and all("BillingDate=2026-09-21" in url for url in asked)


def test_only_pay_as_you_go_items_of_the_named_products_are_usage() -> None:
    from ..providers import alibaba_bills

    items = [
        {
            "ProductCode": "sfm",
            "Item": "PayAsYouGoBill",
            "Currency": "USD",
            "PretaxGrossAmount": 2,
            "PretaxAmount": 2,
        },
        {
            "ProductCode": "sfm",
            "Item": "SubscriptionOrder",
            "Currency": "USD",
            "PretaxGrossAmount": 50,
            "PretaxAmount": 50,
        },
        {
            "ProductCode": "oss",
            "Item": "PayAsYouGoBill",
            "Currency": "USD",
            "PretaxGrossAmount": 1,
            "PretaxAmount": 1,
        },
    ]
    beijing = Window(
        datetime(2026, 9, 20, 16, tzinfo=timezone.utc), datetime(2026, 9, 21, 16, tzinfo=timezone.utc)
    )
    request = alibaba_bills.AlibabaRequest("i", "s", beijing, READ_AT, products=("sfm",))
    day = alibaba_bills.provider_day(date(2026, 9, 21), items, request)
    assert (day.gross, day.net) == (Decimal(2), Decimal(2))
    assert sorted((line.label, line.excluded) for line in day.lines) == [
        ("oss (PayAsYouGoBill)", True),
        ("sfm (PayAsYouGoBill)", False),
        ("sfm (SubscriptionOrder)", True),
    ]


def test_the_day_currency_is_its_usage_lines_currency() -> None:
    from ..providers import alibaba_bills

    pay = {
        "ProductCode": "sfm",
        "Item": "PayAsYouGoBill",
        "Currency": "USD",
        "PretaxGrossAmount": 2,
        "PretaxAmount": 2,
    }
    storage = {
        "ProductCode": "oss",
        "Item": "PayAsYouGoBill",
        "Currency": "CNY",
        "PretaxGrossAmount": 1,
        "PretaxAmount": 1,
    }
    beijing = Window(
        datetime(2026, 9, 20, 16, tzinfo=timezone.utc), datetime(2026, 9, 21, 16, tzinfo=timezone.utc)
    )
    request = alibaba_bills.AlibabaRequest("i", "s", beijing, READ_AT, products=("sfm",))
    other = alibaba_bills.provider_day(date(2026, 9, 21), [pay, storage], request)
    assert other.currency == "USD", "an excluded line in another currency does not stop the day's comparison"
    assert [line.label for line in other.lines] == ["oss (PayAsYouGoBill, CNY)", "sfm (PayAsYouGoBill)"]
    mixed = [pay, {**pay, "Currency": "CNY"}]
    try:
        alibaba_bills.provider_day(date(2026, 9, 21), mixed, request)
    except alibaba_bills.MixedCurrencyError as exc:
        assert str(exc) == "usage items in CNY, USD: a day in several currencies is not summed"
    else:
        raise AssertionError("usage in two currencies must not be summed")
    answer = json.dumps({"Success": True, "Data": {"Items": mixed}})
    report = alibaba_bills.read_days(request, lambda url, headers: answer)
    assert report.days == () and report.unreadable[0].why.startswith("usage items in CNY, USD")


def test_a_day_still_open_is_read_again_and_written_once_closed(tmp_path: Path) -> None:
    from dataclasses import replace
    from unittest import mock

    from .. import providers
    from ..daily import Output, daily_reports, read_index
    from ..models import ProviderDay, ProviderLine
    from ..providers import ReadContext, ReportSource
    from .fixtures import defaults, paths_in

    paths = paths_in(tmp_path)
    config, book = defaults(paths)
    config = replace(config, provider_reports={"xai": ReportSource("xai", "management-api", {"team": "t"})})
    day = date(2026, 9, 20)
    closed = {"now": False}

    def reader(source: ReportSource, ctx: ReadContext) -> ProviderDays:
        start = datetime(2026, 9, 20, tzinfo=timezone.utc)
        line = ProviderLine("API grok-4.6", Decimal("1.5"), Decimal("1.5"))
        found = ProviderDay(
            Provider.XAI, start, start + timedelta(days=1), (line,), closed["now"], READ_AT, "t"
        )
        return ProviderDays(Provider.XAI, "management-api", (found,), captured=READ_AT, utc_days=True)

    lines: list[str] = []
    with mock.patch.dict(providers.READERS, {("xai", "management-api"): reader}):
        daily_reports(paths, config, book, day, paths.reports_dir, Output(lines.append, lines.append))
        assert read_index(paths.reports_dir / day.isoformat() / "index.json").providers_pending == ("xai",)
        closed["now"] = True
        daily_reports(
            paths,
            config,
            book,
            day + timedelta(days=2),
            paths.reports_dir,
            Output(lines.append, lines.append),
        )
    assert f"daily {day}: the xai provider report was not final when written — reading it again" in lines
    assert read_index(paths.reports_dir / day.isoformat() / "index.json").providers_pending == ()


def test_the_guard_masks_every_key_an_exception_quotes(tmp_path: Path) -> None:
    from unittest import mock

    from .. import providers
    from ..providers import ReadContext, ReportSource, read_reports

    window = Window(datetime(2026, 9, 20, tzinfo=timezone.utc), datetime(2026, 9, 21, tzinfo=timezone.utc))
    ctx = ReadContext(tmp_path, window, READ_AT, False, {"XAI_MANAGEMENT_KEY": "xai-live-key"})

    def quoting(source: ReportSource, context: ReadContext) -> ProviderDays:
        raise ValueError("Invalid header value b'Bearer xai-live-key\\n'")

    with mock.patch.dict(providers.READERS, {("xai", "management-api"): quoting}):
        (report,) = read_reports({"xai": ReportSource("xai", "management-api", {"team": "t"})}, ctx)
    assert "xai-live-key" not in report.unreadable[0].why and "***" in report.unreadable[0].why


def test_google_days_after_the_exports_newest_line_are_missing_not_zero() -> None:
    window = Window(datetime(2026, 7, 31, tzinfo=timezone.utc), datetime(2026, 8, 6, tzinfo=timezone.utc))
    report = _google(window)
    assert report.days[-1].start.date() == date(2026, 8, 3)
    assert [(s.start.date(), s.why) for s in report.missing] == [
        (date(2026, 8, 4), "after the billing export's newest line")
    ]


def test_one_alibaba_day_that_fails_costs_that_day_only() -> None:

    from ..providers import alibaba_bills

    good = '{"Success": true, "Data": {"Items": [{"ProductCode": "sfm", "Item": "PayAsYouGoBill", "Currency": "USD", "PretaxGrossAmount": 1, "PretaxAmount": 1}]}}'

    def send(url: str, headers: Mapping[str, str]) -> str:
        if "BillingDate=2026-09-22" in url:
            raise urllib.error.URLError("timed out")
        return good

    window = Window(
        datetime(2026, 9, 20, 16, tzinfo=timezone.utc), datetime(2026, 9, 22, 16, tzinfo=timezone.utc)
    )
    report = alibaba_bills.read_days(alibaba_bills.AlibabaRequest("id", "s", window, READ_AT), send)
    assert [d.start.date() for d in report.days] == [date(2026, 9, 21)]
    assert [(s.start.isoformat(), "timed out" in s.why) for s in report.unreadable] == [
        ("2026-09-22T00:00:00+08:00", True)
    ]


def test_an_answer_at_bqs_row_cap_is_refused() -> None:
    from unittest import mock

    window = Window(datetime(2026, 7, 31, tzinfo=timezone.utc), datetime(2026, 8, 1, tzinfo=timezone.utc))
    with mock.patch.object(google_billing, "MAX_ROWS", 3):
        report = _google(window)
    assert "row cap" in report.unreadable[0].why


def _quiet() -> Output:
    """An output that drops every line, for a test that checks none."""
    return Output(lambda line: None, lambda line: None)


def test_a_written_day_is_kept_only_for_what_the_new_report_would_lose(tmp_path: Path) -> None:
    import json as json_module

    from ..daily import _why_keep
    from ..models import ProviderSummary, Span

    start = datetime(2026, 9, 20, tzinfo=timezone.utc)
    hole = (Span(start, start + timedelta(days=1), "after the billing export's newest line"),)
    written = tmp_path / "global.json"

    class Seen:
        provider_reports = (ProviderSummary(Provider.GOOGLE, "bigquery-export", (), hole, utc_days=True),)
        github_bill = None

    written.write_text(
        json_module.dumps({"provider_reports": [{"provider": "google", "days": [{"why_not": ""}]}]})
    )
    assert _why_keep(Seen(), written, _quiet()) == "the provider report of google compared this day before and cannot now"  # type: ignore[arg-type]
    written.write_text(json_module.dumps({"provider_reports": [{"provider": "google", "days": []}]}))
    assert _why_keep(Seen(), written, _quiet()) == "", "nothing compared before: nothing to lose"  # type: ignore[arg-type]
    written.write_text('{"provider_reports": [{"provider": "goo')
    said: list[str] = []
    assert _why_keep(Seen(), written, Output(said.append, said.append)) == ""  # type: ignore[arg-type]
    assert said == [f"daily: {written} cannot be read — the new report replaces it"]


def test_a_day_read_but_not_compared_for_a_local_reason_replaces_the_written_one(tmp_path: Path) -> None:
    import json as json_module

    from ..daily import _why_keep
    from ..models import DayComparison, ProviderDay, ProviderSummary

    start = datetime(2026, 9, 20, tzinfo=timezone.utc)
    day = ProviderDay(Provider.XAI, start, start + timedelta(days=1), (), True, READ_AT, "management-api")
    local = DayComparison(day, "its local cash sits on other rows (a ledger or a settled row)")
    written = tmp_path / "global.json"
    written.write_text(
        json_module.dumps({"provider_reports": [{"provider": "xai", "days": [{"why_not": ""}]}]})
    )

    class Now:
        provider_reports = (ProviderSummary(Provider.XAI, "management-api", (local,), utc_days=True),)
        github_bill = None

    assert _why_keep(Now(), written, _quiet()) == "", "the local records changed: the new report is what they say now"  # type: ignore[arg-type]


def test_a_provider_that_states_no_count_is_never_said_to_have_counted_zero() -> None:
    from ..models import DayComparison, ProviderDay, ProviderSummary
    from ..render import _provider_section

    start = datetime(2026, 8, 2, tzinfo=timezone.utc)
    empty = ProviderDay(
        Provider.GOOGLE, start, start + timedelta(days=1), (), True, READ_AT, "bigquery-export"
    )
    compared = DayComparison(
        empty,
        local_api=Decimal(0),
        local_real=Decimal(0),
        api_diff=Decimal(0),
        real_diff=Decimal(0),
        local_requests=5,
    )
    assert empty.requests is None, "Google states no request count, on a day without usage neither"
    text = "\n".join(_provider_section(ProviderSummary(Provider.GOOGLE, "bigquery-export", (compared,))))
    assert "request(s)" not in text
