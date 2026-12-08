"""``ai-cost collect HOST:PATH … --into DIR``: remote instances' segments pulled over a fake ssh into one file each.

The fake ssh records its argv as one JSON line and runs the remote command with the local ``sh`` in a directory that
stands for the remote home; the host ``down`` fails as an unreachable one does.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from ..collect import Outcome, Ssh, Target, pull
from .fixtures import run_cli

FAKE_SSH = """#!{python}
import json, os, subprocess, sys
with open(os.environ["FAKE_SSH_LOG"], "a") as log:
    log.write(json.dumps(sys.argv) + "\\n")
if sys.argv[-2] == "down":
    sys.stderr.write("ssh: connect to host down port 22: Connection refused\\nsecond line\\n")
    sys.exit(255)
env = dict(os.environ, PATH=os.environ.get("FAKE_SSH_REMOTE_PATH", os.environ["PATH"]))
sys.exit(subprocess.run(sys.argv[-1], shell=True, cwd=os.environ["FAKE_SSH_HOME"], env=env).returncode)
"""


@contextmanager
def fake_ssh(tmp: Path, name: str = "ssh") -> Iterator[Path]:
    """A fake ``name`` first on PATH, the remote home ``tmp/remote``; yields the argv log."""
    bin_dir, home, log = tmp / "bin", tmp / "remote", tmp / "ssh-argv.jsonl"
    bin_dir.mkdir()
    home.mkdir(exist_ok=True)
    program = bin_dir / name
    program.write_text(FAKE_SSH.format(python=sys.executable))
    program.chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", "FAKE_SSH_LOG": str(log)}
    with mock.patch.dict(os.environ, {**env, "FAKE_SSH_HOME": str(home)}):
        os.environ.pop("AI_COST_SSH", None)
        yield log


def _segments(tmp: Path, root: str, files: dict[str, str]) -> None:
    usage = tmp / "remote" / root / "usage"
    usage.mkdir(parents=True)
    for name, text in files.items():
        (usage / name).write_text(text)


def _pulled(tmp: Path, host: str, path: str) -> str:
    return (tmp / "into" / Target(host, path).file_name).read_text()


def _collect(tmp: Path, *argv: str) -> tuple[int, str, str]:
    return run_cli(["collect", "--into", str(tmp / "into"), *argv])


def test_a_pull_writes_the_segments_concatenated_in_name_order(tmp_path: Path) -> None:
    month_named = {
        "2026-10.jsonl": "b\n",
        "2025-12.jsonl": "a\n",
        "2026-13.jsonl": "x\n",
        "2026-00.jsonl": "x\n",
    }
    _segments(tmp_path, "app", {**month_named, "notes.jsonl": "x\n", "2026-11.jsonl.tmp": "x\n"})
    with fake_ssh(tmp_path):
        code, out, _ = _collect(tmp_path, "box:app")
    assert code == 0 and _pulled(tmp_path, "box", "app") == "a\nb\n"
    assert out.count("\n") == 1 and ": 2 lines (4 bytes)" in out


def test_two_instances_on_one_host_give_two_files(tmp_path: Path) -> None:
    _segments(tmp_path, "one", {"2026-11.jsonl": "1\n"})
    _segments(tmp_path, "two", {"2026-11.jsonl": "2\n"})
    with fake_ssh(tmp_path):
        code, _, _ = _collect(tmp_path, "box:one", "box:two")
    assert code == 0 and len(list((tmp_path / "into").iterdir())) == 2
    assert (_pulled(tmp_path, "box", "one"), _pulled(tmp_path, "box", "two")) == ("1\n", "2\n")


def test_a_failed_host_keeps_its_file_and_the_others_are_pulled(tmp_path: Path) -> None:
    _segments(tmp_path, "app", {"2026-11.jsonl": "new\n"})
    (tmp_path / "into").mkdir()
    (tmp_path / "into" / Target("down", "app").file_name).write_text("old\n")
    with fake_ssh(tmp_path):
        code, out, _ = _collect(tmp_path, "down:app", "box:app")
    assert (
        code == 1
        and _pulled(tmp_path, "down", "app") == "old\n"
        and _pulled(tmp_path, "box", "app") == "new\n"
    )
    assert "ssh exit 255): ssh: connect to host down port 22: Connection refused —" in out
    assert "second line" not in out and out.splitlines()[-1] == "1 of 2 pulls failed"


def test_a_missing_remote_directory_is_a_failed_pull(tmp_path: Path) -> None:
    with fake_ssh(tmp_path):
        code, out, _ = _collect(tmp_path, "box:nowhere")
    assert code == 1 and "ssh exit 3): no such directory or cannot enter: nowhere" in out
    assert not (tmp_path / "into" / Target("box", "nowhere").file_name).exists()


def test_a_pull_replaces_the_file_whole_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    _segments(tmp_path, "app", {"2026-11.jsonl": "new\n"})
    (tmp_path / "into").mkdir()
    final = tmp_path / "into" / Target("box", "app").file_name
    final.write_text("o\n")  # smaller than the pull: a pull never shrinks the file
    with fake_ssh(tmp_path):
        code, _, _ = _collect(tmp_path, "box:app")
    assert code == 0 and final.read_text() == "new\n" and os.listdir(tmp_path / "into") == [final.name]


def test_the_file_name_is_safe_and_distinct_per_host_and_path() -> None:
    name = Target("user@box", "/var/lib/my app").file_name
    assert re.fullmatch(r"user-box-var-lib-my-app-[0-9a-f]{16}\.jsonl", name), name
    assert Target("box", "/a/b").file_name != Target("box", "/a-b").file_name
    assert Target("..", "..").file_name.startswith("_-_-")


def test_a_segment_without_its_last_newline_is_not_glued_to_the_next(tmp_path: Path) -> None:
    _segments(tmp_path, "app", {"2026-10.jsonl": '{"a":1}', "2026-11.jsonl": '{"b":2}\n'})
    with fake_ssh(tmp_path):
        code, out, _ = _collect(tmp_path, "box:app")
    assert code == 0 and _pulled(tmp_path, "box", "app") == '{"a":1}\n{"b":2}\n' and ": 2 lines (" in out


def test_a_local_error_is_said_as_one_and_no_file_is_claimed_kept(tmp_path: Path) -> None:
    result = pull(
        Ssh("ssh", 15), Target("box", "app"), tmp_path / "missing"
    )  # fails before ssh: no directory
    assert (
        result.outcome is Outcome.LOCAL_ERROR and "FAILED (local error): FileNotFoundError" in result.line()
    )
    assert result.line().endswith("no file written")


def test_a_smaller_pull_is_refused_and_the_file_kept(tmp_path: Path) -> None:
    _segments(tmp_path, "app", {"2026-10.jsonl": "a\n", "2026-11.jsonl": "bb\n"})
    with fake_ssh(tmp_path):
        assert _collect(tmp_path, "box:app")[0] == 0
        (tmp_path / "remote" / "app" / "usage" / "2026-10.jsonl").unlink()
        code, out, _ = _collect(tmp_path, "box:app")
    file = tmp_path / "into" / Target("box", "app").file_name
    assert code == 1 and file.read_text() == "a\nbb\n" and os.listdir(tmp_path / "into") == [file.name]
    assert (
        f"FAILED (smaller pull): pulled 1 lines (3 bytes) where {file} holds 2 lines (5 bytes) — kept" in out
    )
    assert f"delete {file} to accept a smaller pull" in out and out.splitlines()[-1] == "1 of 1 pulls failed"


def test_an_equal_or_larger_pull_replaces_the_file(tmp_path: Path) -> None:
    _segments(tmp_path, "app", {"2026-11.jsonl": "a\n"})
    with fake_ssh(tmp_path):
        assert _collect(tmp_path, "box:app")[0] == 0
        equal, _, _ = _collect(tmp_path, "box:app")
        (tmp_path / "remote" / "app" / "usage" / "2026-11.jsonl").write_text("a\nb\n")
        larger, _, _ = _collect(tmp_path, "box:app")
    assert (equal, larger) == (0, 0) and _pulled(tmp_path, "box", "app") == "a\nb\n"


def test_an_empty_pull_over_an_empty_file_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "remote" / "app").mkdir(parents=True)
    with fake_ssh(tmp_path):
        first, _, _ = _collect(tmp_path, "box:app")
        again, out, _ = _collect(tmp_path, "box:app")
    assert (first, again) == (0, 0) and _pulled(tmp_path, "box", "app") == "" and ": 0 lines (0 bytes)" in out
