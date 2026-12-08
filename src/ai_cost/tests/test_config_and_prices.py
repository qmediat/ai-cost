"""Configuration merge semantics, price-book parsing by shape, the drift checker and what ``update`` may write."""

from __future__ import annotations

import copy
import dataclasses
import http.client
import json
import os
import time
import urllib.error
from datetime import date, datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any
from unittest import mock

from .. import config as config_module
from ..config import (
    Paths,
    builtin_config,
    builtin_prices,
    load_config,
    load_pricebook,
    parse_pricebook,
)
from ..errors import ConfigError
from ..models import Alias, CheckStatus, PeakOffpeakPrice, Provider, TokenTierPrice
from ..prices_check import (
    CheckResult,
    ModelCheck,
    ProviderCheck,
    apply_check,
    auto_check,
    check_prices,
    exit_code,
    fetch_variants,
    load_result,
    match_model,
    name_variants,
    page_rows,
    page_text,
    save_result,
    take_lock,
    twin_text,
    vendor_rows,
    wanted_rates,
)
from ..pricing import current_price
from .fixtures import defaults, paths_in


def _shipped_budgets() -> Any:
    """The package as if it shipped budgets, so a merge test can tell "the shipped value" from zero."""
    shipped = builtin_config()
    shipped["budgets"] = {"daily_usd": 150, "monthly_usd": 2500, "per_provider_daily_usd": {"google": 60}}
    package_json = config_module._package_json
    return mock.patch.object(
        config_module,
        "_package_json",
        side_effect=lambda name: copy.deepcopy(shipped) if name == "config.json" else package_json(name),
    )


def test_the_package_ships_no_budget_of_its_own(tmp_path: Path) -> None:
    assert builtin_config()["budgets"] == {"daily_usd": 0, "monthly_usd": 0, "per_provider_daily_usd": {}}
    budgets = load_config(paths_in(tmp_path)).budgets
    assert (budgets.daily_usd, budgets.monthly_usd, dict(budgets.per_provider_daily_usd)) == (
        0,
        0,
        {},
    ), "0 = no check: monitor flags nothing until the user sets a budget"


