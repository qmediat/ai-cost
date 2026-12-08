"""``ai-cost --instance DIR …``: the engine through the command, the same JSON, the commands that refuse an instance."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest import mock

from .. import api, cli
from ..timeutil import iso
from .engine_fixtures import doctor_on, log_line
from .fixtures import BASE, run_cli

AT = iso(BASE + timedelta(minutes=10))


def _instance(tmp: Path, *argv: str) -> tuple[int, str, str]:
    return run_cli(["--instance", str(tmp / "app"), *argv])


def _users_files(tmp: Path) -> dict[str, str]:
    """The machine user's own files, under ``tmp``: the developer's config and prices never decide a test."""
    return {
        "AI_COST_USAGE_LOG": str(tmp / "user.jsonl"),
        "AI_COST_CONFIG_DIR": str(tmp / "cfg"),
        "AI_COST_CONFIG": str(tmp / "cfg" / "config.json"),
        "AI_COST_PRICES": str(tmp / "cfg" / "prices.json"),
        "AI_COST_STATE_DIR": str(tmp / "state"),
    }


def _log(tmp: Path, *extra: str) -> tuple[int, str, str]:
    return _instance(
        tmp, "log", "--provider", "openai", "--model", "gpt-6-sol", "--input", "1000", "--at", AT, *extra
    )


def test_instance_init_twice_changes_nothing(tmp_path: Path) -> None:
    code, out, _ = run_cli(["instance", "init", str(tmp_path / "app")])
    config = (tmp_path / "app" / "config.json").read_text("utf-8")
    (tmp_path / "app" / "config.json").write_text(
        config.replace('"subscriptions": []', '"subscriptions": [ ]')
    )
    again, out_again, _ = run_cli(["--instance", str(tmp_path / "app"), "instance", "init"])
    assert code == again == 0 and "(written)" in out and "(kept)" in out_again, out_again
    assert '"subscriptions": [ ]' in (tmp_path / "app" / "config.json").read_text(
        "utf-8"
    ), "an edited config stays"
    assert (tmp_path / "app" / "usage").is_dir() and (tmp_path / "app" / "state").is_dir()


def test_log_writes_the_months_segment_with_labels(tmp_path: Path) -> None:
    code, out, _ = _log(tmp_path, "--label", "tenant=acme", "--label", "feature=chat")
    segment = tmp_path / "app" / "usage" / "2026-09.jsonl"
    assert code == 0 and json.loads(out)["labels"] == {"tenant": "acme", "feature": "chat"}
    assert json.loads(segment.read_text("utf-8")) == json.loads(out)


def test_price_of_an_unpriced_model_exits_5(tmp_path: Path) -> None:
    code, out, _ = _instance(
        tmp_path, "price", "--provider", "openai", "--model", "gpt-nowhere", "--input", "5"
    )
    assert code == 5 and out.startswith("no price"), out


def test_monitor_keeps_its_history_in_the_instance(tmp_path: Path) -> None:
    _log(tmp_path)
    code, _, _ = _instance(tmp_path, "monitor", "--hours", "1", "--append")
    assert code == 0 and (tmp_path / "app" / "state" / "history.jsonl").is_file()


def _log_argv() -> list[str]:
    return ["log", "--provider", "openai", "--model", "gpt-6-sol", "--input", "1000", "--at", AT]


def test_an_empty_instance_option_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    for variable in (str(tmp_path / "other"), None):
        with mock.patch.dict(os.environ, _users_files(tmp_path)):
            os.environ.pop(cli.INSTANCE_ENV, None)
            if variable is not None:
                os.environ[cli.INSTANCE_ENV] = variable
            code, _, err = run_cli(["--instance", "", *_log_argv()])
        assert code == 2 and "--instance: name a directory" in err, err
        assert not (tmp_path / "user.jsonl").exists() and not (tmp_path / "other").exists()


def test_log_refuses_a_segment_that_links_out_of_the_instance(tmp_path: Path) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text("kept\n", "utf-8")
    (tmp_path / "app" / "usage").mkdir(parents=True)
    (tmp_path / "app" / "usage" / "2026-09.jsonl").symlink_to(outside)
    code, _, err = _log(tmp_path)
    assert code != 0 and "log: cannot write" in err and "leads outside the instance" in err, err
    assert outside.read_text("utf-8") == "kept\n"


def test_monitor_on_an_instance_skips_an_unpriced_model_as_the_report_does(tmp_path: Path) -> None:
    _instance(tmp_path, "instance", "init")
    segment = tmp_path / "app" / "usage" / "2026-09.jsonl"
    segment.write_text(log_line(BASE + timedelta(minutes=10), model="no-such-model") + "\n", "utf-8")
    window = ["--since", iso(BASE), "--until", iso(BASE + timedelta(hours=1))]
    code, out, err = _instance(tmp_path, "monitor", *window)
    assert code == 0 and json.loads(out)["api_usd"] == 0, err


@contextmanager
def _working_in(folder: Path) -> Iterator[None]:
    """The command run with ``folder`` as its working directory."""
    here = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(here)


def test_instance_init_with_a_relative_directory_beside_the_option(tmp_path: Path) -> None:
    with _working_in(tmp_path):
        code, out, err = run_cli(["--instance", "./app", "instance", "init", "app"])
    assert code == 0 and (tmp_path / "app" / "config.json").is_file(), err + out


def test_dot_names_the_working_directory_in_every_spelling_of_the_command(tmp_path: Path) -> None:
    for folder in ("by-option", "by-variable", "by-init"):
        (tmp_path / folder).mkdir()
    with mock.patch.dict(os.environ, _users_files(tmp_path)):
        os.environ.pop(cli.INSTANCE_ENV, None)
        with _working_in(tmp_path / "by-option"):
            by_option, _, err = run_cli(["--instance", ".", *_log_argv()])
        with _working_in(tmp_path / "by-init"):
            by_init, _, _ = run_cli(["instance", "init", "."])
        os.environ[cli.INSTANCE_ENV] = "."
        with _working_in(tmp_path / "by-variable"):
            by_variable, out, _ = run_cli(
                ["report", "--since", iso(BASE), "--until", iso(BASE + timedelta(hours=1))]
            )
    assert by_option == by_init == by_variable == 0, err + out
    assert (tmp_path / "by-option" / "usage" / "2026-09.jsonl").is_file()
    assert (tmp_path / "by-init" / "config.json").is_file()
    assert not (tmp_path / "user.jsonl").exists(), "the machine's log is never the instance"


def test_a_blank_name_is_refused_and_a_home_name_is_expanded(tmp_path: Path) -> None:
    for argv in (
        ["--instance", " ", *_log_argv()],
        ["instance", "init", ""],
        ["--outside-log", "", "--instance", str(tmp_path / "app"), "doctor"],
    ):
        code, _, err = run_cli(argv)
        assert code == 2 and "name " in err, (argv, err)
    with mock.patch.dict(os.environ, {cli.INSTANCE_ENV: " "}):
        code, _, err = run_cli(_log_argv())
    assert code == 2 and cli.INSTANCE_ENV in err, err
    with mock.patch.dict(os.environ, {"HOME": str(tmp_path)}):
        code, _, err = run_cli(["--instance", "~/home-app", *_log_argv()])
    assert code == 0 and (tmp_path / "home-app" / "usage" / "2026-09.jsonl").is_file(), err


def test_an_instance_takes_no_window_time_without_its_zone(tmp_path: Path) -> None:
    for command in ("report", "monitor"):
        code, _, err = _instance(tmp_path, command, "--since", "2026-01-01T00:00:00")
        assert code == 2 and "--since '2026-01-01T00:00:00': give the zone" in err, (command, err)
    code, _, err = _instance(tmp_path, "report", "--since", iso(BASE), "--until", "2026-09-21")
    assert code == 2 and "--until" in err, err


def test_the_instance_doctor_names_an_outside_segment_as_a_problem_and_never_reads_its_target(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text(log_line(BASE) + "\n", "utf-8")
    run_cli(["instance", "init", str(tmp_path / "app")])
    (tmp_path / "app" / "usage" / "2026-09.jsonl").symlink_to(outside)
    with doctor_on():
        code, out, _ = _instance(tmp_path, "doctor")
    segment = tmp_path / "app" / "usage" / "2026-09.jsonl"
    assert code == 1 and f"!!  {segment}: a link that leads outside the instance, not read" in out, out
    assert f"usage log {segment}" not in out and str(outside) not in out, out


def test_instance_init_keeps_a_config_that_appears_after_the_check(tmp_path: Path) -> None:
    from .. import ops

    config = tmp_path / "app" / "config.json"
    config.parent.mkdir()
    config.write_text('{"mine": true}\n', "utf-8")
    lines: list[str] = []
    with mock.patch.object(Path, "exists", return_value=False):  # a check that would say "absent"
        code = ops.init_instance(api.Instance(tmp_path / "app"), lines.append)
    assert code == 0 and config.read_text("utf-8") == '{"mine": true}\n' and "(kept)" in lines[0], lines