def test_user_config_subscriptions_replace_and_dicts_merge(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    paths.user_config_dir.mkdir()
    (paths.user_config_dir / "config.json").write_text(
        json.dumps({"subscriptions": [{"plan": "claude-pro"}], "budgets": {"daily_usd": 1}})
    )
    with _shipped_budgets():
        config = load_config(paths)
    assert [s.plan for s in config.subscriptions] == ["claude-pro"]
    assert (
        config.budgets.daily_usd == 1 and config.budgets.monthly_usd == 2500
    ), "the user's key over the shipped"


def test_user_prices_override_by_model_and_keep_the_shape(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    paths.user_config_dir.mkdir()
    (paths.user_config_dir / "prices.json").write_text(
        json.dumps({"providers": {"openai": {"models": {"gpt-6-astra": {"input": 12, "output": 60}}}}})
    )
    book = load_pricebook(paths)
    astra = book.entry(Provider.OPENAI, "gpt-6-astra", None)
    assert (
        isinstance(astra, TokenTierPrice)
        and astra.input == 12
        and astra.output == 60
        and astra.cached_input == 1
    )
    assert book.entry(Provider.OPENAI, "gpt-5.5", None) is not None


def test_override_cannot_change_a_models_shape(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    paths.user_config_dir.mkdir()
    (paths.user_config_dir / "prices.json").write_text(
        json.dumps({"providers": {"deepseek": {"models": {"deepseek-flash": {"input": 0.4, "output": 1.6}}}}})
    )
    try:
        load_pricebook(paths)
    except ConfigError as exc:
        assert "deepseek-flash" in str(exc) and "peak" in str(exc)
    else:
        raise AssertionError("token-tier keys on a peak/off-peak model must be rejected")


def test_display_name_variants_per_provider(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    fable = book.entry(Provider.ANTHROPIC, "claude-fable-5-1", None)
    assert fable is not None and "Claude Fable 5.1" in name_variants(
        Provider.ANTHROPIC, "claude-fable-5-1", fable
    )
    flash = book.entry(Provider.GOOGLE, "gemini-3.8-flash", None)
    assert flash is not None and "Gemini 3.8 Flash" in name_variants(
        Provider.GOOGLE, "gemini-3.8-flash", flash
    )


def test_a_batch_table_before_the_standard_one_still_confirms(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    entry = book.entry(Provider.OPENAI, "gpt-5.6-sol", None)
    assert entry is not None
    page = page_text(
        "<h2>Batch</h2><table><tr><td>gpt-5.6-sol</td><td>$2.00</td><td>$0.20</td><td>$10.00</td></tr></table><h2>Standard</h2><table><tr><td>gpt-5.6-sol</td><td>$4.00</td><td>$0.40</td><td>$20.00</td></tr></table>"
    )
    assert match_model([page], Provider.OPENAI, "gpt-5.6-sol", entry).status is CheckStatus.CONFIRMED
    changed = TokenTierPrice(input=6, output=20)
    assert match_model([page], Provider.OPENAI, "gpt-5.6-sol", changed).status is CheckStatus.CHANGED


def test_update_writes_only_token_tier_pairs_to_the_user_file(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    _, book = defaults(paths)
    result = CheckResult("2026-09-20T00:00:00Z")
    result.providers["openai"] = ProviderCheck(
        "u",
        "fetched",
        {
            "gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0]),
            "gpt-5.5": ModelCheck(CheckStatus.CONFIRMED, [5, 30], [5.0, 30.0]),
        },
    )
    result.providers["deepseek"] = ProviderCheck(
        "u", "fetched", {"deepseek-flash": ModelCheck(CheckStatus.CHANGED, [0.3, 1.2], [0.4, 1.6])}
    )
    applied = apply_check(result, book, paths.user_prices_file())
    assert applied == [("openai", "gpt-6-astra", 12.0, 60.0)]
    written = json.loads(paths.user_prices_file().read_text())
    assert (
        written["providers"]["openai"]["models"]["gpt-6-astra"]["input"] == 12.0
        and "deepseek" not in written["providers"]
    )
    assert result.providers["openai"].models["gpt-6-astra"].status is CheckStatus.APPLIED
    assert result.drift() == [("deepseek", "deepseek-flash")], "a peak/off-peak model stays for a hand edit"
    unresolved = sum(
        check.status is CheckStatus.CHANGED
        for prov in result.providers.values()
        for check in prov.models.values()
    )
    assert unresolved == 1 and exit_code(unresolved) == 4, "one applied, one left: update must not exit 0"
    assert exit_code(0) == 0


def test_apply_leaves_a_pair_listed_output_first(tmp_path: Path) -> None:
    """A vendor page that prints output before input must not be written swapped into the override."""
    paths = paths_in(tmp_path)
    _, book = defaults(paths)
    result = CheckResult(checked_at="2026-09-20T00:00:00Z")
    result.providers["openai"] = ProviderCheck(
        "u", "fetched", {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10.0, 50.0], [60.0, 12.0])}
    )
    assert apply_check(result, book, paths.user_prices_file()) == []
    assert result.providers["openai"].models["gpt-6-astra"].status is CheckStatus.CHANGED
    assert not paths.user_prices_file().exists()


def test_lock_is_atomic_and_a_stale_lock_is_replaced(tmp_path: Path) -> None:
    lock = tmp_path / "prices-check.lock"
    assert take_lock(lock) and not take_lock(lock)
    os.utime(lock, (1, 1))  # ancient: stale
    assert take_lock(lock)


def test_expected_amounts_follow_the_active_price_and_every_deepseek_tariff(tmp_path: Path) -> None:
    from ..config import builtin_prices, parse_pricebook

    prices = builtin_prices()
    prices["providers"]["google"]["models"]["gemini-3.8-flash"]["next"]["from"] = "2020-01-01"
    book = parse_pricebook(prices, {}, "prices")
    flash = book.entry(Provider.GOOGLE, "gemini-3.8-flash", None)
    assert flash is not None and wanted_rates(flash, Provider.GOOGLE)[0] == [
        ("input", 1.5),
        ("output", 7.5),
        ("cached_input", 0.15),
    ], "the page is compared with today's price, the next block's cache rate included"
    deepseek = book.entry(Provider.DEEPSEEK, "deepseek-flash", None)
    assert (
        deepseek is not None and len(wanted_rates(deepseek, Provider.DEEPSEEK)[0]) == 6
    ), "peak and off-peak, all three rates"
    prices = builtin_prices()
    prices["providers"]["xai"]["models"]["grok-4.6"]["long"]["threshold"] = "lots"
    try:
        parse_pricebook(prices, {}, "prices")
    except ConfigError as exc:
        assert "threshold" in str(exc)
    else:
        raise AssertionError("a non-numeric long.threshold must be a ConfigError")


def test_update_leaves_a_model_whose_next_price_is_already_active(tmp_path: Path) -> None:
    """Writing input/output at the top level while `next` is what prices the rows would change nothing."""
    paths = paths_in(tmp_path)
    from ..config import builtin_prices, parse_pricebook

    prices = builtin_prices()
    prices["providers"]["google"]["models"]["gemini-3.8-flash"]["next"]["from"] = "2020-01-01"
    book = parse_pricebook(prices, {}, "prices")
    result = CheckResult(checked_at="2026-09-20T00:00:00Z")
    result.providers["google"] = ProviderCheck(
        "u", "fetched", {"gemini-3.8-flash": ModelCheck(CheckStatus.CHANGED, [1.5, 7.5], [1.6, 8.0])}
    )
    assert apply_check(result, book, paths.user_prices_file()) == []


def test_gemini_4_argon_is_priced_at_two_and_ten_then_four_and_twenty() -> None:
    """2 / 10 / 0.1 per 1M through valid_until, 4 / 20 / 0.2 from the next block's date (flat, no long tier)."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    argon = book.entry(Provider.GOOGLE, "gemini-4-argon", None)
    assert (
        isinstance(argon, TokenTierPrice) and argon.long is None
    ), "a flat token-tier row in the shipped registry"
    last_day = current_price(argon, datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc))
    first_day = current_price(argon, datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert (last_day.input, last_day.output, last_day.cached_input) == (2.0, 10.0, 0.1)
    assert (first_day.input, first_day.output, first_day.cached_input) == (4.0, 20.0, 0.2)


def test_gemini_2_5_pro_is_priced_as_what_answers_it_after_its_shutdown() -> None:
    """Shut down 2026-12-01, its requests route to gemini-3.8-flash (the deprecations page): its own rates and long tier
    through 2026-11-30, 3.8-flash's 0.75 / 3.75 / 0.075 from 2026-12-01 and 1.5 / 7.5 / 0.15 from 2027-01-01 (a nested
    next); gemini-2.5-flash routes to gemini-3.5-flash-lite at 0.3 / 2.5 / 0.03 the same day."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    pro = book.entry(Provider.GOOGLE, "gemini-2.5-pro", None)
    assert isinstance(pro, TokenTierPrice) and pro.long is not None and pro.valid_until == date(2026, 11, 30)
    last_day = current_price(pro, datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc))
    routed = current_price(pro, datetime(2026, 12, 1, tzinfo=timezone.utc))
    risen = current_price(pro, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert (last_day.input, last_day.output, last_day.cached_input, last_day.long is not None) == (
        1.25,
        10.0,
        0.125,
        True,
    )
    assert (routed.input, routed.output, routed.cached_input, routed.long) == (0.75, 3.75, 0.075, None)
    assert (risen.input, risen.output, risen.cached_input) == (1.5, 7.5, 0.15)
    flash = book.entry(Provider.GOOGLE, "gemini-2.5-flash", None)
    assert isinstance(flash, TokenTierPrice) and flash.valid_until == date(2026, 11, 30)
    assert flash.next is not None and flash.next_from == date(
        2026, 12, 1
    ), "its next block is dated the shutdown day"
    lite = current_price(flash, datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert (lite.input, lite.output, lite.cached_input) == (
        0.3,
        2.5,
        0.03,
    )  # 3.5-flash-lite's rates, the same figures as its own


def test_every_dated_shipped_row_carries_its_next_block() -> None:
    """A shipped row with valid_until and no next would price nothing past that day (doctor: "NO next block") and a
    test on its rates would turn red then: every dated row of the registry names what follows."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    dated = [
        (f"{provider.value}/{model}", entry)
        for provider, table in book.models.items()
        for model, entry in table.items()
        if isinstance(entry, TokenTierPrice) and entry.valid_until is not None
    ]
    assert dated, "the registry ships dated rows (argon, 3.8-flash, 2.5-pro …)"
    missing = [name for name, entry in dated if entry.next is None]
    assert missing == [], f"dated rows without a next block: {missing}"


# (input, output, cached input) USD per 1M, Standard tier, ai.google.dev/gemini-api/docs/pricing on 2026-10-16
GOOGLE_ROWS_2026_10_16 = {
    "gemini-3.6-flash": (0.75, 3.75, 0.075),
    "gemini-3.5-flash-lite": (0.3, 2.5, 0.03),
    "gemini-3.1-flash-lite": (0.25, 1.5, 0.025),
    "gemini-2.5-flash": (0.3, 2.5, 0.03),
    "gemini-2.5-flash-lite": (0.1, 0.4, 0.01),
}


def test_the_google_flash_lines_the_key_serves_are_priced() -> None:
    """Each id the key serves has its own row (not a prefix match) with the page's input, output and cached rates."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    when = datetime(2026, 10, 16, tzinfo=timezone.utc)
    rates = {}
    for model in GOOGLE_ROWS_2026_10_16:
        entry = book.models[Provider.GOOGLE].get(model)
        assert isinstance(entry, TokenTierPrice), f"{model} has a row of its own"
        price = current_price(entry, when)
        rates[model] = (price.input, price.output, price.cached_input)
    assert rates == GOOGLE_ROWS_2026_10_16


def test_gemini_3_6_flash_doubles_on_2027_01_01() -> None:
    """The 3.6 Flash row carries the announced 1.50 / 7.50 / 0.15 from 2027-01-01, as 3.8 Flash does."""
    flash = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.GOOGLE]["gemini-3.6-flash"]
    assert isinstance(flash, TokenTierPrice)
    last_day = current_price(flash, datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc))
    first_day = current_price(flash, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert (last_day.input, last_day.output, last_day.cached_input) == (0.75, 3.75, 0.075)
    assert (first_day.input, first_day.output, first_day.cached_input) == (1.5, 7.5, 0.15)


def test_gemini_3_5_flash_keeps_its_last_listed_price() -> None:
    """Served by the key, no longer on the page: priced at 1.50 / 9.00 / 0.15 as listed on 2026-08-03."""
    flash = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.GOOGLE]["gemini-3.5-flash"]
    assert isinstance(flash, TokenTierPrice)
    assert (flash.input, flash.output, flash.cached_input) == (1.5, 9.0, 0.15)


def test_each_rolling_alias_prices_as_its_measured_target() -> None:
    """The targets measured on 2026-10-16 (modelVersion of a call): a usage row naming an alias takes that row."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    measured = {
        "gemini-pro-latest": "gemini-3.1-pro-preview",
        "gemini-flash-latest": "gemini-3.8-flash",
        "gemini-flash-lite-latest": "gemini-3.5-flash-lite",
    }
    table = book.models[Provider.GOOGLE]
    when = datetime(2026, 10, 16, 12, tzinfo=timezone.utc)
    resolved = {alias: book.entry(Provider.GOOGLE, alias, when) for alias in measured}
    assert resolved == {alias: table[target] for alias, target in measured.items()}


def test_an_override_of_the_aliased_row_keeps_its_alias() -> None:
    """The same row id in the user file replaces the shipped row: its alias is not listed twice."""
    row = {"aliases": [{"id": "gemini-pro-latest", "from": "2026-10-20"}]}
    over = {"providers": {"google": {"models": {"gemini-3.1-pro-preview": row}}}}
    book = parse_pricebook(builtin_prices(), over, "prices")
    target = book.models[Provider.GOOGLE]["gemini-3.1-pro-preview"]
    assert (
        book.entry(Provider.GOOGLE, "gemini-pro-latest", datetime(2026, 10, 20, tzinfo=timezone.utc))
        is target
    )


def test_a_dated_alias_prices_a_row_by_the_day_it_was_made() -> None:
    """gemini-pro-latest answered as 2.5-pro on 2026-05-11 and as 3.1-pro-preview on 2026-10-16."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = book.models[Provider.GOOGLE]
    may = book.entry(Provider.GOOGLE, "gemini-pro-latest", datetime(2026, 5, 11, 9, tzinfo=timezone.utc))
    october = book.entry(Provider.GOOGLE, "gemini-pro-latest", datetime(2026, 10, 16, 9, tzinfo=timezone.utc))
    assert (may, october) == (table["gemini-2.5-pro"], table["gemini-3.1-pro-preview"])


def test_an_alias_outside_every_window_is_unpriced() -> None:
    """flash-latest was first measured on 2026-10-16: a row of 2026-09-01 naming it is unpriced, never a guess."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    assert (
        book.entry(Provider.GOOGLE, "gemini-flash-latest", datetime(2026, 9, 1, tzinfo=timezone.utc)) is None
    )


def test_a_rows_own_id_beats_an_alias() -> None:
    """Built past the load check (which refuses it): the row named by the id wins over a row aliasing that id."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = dict(book.models[Provider.GOOGLE])
    flash = table["gemini-2.5-flash"]
    assert isinstance(flash, TokenTierPrice)
    table["gemini-2.5-flash"] = dataclasses.replace(flash, aliases=(Alias("gemini-3.8-flash"),))
    shadowed = dataclasses.replace(book, models={**book.models, Provider.GOOGLE: table})
    assert shadowed.entry(Provider.GOOGLE, "gemini-3.8-flash", None) is table["gemini-3.8-flash"]


def test_an_alias_wins_over_a_prefix_match() -> None:
    """An id that is both an alias of one row and starts with another row's id takes the aliased row."""
    prices = builtin_prices()
    models = prices["providers"]["google"]["models"]
    models["gemini-2.5-flash"]["aliases"] = ["gemini-3.8-flash-latest"]
    book = parse_pricebook(prices, {}, "prices")
    aliased = book.models[Provider.GOOGLE]["gemini-2.5-flash"]
    assert (
        book.entry(Provider.GOOGLE, "gemini-3.8-flash-latest", None) is aliased
    ), "not the gemini-3.8-flash prefix row"


def test_a_preview_id_resolves_to_its_row_by_prefix() -> None:
    """The page lists no separate -preview row: ``gemini-3.1-flash-lite-preview`` takes gemini-3.1-flash-lite."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    assert "gemini-3.1-flash-lite-preview" not in book.models[Provider.GOOGLE]
    row = book.models[Provider.GOOGLE]["gemini-3.1-flash-lite"]
    assert book.entry(Provider.GOOGLE, "gemini-3.1-flash-lite-preview", None) is row


# (input, cache write 5m, cache write 1h, cache read, output) USD per 1M, platform.claude.com pricing on 2026-10-16
CLAUDE_5_5_ROWS = {
    "claude-opus-5-5": (4.0, 5.0, 8.0, 0.2, 20.0),
    "claude-sonnet-5-5": (2.0, 2.5, 4.0, 0.1, 10.0),
    "claude-haiku-5-5": (0.1, 0.125, 0.2, 0.01, 0.5),
}


def _claude_rates(entry: TokenTierPrice) -> tuple[float, ...]:
    return (entry.input, entry.cache_write_5m, entry.cache_write_1h, entry.cache_read, entry.output)


def test_the_claude_5_5_rows_are_priced() -> None:
    """Opus, Sonnet and Haiku 5.5 each have a row of their own with the page's five rates."""
    table = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.ANTHROPIC]
    rates = {}
    for model in CLAUDE_5_5_ROWS:
        entry = table.get(model)
        assert isinstance(entry, TokenTierPrice), f"{model} has a row of its own"
        rates[model] = _claude_rates(entry)
    assert rates == CLAUDE_5_5_ROWS


def test_haiku_5_5_prompts_over_100k_take_the_long_tier() -> None:
    """Haiku 5.5 is the one 5.5 model whose long prompts cost more: 0.50 / 0.625 / 1 / 0.05 / 2.50 above 100 000."""
    haiku = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.ANTHROPIC]["claude-haiku-5-5"]
    assert isinstance(haiku, TokenTierPrice) and isinstance(haiku.long, TokenTierPrice)
    assert haiku.long_threshold == 100_000
    assert _claude_rates(haiku.long) == (0.5, 0.625, 1.0, 0.05, 2.5)


def test_claude_opus_5_5_takes_its_own_row_not_opus_5() -> None:
    """Until 2026-10-16 the prefix rule priced Opus 5.5 at Opus 5's 5/25; it has a row of its own (4/20)."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = book.models[Provider.ANTHROPIC]
    assert book.entry(Provider.ANTHROPIC, "claude-opus-5-5", None) is table["claude-opus-5-5"]


def test_a_bracketed_window_id_takes_its_model_row() -> None:
    """``[1m]`` names the 1M window, billed at the model's rate: it resolves to the model's own row."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = book.models[Provider.ANTHROPIC]
    models = ("claude-opus-5-5", "claude-sonnet-5-5")
    resolved = {m: book.entry(Provider.ANTHROPIC, f"{m}[1m]", None) for m in models}
    assert resolved == {m: table[m] for m in resolved}


def test_a_dated_id_resolves_to_its_row() -> None:
    """A snapshot date after the row id (``claude-opus-5-20261001``) is the same model."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    opus = book.models[Provider.ANTHROPIC]["claude-opus-5"]
    assert book.entry(Provider.ANTHROPIC, "claude-opus-5-20261001", None) is opus


def test_audio_image_and_live_ids_are_other_models() -> None:
    """TTS, image and native-audio ids bill at their own rates: no text row prices them by prefix."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    others = (
        "gemini-2.5-flash-preview-tts",
        "gemini-2.5-flash-image",
        "gemini-3.1-flash-lite-image",
        "gemini-3.8-flash-tts",
        "gemini-2.5-pro-preview-tts",
        "gemini-2.5-flash-native-audio-preview-09-2025",
        "gemini-3.8-flash-live",
    )
    assert {model: book.entry(Provider.GOOGLE, model, None) for model in others} == dict.fromkeys(others)


def test_dated_preview_and_exp_ids_take_their_row() -> None:
    """``-preview-<MM-YYYY>``, ``-exp-<date>`` and ``-<YYYY-MM-DD>`` are snapshots of the row's model."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = book.models[Provider.GOOGLE]
    ids = {
        "gemini-2.5-flash-preview-09-2025": "gemini-2.5-flash",
        "gemini-2.5-flash-exp-20250301": "gemini-2.5-flash",
        "gemini-2.5-flash-lite-2026-01-15": "gemini-2.5-flash-lite",
    }
    assert {m: book.entry(Provider.GOOGLE, m, None) for m in ids} == {m: table[row] for m, row in ids.items()}


def test_a_distinct_id_that_extends_a_row_id_is_unpriced() -> None:
    """``gemini-3.8-flash-lite-x`` is another model: unpriced and listed, never the 3.8-flash row's rate."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    assert "gemini-3.8-flash" in book.models[Provider.GOOGLE]
    assert book.entry(Provider.GOOGLE, "gemini-3.8-flash-lite-x", None) is None


def test_gemini_3_pro_preview_keeps_its_last_documented_price() -> None:
    """No longer on the page (2026-10-16): 2 / 12 / 0.2, > 200k 4 / 18 / 0.4, as 3.1 Pro Preview's same tier."""
    pro = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.GOOGLE]["gemini-3-pro-preview"]
    assert isinstance(pro, TokenTierPrice) and isinstance(pro.long, TokenTierPrice)
    assert (pro.input, pro.output, pro.cached_input, pro.long_threshold) == (2.0, 12.0, 0.2, 200_000)
    assert (pro.long.input, pro.long.output, pro.long.cached_input) == (4.0, 18.0, 0.4)


def test_endpoint_and_month_day_preview_ids_take_their_row() -> None:
    """``-customtools`` is listed under 3.1 Pro Preview's row; ``-preview-05-06`` is a dated 2.5 Pro preview."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    table = book.models[Provider.GOOGLE]
    ids = {
        "gemini-3.1-pro-preview-customtools": "gemini-3.1-pro-preview",
        "gemini-2.5-pro-preview-05-06": "gemini-2.5-pro",
    }
    assert {m: book.entry(Provider.GOOGLE, m, None) for m in ids} == {m: table[row] for m, row in ids.items()}


def test_pro_latest_before_its_first_measurement_is_unpriced() -> None:
    """gemini-pro-latest was first measured on 2026-05-11: a row of the day before names no known model."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    day_before = datetime(2026, 5, 10, 12, tzinfo=timezone.utc)
    assert book.entry(Provider.GOOGLE, "gemini-pro-latest", day_before) is None


def test_the_long_tier_cache_rates_confirm_a_price() -> None:
    """Haiku 5.5's > 100k cache read and writes are part of what the drift check confirms."""
    haiku = parse_pricebook(builtin_prices(), {}, "prices").models[Provider.ANTHROPIC]["claude-haiku-5-5"]
    wanted, _ = wanted_rates(haiku, Provider.ANTHROPIC)
    long_cache = {name: rate for name, rate in wanted if name.startswith("long cache")}
    assert long_cache == {"long cache_read": 0.05, "long cache_write_5m": 0.625, "long cache_write_1h": 1.0}


def test_another_models_id_in_the_header_ends_the_row() -> None:
    """A TTS id after the display name is another model's row: its figures never confirm the text model."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    flash = book.models[Provider.GOOGLE]["gemini-2.5-flash"]
    page = "Gemini 2.5 Flash gemini-2.5-flash-preview-tts $0.30 $2.50 $0.03"
    assert match_model([page], Provider.GOOGLE, "gemini-2.5-flash", flash).status is not CheckStatus.CONFIRMED
    rows = vendor_rows(book, Provider.GOOGLE)
    assert match_model([page], Provider.GOOGLE, "gemini-2.5-flash", flash, rows).status is not (
        CheckStatus.CONFIRMED
    ), "with the rows check_prices builds too: the TTS id has no row, and it is a model"


def test_a_lookup_without_a_day_takes_an_alias_only_one_row_names() -> None:
    """at=None is "any window": flash-latest (one row) resolves, pro-latest (two rows, by day) is unpriced."""
    book = parse_pricebook(builtin_prices(), {}, "prices")
    flash = book.models[Provider.GOOGLE]["gemini-3.8-flash"]
    assert book.entry(Provider.GOOGLE, "gemini-flash-latest", None) is flash
    assert book.entry(Provider.GOOGLE, "gemini-pro-latest", None) is None


def test_auto_check_reports_saved_drift_and_spawns_once_when_due(tmp_path: Path) -> None:
    paths = Paths(**{**paths_in(tmp_path).__dict__, "offline": False})
    _, book = defaults(paths)
    stale = CheckResult(
        "2000-01-01T00:00:00Z",
        {
            "openai": ProviderCheck(
                "u", "fetched", {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0])}
            )
        },
    )
    save_result(paths, stale)
    spawned: list[list[str]] = []

    def spawn(command: list[str], **_: object) -> None:
        spawned.append(command)

    drift, started = auto_check(paths, book, spawn=spawn)
    _, started_again = auto_check(paths, book, spawn=spawn)
    assert drift == [("openai", "gpt-6-astra")] and started and not started_again and len(spawned) == 1
    assert spawned[0][-3:] == ["prices", "check", "--quiet"]


def test_a_vendor_the_check_did_not_read_keeps_its_saved_drift(tmp_path: Path) -> None:
    """A failed read, or a vendor left out by --providers, is a missing observation: its saved drift survives."""
    paths = paths_in(tmp_path)
    _, book = defaults(paths)
    changed = {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0])}
    other = {"claude-fable-5": ModelCheck(CheckStatus.CHANGED, [3, 15], [4.0, 20.0])}
    earlier = CheckResult(
        "2026-11-10T00:00:00Z",
        {"openai": ProviderCheck("u", "fetched", changed), "anthropic": ProviderCheck("v", "fetched", other)},
    )
    save_result(paths, earlier)
    both = [("openai", "gpt-6-astra"), ("anthropic", "claude-fable-5")]

    def cut_off(url: str, timeout: int = 15) -> str:
        raise http.client.IncompleteRead(b"<html>cut", 4989)

    with mock.patch("ai_cost.prices_check.fetch", side_effect=cut_off):
        save_result(paths, check_prices(book, ["openai"]))
        limited = load_result(paths)
        save_result(paths, check_prices(book))
    whole = load_result(paths)
    assert limited is not None and whole is not None
    assert limited.checked_at == earlier.checked_at, "a check limited by --providers does not move check_due"
    assert sorted(limited.drift()) == sorted(both) and limited.providers["anthropic"].status == "fetched"
    openai = limited.providers["openai"]
    assert openai.status.startswith("fetch-failed IncompleteRead") and openai.read_at == earlier.checked_at
    assert earlier.checked_at in openai.status, "the status names when the kept entry was read"
    assert whole.checked_at != earlier.checked_at, "a check of every vendor moves check_due, read or not"
    assert sorted(whole.drift()) == sorted(both) and whole.providers["openai"].read_at == earlier.checked_at


def test_a_null_plan_override_removes_the_plan_instead_of_zeroing_it() -> None:
    name = next(iter(builtin_prices()["plans"]))
    book = parse_pricebook(builtin_prices(), {"plans": {name: None}}, "prices")
    assert name not in book.plans, "null = absent, never a zero-dollar plan"
    assert parse_pricebook(builtin_prices(), {}, "prices").plans[name].monthly_usd > 0


def test_the_printed_registry_matches_what_the_book_prices_with() -> None:
    base = builtin_prices()
    name = next(iter(base["plans"]))
    book = parse_pricebook(base, {"providers": {"github": None}, "plans": {name: None}}, "prices")
    assert (
        book.raw["providers"]["github"] == base["providers"]["github"]
    ), "a null provider override masks nothing"
    assert (
        name not in book.raw["plans"] and name not in book.plans
    ), "a null plan override removes the plan everywhere"
    model = next(iter(base["providers"]["openai"]["models"]))
    nested = parse_pricebook(base, {"providers": {"openai": {"models": {model: None}}}}, "prices")
    assert nested.raw["providers"]["openai"]["models"][model] == base["providers"]["openai"]["models"][model]
    assert (
        nested.entry(Provider.OPENAI, model, None) is not None
    ), "a null model override is absent, at any depth"
    field_null = parse_pricebook(
        base, {"providers": {"openai": {"models": {model: {"cached_input": None}}}}}, "prices"
    )
    entry = field_null.entry(Provider.OPENAI, model, None)
    assert (
        isinstance(entry, TokenTierPrice)
        and entry.cached_input == base["providers"]["openai"]["models"][model]["cached_input"]
    )
    assert (
        field_null.raw["providers"]["openai"]["models"][model]["cached_input"] == entry.cached_input
    ), "one reading"
    unknown = parse_pricebook(base, {"providers": {"openai": {"models": {"gpt-nope": None}}}}, "prices")
    assert (
        unknown.entry(Provider.OPENAI, "gpt-nope", None) is None
    ), "a null override of an unknown model is no override"


def test_a_lock_released_between_the_failed_create_and_the_reclaim_is_taken(tmp_path: Path) -> None:
    from ..prices_check import _reclaim, take_lock

    lock = tmp_path / "check.lock"
    assert _reclaim(lock) is True, "a missing lock holds nothing"
    real_open = os.open
    attempts: list[int] = []

    def racing_open(path: Any, flags: int, mode: int = 0o777) -> int:
        attempts.append(1)
        if (
            len(attempts) == 1
        ):  # another process holds the lock at the first attempt and releases it right after
            raise FileExistsError(str(path))
        return real_open(path, flags, mode)

    with mock.patch("os.open", side_effect=racing_open):
        assert take_lock(lock) is True, "the second attempt creates the lock"
    assert lock.read_text() == str(os.getpid())


def test_an_unwritable_state_or_prices_file_is_a_tool_error_not_a_traceback(tmp_path: Path) -> None:
    from ..errors import ToolError

    paths = paths_in(tmp_path)
    paths.state_dir.parent.mkdir(parents=True, exist_ok=True)
    paths.state_dir.write_text("a file where the state directory should be")
    try:
        save_result(paths, CheckResult("2026-09-20T00:00:00Z"))
    except ToolError as exc:
        assert "cannot write" in str(exc) and "prices-check.json" in str(exc)
    else:
        raise AssertionError("a file in place of the state directory must be a ToolError")
    _, book = defaults(paths)
    result = CheckResult("2026-09-20T00:00:00Z")
    changed = {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0])}
    result.providers["openai"] = ProviderCheck("u", "fetched", changed)
    blocked = paths.user_config_dir / "blocked"
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("a file where the prices directory should be")
    try:
        apply_check(result, book, blocked / "prices.json")
    except ToolError as exc:
        assert "cannot write" in str(exc)
    else:
        raise AssertionError("an unwritable prices file must be a ToolError")


def test_reclaim_never_deletes_a_lock_another_process_recreated(tmp_path: Path) -> None:
    from ..prices_check import LOCK_SECONDS

    lock = tmp_path / "check.lock"
    lock.write_text("stale")
    old = time.time() - LOCK_SECONDS - 10
    os.utime(lock, (old, old))
    real_open = os.open

    def open_after_another_took_it(path: Any, flags: int, mode: int = 0o777) -> int:
        if Path(path) == lock and lock.read_text() == "stale":  # our first create: another process was faster
            lock.write_text("fresh-other")  # it reclaimed the stale lock and holds a fresh one now
            raise FileExistsError(str(path))
        return real_open(path, flags, mode)

    with mock.patch("os.open", side_effect=open_after_another_took_it):
        assert (
            take_lock(lock) is False
        ), "the lock is fresh under the reclaim marker: theirs, not ours to delete"
    assert lock.read_text() == "fresh-other", "untouched"
    assert not list(tmp_path.glob("*.reclaim")), "the marker is released"


def test_a_reclaim_in_progress_elsewhere_wins_and_a_crashed_one_expires(tmp_path: Path) -> None:
    from ..prices_check import LOCK_SECONDS

    lock, marker = tmp_path / "check.lock", tmp_path / "check.lock.reclaim"
    old = time.time() - LOCK_SECONDS - 10
    lock.write_text("stale")
    os.utime(lock, (old, old))
    marker.write_text("")  # a live reclaim by another process
    assert take_lock(lock) is False and lock.read_text() == "stale" and marker.exists(), "yield to it"
    os.utime(marker, (old, old))  # the marker of a reclaim that crashed long ago
    assert take_lock(lock) is True, "cleared, then the stale lock is reclaimed and replaced"
    assert lock.read_text() == str(os.getpid()) and not marker.exists()


def test_a_copilot_price_left_in_a_user_prices_file_is_not_read() -> None:
    old = {"providers": {"github": {"copilot": {"units_per_code_review": 13, "overage_usd_per_unit": 0.04}}}}
    book = parse_pricebook(builtin_prices(), old, "prices")
    assert "copilot" not in builtin_prices()["providers"]["github"], "the package ships no Copilot price"
    assert not hasattr(book.github, "overage_usd_per_unit"), "nothing prices a review"


def test_prices_update_writes_under_a_null_provider_override(tmp_path: Path) -> None:
    paths = paths_in(tmp_path)
    paths.user_config_dir.mkdir(parents=True, exist_ok=True)
    paths.user_prices_file().write_text(
        json.dumps({"providers": {"openai": None}})
    )  # null = no override, so far
    _, book = defaults(paths)
    result = CheckResult("2026-09-20T00:00:00Z")
    changed = {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0])}
    result.providers["openai"] = ProviderCheck("u", "fetched", changed)
    assert apply_check(result, book, paths.user_prices_file()) == [("openai", "gpt-6-astra", 12.0, 60.0)]
    written = json.loads(paths.user_prices_file().read_text())
    assert written["providers"]["openai"]["models"]["gpt-6-astra"] == {"input": 12.0, "output": 60.0}


def test_prices_update_with_an_unreadable_user_file_is_a_tool_error(tmp_path: Path) -> None:
    from ..errors import ToolError

    paths = paths_in(tmp_path)
    _, book = defaults(paths)
    result = CheckResult("2026-09-20T00:00:00Z")
    changed = {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0])}
    result.providers["openai"] = ProviderCheck("u", "fetched", changed)
    paths.user_config_dir.mkdir(parents=True, exist_ok=True)
    not_json, a_list, a_dir = (
        paths.user_config_dir / name for name in ("not-json.json", "list.json", "dir.json")
    )
    not_json.write_text("{not json")
    a_list.write_text("[]")
    a_dir.mkdir()
    for target in (not_json, a_list, a_dir):
        try:
            apply_check(result, book, target)
        except ToolError as exc:
            assert "cannot read" in str(exc) and target.name in str(exc)
        else:
            raise AssertionError(
                f"{target.name}: an unreadable user file must be a ToolError, never a traceback"
            )


def test_prices_update_never_overwrites_a_malformed_shape_on_its_path(tmp_path: Path) -> None:
    from ..errors import ToolError

    paths = paths_in(tmp_path)
    paths.user_config_dir.mkdir(parents=True, exist_ok=True)
    _, book = defaults(paths)
    result = CheckResult("2026-09-20T00:00:00Z")
    changed = {"gpt-6-astra": ModelCheck(CheckStatus.CHANGED, [10, 50], [12.0, 60.0])}
    result.providers["openai"] = ProviderCheck("u", "fetched", changed)
    shapes: list[dict[str, Any]] = [{"providers": []}, {"providers": {"openai": "oops"}}]
    for shape in shapes:
        paths.user_prices_file().write_text(json.dumps(shape))
        try:
            apply_check(result, book, paths.user_prices_file())
        except ToolError as exc:
            assert "cannot update" in str(exc) and "providers" in str(exc), str(exc)
        else:
            raise AssertionError(f"{shape}: a malformed path must be a ToolError, never rewritten")
        assert json.loads(paths.user_prices_file().read_text()) == shape, "untouched"


def test_a_changed_cache_rate_in_the_models_row_is_caught(tmp_path: Path) -> None:
    """Anthropic lists every cache rate in the model's row: a changed one is a change (DEF-AC-01)."""
    _, book = defaults(paths_in(tmp_path))
    fable = book.entry(Provider.ANTHROPIC, "claude-fable-5-1", None)
    assert isinstance(fable, TokenTierPrice)
    rates = [fable.input, fable.cache_write_5m, fable.cache_write_1h, fable.cache_read, fable.output]
    row = "".join(f"<td>${rate:g}</td>" for rate in rates)
    same = page_text(f"<table><tr><td>Claude Fable 5.1</td>{row}</tr></table>")
    assert match_model([same], Provider.ANTHROPIC, "claude-fable-5-1", fable).status is CheckStatus.CONFIRMED
    moved = page_text(
        f"<table><tr><td>Claude Fable 5.1</td>{row.replace(f'${fable.cache_read:g}<', '$9.99<')}</tr></table>"
    )
    assert match_model([moved], Provider.ANTHROPIC, "claude-fable-5-1", fable).status is CheckStatus.CHANGED


def test_a_cache_rate_listed_apart_is_named_when_the_row_lacks_it(tmp_path: Path) -> None:
    """Alibaba shows cached input as a share in prose: the price confirms on its pair, the rate is said, never a change."""
    _, book = defaults(paths_in(tmp_path))
    qwen = book.entry(Provider.ALIBABA, "qwen3.8-flash", None)
    assert isinstance(qwen, TokenTierPrice) and qwen.cached_input
    row = f"<tr><td>qwen3.8-flash</td><td>${qwen.input:g}</td><td>${qwen.output:g}</td></tr>"
    row = f"<table>{row}<tr><td>qwen3.8-max</td><td>$2</td><td>$6</td></tr></table>"
    elsewhere = page_text(row + f"<p>Batch: ${qwen.cached_input:g} per 1M</p>")
    found = match_model([elsewhere], Provider.ALIBABA, "qwen3.8-flash", qwen)
    assert found.status is CheckStatus.CONFIRMED and found.unchecked == [
        f"cached_input {qwen.cached_input:g}"
    ], "an amount somewhere on the page proves nothing"
    in_row = row.replace("</tr>", f"<td>${qwen.cached_input:g}</td></tr>", 1)
    assert match_model([page_text(in_row)], Provider.ALIBABA, "qwen3.8-flash", qwen).unchecked == []


def _anthropic_rows(*rows: tuple[str, list[float]]) -> str:
    cells = "".join(
        f"<tr><td>{name}</td>" + "".join(f"<td>${rate:g} / MTok</td>" for rate in rates) + "</tr>"
        for name, rates in rows
    )
    return page_text(f"<table>{cells}</table>")


def test_a_neighbours_row_never_confirms_a_model(tmp_path: Path) -> None:
    """The live page's case: Claude Fable 5's cache read changed, the next row (Mythos 5) still shows the old one."""
    _, book = defaults(paths_in(tmp_path))
    fable = book.entry(Provider.ANTHROPIC, "claude-fable-5", None)
    assert isinstance(fable, TokenTierPrice)
    own = [fable.input, fable.output, fable.cache_write_5m, fable.cache_write_1h]
    page = _anthropic_rows(
        ("Claude Fable 5.1", [10, 50, 12.5, 20, 0.25]),
        ("Claude Fable 5", [*own, fable.cache_read + 0.25]),
        ("Claude Mythos 5", [*own, fable.cache_read]),
    )
    check = match_model([page], Provider.ANTHROPIC, "claude-fable-5", fable)
    assert check.status is CheckStatus.CHANGED and check.missing == [f"cache_read {fable.cache_read:g}"]
    only_longer = _anthropic_rows(("Claude Fable 5.1", [*own, fable.cache_read]))
    assert (
        match_model([only_longer], Provider.ANTHROPIC, "claude-fable-5", fable).status
        is CheckStatus.NOT_FOUND
    ), "Claude Fable 5 inside Claude Fable 5.1 is another model"


def test_openai_lists_cached_input_in_the_row_and_a_change_there_is_caught(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    sol = book.entry(Provider.OPENAI, "gpt-5.6-sol", None)
    assert isinstance(sol, TokenTierPrice) and sol.cached_input
    cells = [sol.input, sol.cached_input, sol.output]
    row = "".join(f"<td>${rate:.2f}</td>" for rate in cells)
    same = page_text(
        f"<table><tr><td>gpt-5.6-sol</td>{row}</tr><tr><td>gpt-6-astra</td><td>$0.40</td></tr></table>"
    )
    assert match_model([same], Provider.OPENAI, "gpt-5.6-sol", sol).status is CheckStatus.CONFIRMED
    moved = same.replace(f"${sol.cached_input:.2f}", "$0.55", 1)
    check = match_model([moved], Provider.OPENAI, "gpt-5.6-sol", sol)
    assert check.status is CheckStatus.CHANGED and check.missing == [
        f"cached_input {sol.cached_input:g}"
    ], "gpt-6-astra's $0.40 is its own row's"


def test_a_changed_long_context_rate_is_a_change(tmp_path: Path) -> None:
    """On a row whose long tier has no end date (gemini-3.1-pro-preview); gemini-2.5-pro's ends with its 2026-12-01
    shutdown, so a test on it would turn red that day (the check compares the rates in force today)."""
    _, book = defaults(paths_in(tmp_path))
    pro = book.entry(Provider.GOOGLE, "gemini-3.1-pro-preview", None)
    assert isinstance(pro, TokenTierPrice) and pro.long is not None and pro.valid_until is None
    rates = [pro.input, pro.long.input, pro.output, pro.long.output, pro.cached_input, pro.long.cached_input]
    section = "Gemini 3.1 Pro Preview Input price " + " ".join(f"${rate:g}" for rate in rates)
    assert (
        match_model([section], Provider.GOOGLE, "gemini-3.1-pro-preview", pro).status is CheckStatus.CONFIRMED
    )
    moved = section.replace(f"${pro.long.output:g}", "$19")
    check = match_model([moved], Provider.GOOGLE, "gemini-3.1-pro-preview", pro)
    assert check.status is CheckStatus.CHANGED and check.missing == [f"long output {pro.long.output:g}"]


def test_a_table_that_names_its_models_in_its_header_is_read_by_columns(tmp_path: Path) -> None:
    """DeepSeek's recorded pricing page: each model is confirmed by the cells under its own name, and by nothing else.

    The header row names the models (`deepseek-flash(1) | deepseek-v4-pro`), each price is a row; the page's next
    section prices the Search API at $0.75.
    """
    _, book = defaults(paths_in(tmp_path))
    recorded = resources.files(__package__).joinpath("data/deepseek-pricing")
    page = page_text(recorded.joinpath("pricing.html").read_text("utf-8"))
    twin = twin_text(recorded.joinpath("pricing.md").read_text("utf-8"))
    rows = vendor_rows(book, Provider.DEEPSEEK)
    for model in ("deepseek-flash", "deepseek-v4-pro"):
        entry = book.entry(Provider.DEEPSEEK, model, None)
        assert isinstance(entry, PeakOffpeakPrice)
        tariffs = (entry.peak, entry.offpeak)
        own = sorted(
            getattr(tariff, rate) for tariff in tariffs for rate in ("cache_hit", "cache_miss", "output")
        )
        for texts in ([page, twin], [page]):
            check = match_model(texts, Provider.DEEPSEEK, model, entry, rows)
            assert check.status is CheckStatus.CONFIRMED, (model, len(texts), check.seen)
            assert sorted(check.seen) == own, f"{model}: its own column only, {len(texts)} variant(s)"


def test_the_state_file_keeps_what_a_row_lacks_and_an_older_one_loads() -> None:
    result = CheckResult(checked_at="2026-09-30T00:00:00Z")
    result.providers["openai"] = ProviderCheck(
        "u",
        "fetched",
        {"m": ModelCheck(CheckStatus.CHANGED, [1.0, 2.0], [1.0], ["output 2"], ["cached_input 0.1"])},
    )
    back = CheckResult.from_json(result.to_json()).providers["openai"].models["m"]
    assert (back.missing, back.unchecked) == (["output 2"], ["cached_input 0.1"])
    old = {
        "providers": {
            "openai": {"url": "u", "status": "s", "models": {"m": {"status": "confirmed", "expected": [1]}}}
        }
    }
    assert CheckResult.from_json(old).providers["openai"].models["m"].unchecked == []


def test_update_writes_a_pair_only_when_the_check_expected_a_pair(tmp_path: Path) -> None:
    """A row cut to two amounts for a vendor whose row holds cache rates is not a price row: a hand edit."""
    _, book = defaults(paths_in(tmp_path))
    user = tmp_path / "prices.json"
    result = CheckResult(checked_at="2026-09-30T00:00:00Z")
    three = ModelCheck(CheckStatus.CHANGED, [1.25, 10.0, 0.125], [1.5, 2.5], missing=["input 1.25"])
    pair = ModelCheck(CheckStatus.CHANGED, [0.15, 0.47], [0.2, 0.47], missing=["input 0.15"])
    result.providers["google"] = ProviderCheck("u", "fetched", {"gemini-2.5-pro": three})
    result.providers["alibaba"] = ProviderCheck("u", "fetched", {"qwen3.8-flash": pair})
    applied = apply_check(result, book, user)
    assert [(p, m) for p, m, _, _ in applied] == [("alibaba", "qwen3.8-flash")]
    assert three.status is CheckStatus.CHANGED and pair.status is CheckStatus.APPLIED and pair.missing == []


def test_the_vendors_rows_end_at_any_of_its_model_names_and_a_name_is_whole(tmp_path: Path) -> None:
    """As check_prices builds them: every model's names of the vendor; an id inside a longer id is another model."""

    _, book = defaults(paths_in(tmp_path))
    models = book.models[Provider.ANTHROPIC]
    rows = page_rows(
        Provider.ANTHROPIC, [n for m, e in models.items() for n in name_variants(Provider.ANTHROPIC, m, e)]
    )
    opus = models["claude-opus-5"]
    assert isinstance(opus, TokenTierPrice)
    figures = " ".join(
        f"${rate:g}" for rate in (opus.input, opus.output, opus.cache_write_5m, opus.cache_write_1h)
    )
    page = f"Claude Opus 5 {figures} Sonnet 5 ${opus.cache_read:g}"
    check = match_model([page], Provider.ANTHROPIC, "claude-opus-5", opus, rows)
    assert (
        check.status is CheckStatus.CHANGED
    ), "Sonnet 5 starts another row: its figure is not Opus 5's cache read"
    sol = TokenTierPrice(input=4.0, output=20.0)
    only_longer = "gpt-5.6-sol $4.00 $20.00"
    assert match_model([only_longer], Provider.OPENAI, "gpt-5.6", sol).status is CheckStatus.NOT_FOUND


def _vendor_rows(provider: Provider, book: Any) -> Any:

    models = book.models[provider]
    return page_rows(provider, [n for m, e in models.items() for n in name_variants(provider, m, e)])


def test_a_row_ends_at_a_neighbour_written_as_an_id(tmp_path: Path) -> None:
    """A page whose rows name models by id: the next id ends the row as a display name does."""
    _, book = defaults(paths_in(tmp_path))
    fable = book.entry(Provider.ANTHROPIC, "claude-fable-5", None)
    assert isinstance(fable, TokenTierPrice)
    own = [fable.input, fable.output, fable.cache_write_5m, fable.cache_write_1h]
    page = " ".join(
        f"{name} " + " ".join(f"${rate:g} / MTok" for rate in rates)
        for name, rates in (
            ("claude-fable-5", [*own, fable.cache_read + 0.25]),
            ("claude-mythos-5", [*own, fable.cache_read]),
        )
    )
    check = match_model(
        [page], Provider.ANTHROPIC, "claude-fable-5", fable, _vendor_rows(Provider.ANTHROPIC, book)
    )
    assert check.status is CheckStatus.CHANGED, "claude-mythos-5's cache read is not claude-fable-5's"


def test_the_models_own_id_and_endpoint_do_not_end_its_section_another_version_does(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    pro = book.entry(Provider.GOOGLE, "gemini-3.1-pro-preview", None)
    assert isinstance(pro, TokenTierPrice) and pro.long is not None
    rates = [pro.input, pro.long.input, pro.output, pro.long.output, pro.cached_input, pro.long.cached_input]
    section = "Gemini 3.1 Pro Preview gemini-3.1-pro-preview and gemini-3.1-pro-preview-customtools Try it "
    section += "Input price " + " ".join(f"${rate:g}" for rate in rates)
    rows = _vendor_rows(Provider.GOOGLE, book)
    assert (
        match_model([section], Provider.GOOGLE, "gemini-3.1-pro-preview", pro, rows).status
        is CheckStatus.CONFIRMED
    )
    opus = book.entry(Provider.ANTHROPIC, "claude-opus-5", None)
    assert isinstance(opus, TokenTierPrice)
    figures = " ".join(
        f"${rate:g}" for rate in (opus.input, opus.output, opus.cache_write_5m, opus.cache_write_1h)
    )
    versions = f"claude-opus-5 {figures} claude-opus-5-5 ${opus.cache_read:g}"
    check = match_model(
        [versions], Provider.ANTHROPIC, "claude-opus-5", opus, _vendor_rows(Provider.ANTHROPIC, book)
    )
    assert check.status is CheckStatus.CHANGED, "claude-opus-5-5 is another model"


def test_two_equal_rates_need_the_figure_twice() -> None:
    entry = TokenTierPrice(input=1.0, output=5.0, cache_read=5.0)
    once = "claude-test-1 $1 $5"
    check = match_model([once], Provider.ANTHROPIC, "claude-test-1", entry)
    assert check.status is CheckStatus.CHANGED and check.missing == ["cache_read 5"]
    assert (
        match_model([once + " $5"], Provider.ANTHROPIC, "claude-test-1", entry).status
        is CheckStatus.CONFIRMED
    )


def test_a_figure_the_pair_took_never_answers_a_rate_listed_apart(tmp_path: Path) -> None:
    """grok-4.20's output and long-context input are both 2.5: the row's one $2.5 is the output's."""
    _, book = defaults(paths_in(tmp_path))
    grok = book.entry(Provider.XAI, "grok-4.20-0309-reasoning", None)
    assert isinstance(grok, TokenTierPrice) and grok.long is not None and grok.long.input == grok.output
    page = f"grok-4.20-0309-reasoning ${grok.input:g} ${grok.output:g} grok-4.6 $2 $6"
    check = match_model([page], Provider.XAI, "grok-4.20-0309-reasoning", grok)
    assert check.status is CheckStatus.CONFIRMED and f"long input {grok.long.input:g}" in check.unchecked


def test_two_rows_of_one_model_never_pool_their_figures(tmp_path: Path) -> None:
    """Its standard row and its batch row (under its id) are two rows: neither alone holds the changed price."""
    _, book = defaults(paths_in(tmp_path))
    opus = book.entry(Provider.ANTHROPIC, "claude-opus-5", None)
    assert isinstance(opus, TokenTierPrice)
    standard = [opus.input + 1, opus.output, opus.cache_write_5m, opus.cache_write_1h]
    page = (
        "Claude Opus 5 "
        + " ".join(f"${r:g}" for r in standard)
        + f" claude-opus-5 ${opus.input:g} ${opus.cache_read:g}"
    )
    check = match_model(
        [page], Provider.ANTHROPIC, "claude-opus-5", opus, _vendor_rows(Provider.ANTHROPIC, book)
    )
    assert check.status is CheckStatus.CHANGED, "the id after an amount starts the model's next row"


def test_the_markdown_twin_of_a_page_is_read_beside_it() -> None:
    pages = {
        "https://vendor.example/prices": "<html><script>app()</script></html>",
        "https://vendor.example/prices.md": "| m-1 | $2.00, prompts <= 200k tokens $4.00, prompts > 200k |",
    }
    with mock.patch("ai_cost.prices_check.fetch", side_effect=lambda url, timeout=15: pages[url]):
        shell, twin = fetch_variants("https://vendor.example/prices")
    assert shell.strip() == "" and "$4.00, prompts > 200k" in twin, "a twin's <= … > is prose, not a tag"

    def no_twin(url: str, timeout: int = 15) -> str:
        if url.endswith(".md"):
            raise urllib.error.HTTPError(url, 404, "not found", None, None)  # type: ignore[arg-type]
        return "<p>m-1 $2</p>"

    with mock.patch("ai_cost.prices_check.fetch", side_effect=lambda url, timeout=15: pages[url]):
        only = fetch_variants("https://vendor.example/prices.md")
    assert (
        len(only) == 1 and "$4.00, prompts > 200k" in only[0]
    ), "a markdown source is read as markdown, once"
    with mock.patch("ai_cost.prices_check.fetch", side_effect=no_twin):
        assert fetch_variants("https://vendor.example/prices") == [" m-1 $2 "]
    with mock.patch(
        "ai_cost.prices_check.fetch", side_effect=lambda url, timeout=15: "<html><b>m-1</b></html>"
    ):
        assert (
            fetch_variants("https://vendor.example/p")[1] == " m-1 "
        ), "an HTML answer to .md is read as a page"


def test_a_row_of_another_service_tier_never_confirms_the_standard_price(tmp_path: Path) -> None:
    """The shapes of the vendors' markdown pages (2026-11-14): a price that halved or doubled must not come back
    confirmed because a batch table or a long-prompt row happens to carry the stale figure."""
    _, book = defaults(paths_in(tmp_path))
    openai = (
        "### Standard pricing data | gpt-6-sol | $2.00 | $10.00 | $0.20 | | gpt-6-luna | $0.10 | $0.50 | $0.01 | "
        "### Batch pricing data #### Batch | gpt-6-sol | $1.00 | $5.00 | $0.10 | #### Flex | gpt-6-sol | $1.00 | $5.00 "
        "| $0.10 | ### Fast pricing data | gpt-6-sol | $4.00 | $20.00 | $0.40 |"
    )
    sol, rows = book.entry(Provider.OPENAI, "gpt-6-sol", None), _vendor_rows(Provider.OPENAI, book)
    assert isinstance(sol, TokenTierPrice)
    assert match_model([openai], Provider.OPENAI, "gpt-6-sol", sol, rows).status is CheckStatus.CONFIRMED
    for factor in (0.5, 2):
        stale = dataclasses.replace(
            sol, input=sol.input * factor, output=sol.output * factor, cached_input=sol.cached_input * factor
        )
        check = match_model([openai], Provider.OPENAI, "gpt-6-sol", stale, rows)
        assert (
            check.status is CheckStatus.CHANGED
        ), f"x{factor}: the batch / fast table confirmed a stale price"
    xai = (
        "| grok-4.7 (< 200k prompt tokens) | 500k | $2.00 | $0.50 | $6.00 | "
        "| grok-4.7 (≥ 200k prompt tokens) | 500k | $4.00 | $1.00 | $12.00 | | grok-4.6 (< 200k prompt tokens) |"
    )
    grok, rows = book.entry(Provider.XAI, "grok-4.7", None), _vendor_rows(Provider.XAI, book)
    assert isinstance(grok, TokenTierPrice)
    assert match_model([xai], Provider.XAI, "grok-4.7", grok, rows).status is CheckStatus.CONFIRMED
    doubled = dataclasses.replace(grok, input=4.0, output=12.0)
    assert match_model([xai], Provider.XAI, "grok-4.7", doubled, rows).status is CheckStatus.CHANGED


def test_a_batch_tab_of_the_models_own_section_ends_its_standard_row(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    google = (
        '## Gemini 4 Hydrogen {% id="gemini-4-hydrogen" %} {% tab title="Standard" %} * Input price * $1.50 --- * '
        'Output price * $7.50 --- * Context caching price * $0.075 {% /tab %} {% tab title="Batch" %} * Input price '
        "* $0.75 --- * Output price * $3.75 --- * Context caching price * $0.0375"
    )
    hydrogen, rows = book.entry(Provider.GOOGLE, "gemini-4-hydrogen", None), _vendor_rows(
        Provider.GOOGLE, book
    )
    assert isinstance(hydrogen, TokenTierPrice)
    assert (
        match_model([google], Provider.GOOGLE, "gemini-4-hydrogen", hydrogen, rows).status
        is CheckStatus.CONFIRMED
    )
    halved = dataclasses.replace(hydrogen, input=0.75, output=3.75, cached_input=0.0375)
    check = match_model([google], Provider.GOOGLE, "gemini-4-hydrogen", halved, rows)
    assert (
        check.status is CheckStatus.CHANGED
    ), "the Batch tab of the model's own section ends its standard row"


def test_the_markdown_twin_decides_when_it_prices_the_model(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    sol, rows = book.entry(Provider.OPENAI, "gpt-6-sol", None), _vendor_rows(Provider.OPENAI, book)
    assert isinstance(sol, TokenTierPrice)
    page = "Batch gpt-6-sol $1.00 $5.00 $0.10 Standard gpt-6-sol $2.00 $10.00 $0.20"  # a page's text has no markers
    twin = "### Standard pricing data | gpt-6-sol | $2.00 | $10.00 | $0.20 |"
    halved = dataclasses.replace(sol, input=1.0, output=5.0, cached_input=0.1)
    assert match_model([page, twin], Provider.OPENAI, "gpt-6-sol", halved, rows).status is CheckStatus.CHANGED
    table = "Standard gpt-6-sol $2.00 $10.00 $0.20 Batch gpt-6-sol $1.00 $5.00 $0.10"
    prose = "| Model | Notes | | gpt-6-sol | see the table | " + "| --- " * 200 + "| $2.00 |"
    for twin_without_a_row in ("no model here", prose):
        check = match_model([table, twin_without_a_row], Provider.OPENAI, "gpt-6-sol", sol, rows)
        assert (
            check.status is CheckStatus.CONFIRMED
        ), "a twin without a row of the model leaves the page to decide"
    batch_only = "### Batch pricing data | gpt-6-sol | $1.00 | $5.00 | $0.10 |"
    check = match_model([page, batch_only], Provider.OPENAI, "gpt-6-sol", halved, rows)
    assert (
        check.status is CheckStatus.NOT_FOUND
    ), "a twin that prices the model only in another tier still decides"


def test_prose_before_a_models_table_does_not_end_its_row(tmp_path: Path) -> None:
    """Google's page (2026-11-14): the family name in a sentence, another model as a link, a deprecation notice."""
    _, book = defaults(paths_in(tmp_path))
    rows = _vendor_rows(Provider.GOOGLE, book)
    argon = book.entry(Provider.GOOGLE, "gemini-4-argon", None)
    assert isinstance(argon, TokenTierPrice)
    section = (
        '## Gemini 4 Argon {% id="gemini-4-argon" %} Our efficient Gemini 4 frontier reasoning model. It delivers '
        "Gemini 4 intelligence compared to [Gemini 4 Carbon](/docs/pricing#gemini-4-carbon) across complex tasks. "
        '{% tab title="Standard" %} * Input price * $2.00 through November 30, 2026. $4.00 starting December 1, 2026. '
        "--- * Output price * $10.00 through November 30. $20.00 starting December 1. --- * Context caching price * "
        "$0.10 through November 30. $0.20 starting December 1."
    )
    assert (
        match_model([section], Provider.GOOGLE, "gemini-4-argon", argon, rows).status is CheckStatus.CONFIRMED
    )
    flash = TokenTierPrice(input=0.3, output=2.5, cached_input=0.03)
    raw = (
        '## Gemini 2.5 Flash {% id="gemini-2.5-flash" %}\n{% callout type="caution" %} Requests to `gemini-2.5-flash` '
        "will route to [Gemini 3.5 Flash-Lite (`gemini-3.5-flash-lite`)](/docs/models/gemini-3.5-flash-lite).\n"
        '{% /callout %}\n{% tab title="Standard" %} * Input price * $0.30 --- * Output price * $2.50 --- * Context '
        "caching price * $0.03"
    )
    check = match_model([twin_text(raw)], Provider.GOOGLE, "gemini-2.5-flash", flash, rows)
    assert check.status is CheckStatus.CONFIRMED, "a notice names the replacing model before the table"
    after = "| gemini-4-argon | $2.00 | $10.00 | gemini-4-carbon | $0.10 |"
    check = match_model([after], Provider.GOOGLE, "gemini-4-argon", argon, rows)
    assert (
        check.status is CheckStatus.CHANGED
    ), "(guard) after an amount another model's name still ends the row"


def test_a_models_own_long_prompt_row_belongs_to_its_row_where_the_vendor_lists_it_there(
    tmp_path: Path,
) -> None:
    _, book = defaults(paths_in(tmp_path))
    haiku, rows = book.entry(Provider.ANTHROPIC, "claude-haiku-5-5", None), _vendor_rows(
        Provider.ANTHROPIC, book
    )
    assert isinstance(haiku, TokenTierPrice) and haiku.long is not None
    page = (
        "| Claude Haiku 5.5 (for prompts up to 100,000 tokens) | $0.10 / MTok | $0.125 / MTok | $0.20 / MTok | $0.01 "
        "/ MTok | $0.50 / MTok | | Claude Haiku 5.5 (for prompts over 100,000 tokens) | $0.50 / MTok | $0.625 / MTok "
        "| $1 / MTok | $0.05 / MTok | $2.50 / MTok | | Claude Haiku 4.5 | $1 / MTok |"
    )
    assert (
        match_model([page], Provider.ANTHROPIC, "claude-haiku-5-5", haiku, rows).status
        is CheckStatus.CONFIRMED
    )
    moved = page.replace("$2.50 / MTok", "$3 / MTok")
    check = match_model([moved], Provider.ANTHROPIC, "claude-haiku-5-5", haiku, rows)
    assert check.status is CheckStatus.CHANGED and check.missing == ["long output 2.5"]


def test_a_table_further_from_the_name_than_the_old_span_is_read(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    hydrogen, rows = book.entry(Provider.GOOGLE, "gemini-4-hydrogen", None), _vendor_rows(
        Provider.GOOGLE, book
    )
    assert hydrogen is not None
    page = "gemini-4-hydrogen " + "word " * 140 + "$1.50 $7.50 $0.075"  # 700 characters of description first
    assert (
        match_model([page], Provider.GOOGLE, "gemini-4-hydrogen", hydrogen, rows).status
        is CheckStatus.CONFIRMED
    )
    far = "gemini-4-hydrogen " + "word " * 200 + "$1.50 $7.50 $0.075"
    assert (
        match_model([far], Provider.GOOGLE, "gemini-4-hydrogen", hydrogen, rows).status
        is CheckStatus.NOT_FOUND
    )


def test_the_first_row_with_amounts_decides_and_a_later_table_cannot_confirm(tmp_path: Path) -> None:
    """Alibaba's page shape (2026-11-14): International first, then the same model's US row at other rates."""
    _, book = defaults(paths_in(tmp_path))
    rows = vendor_rows(book, Provider.ALIBABA)
    qwen = book.entry(Provider.ALIBABA, "qwen3.7-max", None)
    assert isinstance(qwen, TokenTierPrice)
    page = (
        "| qwen3.7-max > Currently equivalent to qwen3.7-max-2026-05-20 | International | 0<Token≤1M | $2.5 | $7.5 | "
        "| qwen3.7-max-2026-06-08 | International | $2.5 | $7.5 | "
        "| qwen3.7-max > Currently equivalent to qwen3.7-max-2026-05-20 | US | 0<Token≤1M | $2.5 | $7.5 |"
    )
    assert match_model([page], Provider.ALIBABA, "qwen3.7-max", qwen, rows).status is CheckStatus.CONFIRMED
    moved = page.replace(
        "| International | 0<Token≤1M | $2.5 | $7.5 |", "| International | 0<Token≤1M | $3.0 | $9.0 |"
    )
    check = match_model([moved], Provider.ALIBABA, "qwen3.7-max", qwen, rows)
    assert check.status is CheckStatus.CHANGED, "the US row and the dated snapshot's row still show 2.5 / 7.5"
    assert check.seen == [3.0, 9.0], "the model's own dated snapshot in its cell does not end the row"


def test_the_id_decides_before_the_display_name(tmp_path: Path) -> None:
    """Google's section shape: the heading (the display name) reaches only the first figure; the id's row is whole."""
    _, book = defaults(paths_in(tmp_path))
    rows = vendor_rows(book, Provider.GOOGLE)
    hydrogen = book.entry(Provider.GOOGLE, "gemini-4-hydrogen", None)
    assert isinstance(hydrogen, TokenTierPrice)
    section = (
        "## Gemini 4 Hydrogen "
        + "about the model " * 52
        + "[`gemini-4-hydrogen`](/docs/models/gemini-4-hydrogen) "
        '{% tab title="Standard" %} * Input price * $1.50 --- * Output price * $7.50 --- * Context caching * $0.075'
    )
    check = match_model([section], Provider.GOOGLE, "gemini-4-hydrogen", hydrogen, rows)
    assert check.status is CheckStatus.CONFIRMED and check.seen == [1.5, 7.5, 0.075]


def test_an_unpriced_models_id_before_the_first_amount_ends_the_row(tmp_path: Path) -> None:
    _, book = defaults(paths_in(tmp_path))
    rows = vendor_rows(book, Provider.GOOGLE)
    flash = TokenTierPrice(input=0.3, output=2.5, cached_input=0.03)
    neighbour = "gemini-2.5-flash gemini-9-neon $0.30 $2.50 $0.03 gemini-2.5-flash-preview-tts $0.50 $10.00"
    check = match_model([neighbour], Provider.GOOGLE, "gemini-2.5-flash", flash, rows)
    assert (
        check.status is CheckStatus.NOT_FOUND
    ), "gemini-9-neon has no row, and it is a model: the figures are its"
    prose = "gemini-2.5-flash, our Gemini 2 workhorse — $0.30 $2.50 $0.03"
    assert (
        match_model([prose], Provider.GOOGLE, "gemini-2.5-flash", flash, rows).status is CheckStatus.CONFIRMED
    )
