"""``scripts/gate.py`` runs the parts asked of it, keeps going past a red, and writes its receipt.

The gate is the one apps gate: CI's ``static`` job runs its ``static`` part, the ``tests`` job its
``rails``, ``bundles`` and ``quality`` parts, and ``make gate`` all four. These tests drive the same script,
unmodified, from a copy in a seeded git repository whose parts are planted, so what it runs is
exactly what was seeded; none of them runs a real check or a real bundle suite.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import planted_envs as planted

pytestmark = pytest.mark.quick

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "scripts" / "gate.py"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _seeded(
    tmp_path: Path, *, check: str = "print('OK')\n", rail: str | None = None,
    lock: str | None = None,
) -> Path:
    """A committed repository holding the gate, the runners it calls, one planted static check,
    one planted ``.github/tests`` test, one planted bundle and, given *lock*, a ``core.lock``."""
    root = tmp_path / "tree"
    (root / "scripts").mkdir(parents=True)
    (root / ".github" / "scripts").mkdir(parents=True)
    (root / ".github" / "tests").mkdir(parents=True)
    shutil.copy2(GATE, root / "scripts" / "gate.py")
    shutil.copy2(ROOT / "scripts" / "test_bundles.py", root / "scripts" / "test_bundles.py")
    shutil.copy2(ROOT / "scripts" / "core_lock.py", root / "scripts" / "core_lock.py")
    shutil.copy2(ROOT / "scripts" / "bundle_lock.py", root / "scripts" / "bundle_lock.py")
    shutil.copy2(ROOT / ".github" / "scripts" / "run_checks.py", root / ".github" / "scripts")
    (root / ".github" / "scripts" / "check_planted.py").write_text(check, encoding="utf-8")
    (root / ".github" / "tests" / "test_planted.py").write_text(
        rail or "def test_planted():\n    assert True\n", encoding="utf-8"
    )
    for name in ("first-app", "second-app"):
        app = root / name
        app.mkdir()
        (app / "app.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        (app / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    if lock is not None:
        (root / "core.lock").write_text(lock, encoding="utf-8", newline="")
    # The bundles part builds each bundle's environment from a lock: a planted one, against an
    # empty local index, with a stub core, so no part reaches the network.
    (root / ".gitignore").write_text(".bundle-venvs/\n.planted/\nout/\n__pycache__/\n", encoding="utf-8")
    planted.lock(root, planted.Index(root / ".planted" / "index"), root / ".planted" / "lock")
    planted.stub_core(root / ".planted" / "core")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(
        root, "-c", "user.name=Gate Test", "-c", "user.email=gate@example.com",
        "commit", "-q", "-m", "seed",
    )
    return root


def _gate(root: Path, *args: str, results: str = "out") -> subprocess.CompletedProcess:
    (core,) = (root / ".planted" / "core").glob("*.whl")
    return subprocess.run(
        [sys.executable, str(root / "scripts" / "gate.py"), "--results", str(root / results),
         *args],
        cwd=root,
        capture_output=True,
        text=True,
        env=planted.environ(root / ".planted" / "lock", str(core), root / ".bundle-venvs"),
    )


def _receipt(root: Path) -> dict:
    return json.loads((root / "out" / "receipt.json").read_text(encoding="utf-8"))


def _installed_vcs() -> dict:
    try:
        dist = importlib.metadata.distribution("personalclaw")
    except importlib.metadata.PackageNotFoundError:
        return {}
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    return direct.get("vcs_info") or {}


def _installed_core_commit() -> str | None:
    return _installed_vcs().get("commit_id")


def test_the_receipt_names_both_revisions_the_toolchain_and_the_parts(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "static")
    assert run.returncode == 0, run.stdout + run.stderr
    receipt = _receipt(root)
    assert receipt["apps"] == {"sha": _git(root, "rev-parse", "HEAD"), "dirty": False}
    assert receipt["core"]["version"] == importlib.metadata.version("personalclaw")
    assert receipt["core"]["commit"] == _installed_core_commit()
    toolchain = receipt["toolchain"]
    assert toolchain["python"] == ".".join(map(str, sys.version_info[:3]))
    assert {"uv", "node", "npm", "runner"} <= set(toolchain)
    assert [(p["part"], p["result"]) for p in receipt["parts"]] == [("static", "pass")]
    assert [r["row"] for r in receipt["static_checks"]] == ["planted"]
    assert receipt["verdict"] == "pass"


def test_an_uncommitted_change_is_named_in_the_receipt(tmp_path):
    root = _seeded(tmp_path)
    (root / "first-app" / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    assert _gate(root, "static").returncode == 0
    assert _receipt(root)["apps"]["dirty"] is True


def test_a_red_part_reds_the_gate_and_the_next_part_still_runs(tmp_path):
    root = _seeded(tmp_path, check="import sys\nprint('planted defect')\nsys.exit(1)\n")
    run = _gate(root, "static", "rails")
    assert run.returncode == 1, run.stdout + run.stderr
    receipt = _receipt(root)
    assert [(p["part"], p["result"]) for p in receipt["parts"]] == [
        ("static", "FAIL"), ("rails", "pass"),
    ]
    assert receipt["verdict"] == "FAIL"
    assert "planted defect" in run.stdout


def test_a_red_rail_reds_the_gate(tmp_path):
    root = _seeded(tmp_path, rail="def test_planted():\n    assert False, 'planted'\n")
    run = _gate(root, "rails")
    assert run.returncode == 1
    assert [(p["part"], p["result"]) for p in _receipt(root)["parts"]] == [("rails", "FAIL")]


def test_the_rails_run_on_as_many_workers_as_jobs_and_the_receipt_says_how_many(tmp_path):
    """The rails are a fixed cost in every pull request's run, so they take the same --jobs as the
    bundles (CI's four), not a fixed two."""
    root = _seeded(tmp_path)
    run = _gate(root, "rails", "--jobs", "3")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "-m pytest .github/tests -n 3 -q" in run.stdout
    (rails,) = _receipt(root)["parts"]
    assert (rails["part"], rails["workers"]) == ("rails", 3)


def test_without_jobs_the_rails_take_the_runner_s_default(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "rails")
    assert run.returncode == 0, run.stdout + run.stderr
    spec = importlib.util.spec_from_file_location("_runner", ROOT / "scripts" / "test_bundles.py")
    runner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = runner
    spec.loader.exec_module(runner)
    workers = runner.default_jobs()
    assert f"-m pytest .github/tests -n {workers} -q" in run.stdout
    assert _receipt(root)["parts"][0]["workers"] == workers


def test_the_static_checks_run_as_many_at_once_as_jobs_and_the_receipt_says_how_many(tmp_path):
    """On a pull request that changes one bundle, the static job is the longest one, so its
    checks take the same --jobs as the bundles and the rails."""
    root = _seeded(tmp_path)
    run = _gate(root, "static", "--jobs", "3")
    assert run.returncode == 0, run.stdout + run.stderr
    assert ".github/scripts/run_checks.py --jobs 3 --report" in run.stdout
    (static,) = _receipt(root)["parts"]
    assert (static["part"], static["workers"]) == ("static", 3)


def test_with_no_part_named_the_gate_runs_all_four_in_order(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root)
    assert run.returncode == 0, run.stdout + run.stderr
    receipt = _receipt(root)
    assert [p["part"] for p in receipt["parts"]] == ["static", "rails", "bundles", "quality"]
    assert receipt["selection"] == {
        "bundles": ["first-app", "second-app"],
        "reason": "every app bundle that ships tests",
    }
    results = json.loads((root / "out" / "bundles" / "results.json").read_text())
    assert [(b["bundle"], b["returncode"]) for b in results["bundles"]] == [
        ("first-app", 0), ("second-app", 0),
    ]


# -- the quality part: the claims, judged from the bundle results this run wrote -------------------

def _claims_tested(root: Path, name: str, *, passes: bool = True) -> None:
    """Make *name* claim ``quality.tested``; with *passes* false, its one test fails."""
    app = root / name
    (app / "app.json").write_text(json.dumps({"name": name, "quality": {"tested": True}}),
                                  encoding="utf-8")
    if not passes:
        (app / "test_ok.py").write_text("def test_ok():\n    assert False, 'planted'\n",
                                        encoding="utf-8")


def _parts(root: Path) -> list[tuple[str, str]]:
    return [(p["part"], p["result"]) for p in _receipt(root)["parts"]]


def test_the_quality_part_fails_a_claim_whose_bundle_failed_even_after_a_red_bundles_part(
        tmp_path):
    root = _seeded(tmp_path)
    _claims_tested(root, "first-app", passes=False)
    run = _gate(root, "bundles", "quality")
    assert run.returncode == 1, run.stdout + run.stderr
    # A red bundle does not stop the quality part: its claim is still judged, and reported.
    assert _parts(root) == [("bundles", "FAIL"), ("quality", "FAIL")]
    assert "first-app" in run.stdout and 'records outcome "fail"' in run.stdout
    verdict = _gate(root, "--verdict", "quality")
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert "quality: FAIL" in verdict.stdout


def test_the_quality_part_passes_a_claim_its_bundle_backs(tmp_path):
    root = _seeded(tmp_path)
    _claims_tested(root, "first-app")
    run = _gate(root, "bundles", "quality")
    assert run.returncode == 0, run.stdout + run.stderr
    assert _parts(root) == [("bundles", "pass"), ("quality", "pass")]
    assert "every declared claim is backed" in run.stdout
    verdict = _gate(root, "--verdict", "quality")
    assert verdict.returncode == 0, verdict.stdout + verdict.stderr
    assert "quality: pass" in verdict.stdout


def test_the_quality_part_without_bundle_results_fails_and_names_what_is_missing(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "quality")
    assert run.returncode == 1, run.stdout + run.stderr
    assert _parts(root) == [("quality", "FAIL")]
    assert str(root / "out" / "bundles" / "results.json") in run.stderr
    assert "bundles quality" in run.stderr


def test_the_quality_part_never_judges_an_earlier_run_s_bundle_results(tmp_path):
    root = _seeded(tmp_path)
    _claims_tested(root, "first-app")
    assert _gate(root, "bundles").returncode == 0
    assert (root / "out" / "bundles" / "results.json").is_file()
    run = _gate(root, "quality")
    assert run.returncode == 1, run.stdout + run.stderr
    assert "results.json" in run.stderr


# -- --verdict PART: one part's result, read back from the receipt ---------------------------------

def _write_receipt(root: Path, parts: list[dict], commit: str = "a" * 40) -> Path:
    (root / "out").mkdir(exist_ok=True)
    receipt = root / "out" / "receipt.json"
    receipt.write_text(json.dumps({"core": {"commit": commit}, "parts": parts}), encoding="utf-8")
    return receipt


def _row(part: str, result: str, returncode: int) -> dict:
    return {"part": part, "result": result, "returncode": returncode, "seconds": 1.0}


@pytest.mark.parametrize(("result", "returncode"), [("pass", 0), ("FAIL", 1)])
def test_the_verdict_exits_with_the_receipt_s_row_and_leaves_the_folder_alone(
        tmp_path, result, returncode):
    root = _seeded(tmp_path)
    receipt = _write_receipt(root, [_row("bundles", "FAIL", 1), _row("quality", result, returncode)])
    run = _gate(root, "--verdict", "quality", "--core", "a" * 12)
    assert run.returncode == returncode, run.stdout + run.stderr
    assert f"quality: {result}" in run.stdout
    assert receipt.is_file(), "reading a verdict must not clear the results it reads"


def test_the_verdict_fails_when_the_receipt_has_no_row_for_the_part(tmp_path):
    root = _seeded(tmp_path)
    _write_receipt(root, [_row("rails", "pass", 0), _row("bundles", "pass", 0)])
    run = _gate(root, "--verdict", "quality")
    assert run.returncode == 1, run.stdout + run.stderr
    assert "no quality row" in run.stderr


def test_the_verdict_fails_when_there_is_no_receipt(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "--verdict", "quality")
    assert run.returncode == 1, run.stdout + run.stderr
    assert "no receipt" in run.stderr and str(root / "out" / "receipt.json") in run.stderr


def test_the_verdict_fails_for_a_receipt_of_another_core(tmp_path):
    root = _seeded(tmp_path)
    _write_receipt(root, [_row("quality", "pass", 0)], commit="b" * 40)
    run = _gate(root, "--verdict", "quality", "--core", "a" * 40)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "a" * 40 in run.stderr and "b" * 40 in run.stderr


def test_the_verdict_is_refused_beside_parts_to_run(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "bundles", "--verdict", "quality")
    assert run.returncode == 2
    assert "--verdict" in run.stderr


def test_bundles_named_on_the_command_line_are_the_selection(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "bundles", "--bundle", "second-app")
    assert run.returncode == 0, run.stdout + run.stderr
    assert _receipt(root)["selection"] == {
        "bundles": ["second-app"],
        "reason": "named on the command line",
    }
    assert "first-app" not in run.stdout


def test_a_core_other_than_the_one_named_is_refused_before_anything_runs(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "--core", "0" * 40)
    assert run.returncode == 2
    assert "core" in run.stderr and "0" * 40 in run.stderr
    assert not (root / "out" / "receipt.json").exists()


def test_the_core_named_is_accepted_when_it_is_the_one_installed(tmp_path):
    commit = _installed_core_commit()
    if not commit:
        pytest.skip("the installed core does not record the commit it was built from")
    root = _seeded(tmp_path)
    run = _gate(root, "static", "--core", commit[:12])
    assert run.returncode == 0, run.stdout + run.stderr
    assert _receipt(root)["core"]["commit"] == commit


def test_an_unknown_part_is_refused(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "everything")
    assert run.returncode == 2
    assert "everything" in run.stderr


# -- core.lock: the receipt records the lock beside the installed core -----------------------------

def test_the_receipt_records_the_lock_and_warns_that_another_core_is_installed(tmp_path):
    root = _seeded(tmp_path, lock="0" * 40 + "\n")
    run = _gate(root, "static")
    assert run.returncode == 0, run.stdout + run.stderr
    core = _receipt(root)["core"]
    assert core["lock"] == "0" * 40
    assert core["matches_lock"] is False
    assert core["requested"] == _installed_vcs().get("requested_revision")
    # A local run warns and goes on: work against an unpushed core stays possible.
    assert "warning" in run.stderr and "0" * 40 in run.stderr and "core.lock" in run.stderr


def test_the_receipt_says_so_when_the_installed_core_is_the_locked_one(tmp_path):
    commit = _installed_core_commit()
    if not commit:
        pytest.skip("the installed core does not record the commit it was built from")
    root = _seeded(tmp_path, lock=commit + "\n")
    run = _gate(root, "static")
    assert run.returncode == 0, run.stdout + run.stderr
    core = _receipt(root)["core"]
    assert (core["lock"], core["matches_lock"]) == (commit, True)
    assert "warning" not in run.stderr


@pytest.mark.parametrize("lock", [None, "main\n"], ids=["no core.lock", "a branch name"])
def test_a_missing_or_bad_lock_is_recorded_as_none_and_warned_about(tmp_path, lock):
    root = _seeded(tmp_path, lock=lock)
    run = _gate(root, "static")
    assert run.returncode == 0, run.stdout + run.stderr
    core = _receipt(root)["core"]
    assert (core["lock"], core["matches_lock"]) == (None, None)
    assert "warning" in run.stderr and "core.lock" in run.stderr


# -- one results folder, one run --------------------------------------------------------------

def test_a_second_run_in_the_same_results_folder_is_refused_and_names_results(tmp_path):
    import fcntl

    root = _seeded(tmp_path)
    (root / "out").mkdir()
    with open(root / "out" / ".gate.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run = _gate(root, "static")
    assert run.returncode == 2, run.stdout + run.stderr
    assert "--results" in run.stderr and str(root / "out") in run.stderr
    assert not (root / "out" / "receipt.json").exists()
    # Another folder is the way to run a second one, and the first folder is free again after.
    assert _gate(root, "static", results="elsewhere").returncode == 0
    assert _gate(root, "static").returncode == 0


def test_the_bundles_part_records_each_environment_and_the_jobs_it_ran_with(tmp_path):
    root = _seeded(tmp_path)
    run = _gate(root, "bundles", "--jobs", "2")
    assert run.returncode == 0, run.stdout + run.stderr
    receipt = _receipt(root)
    assert receipt["bundles"]["jobs"] == 2
    assert receipt["bundles"]["resolution"] == "locked"
    (environment,) = receipt["bundles"]["environments"]
    assert environment["action"] in {"built", "reused"}
    assert set(environment["inputs"]) >= {"core", "requirements", "python", "abi", "os", "arch",
                                          "uv", "index", "resolution"}
    assert (root / "out" / "bundles" / "environments" / f"{environment['key']}.json").is_file()


def test_changed_is_the_selection_the_receipt_records(tmp_path):
    root = _seeded(tmp_path)
    base = _git(root, "rev-parse", "HEAD")
    (root / "second-app" / "provider.py").write_text("X = 1\n", encoding="utf-8")
    run = _gate(root, "bundles", "--changed", base)
    assert run.returncode == 0, run.stdout + run.stderr
    selection = _receipt(root)["selection"]
    assert selection["bundles"] == ["second-app"], selection
    assert base in selection["reason"]



@pytest.mark.deep  # waits on the wall clock
def test_a_part_left_running_by_a_killed_gate_still_keeps_a_second_gate_out(tmp_path):
    import os
    import signal
    import time

    root = _seeded(tmp_path)
    marker, release = root / "started", root / "release"
    (root / "second-app" / "test_ok.py").write_text(
        "import pathlib, time\n\n"
        "def test_ok():\n"
        f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
        "    deadline = time.monotonic() + 30\n"
        f"    while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n", encoding="utf-8")
    (core,) = (root / ".planted" / "core").glob("*.whl")
    env = planted.environ(root / ".planted" / "lock", str(core), root / ".bundle-venvs")
    gate = subprocess.Popen([sys.executable, str(root / "scripts" / "gate.py"), "--results",
                             str(root / "out"), "bundles", "--bundle", "second-app"], cwd=root,
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists(), "the bundle never started"
    os.kill(gate.pid, signal.SIGKILL)
    gate.wait()
    try:
        run = _gate(root, "bundles", "--bundle", "first-app")
        assert run.returncode == 2, run.stdout + run.stderr
        assert "--results" in run.stderr
    finally:
        release.touch()


@pytest.mark.deep  # waits on the wall clock
def test_a_bundle_s_pytest_left_running_by_a_stopped_gate_and_runner_keeps_a_second_gate_out(
        tmp_path):
    # Ctrl-C: the gate kills its runner, but the runner's pytest finishes its own cleanup and
    # writes its JUnit into the folder, so it holds the folder's lock too.
    import os
    import signal
    import time

    root = _seeded(tmp_path)
    marker, release = root / "started", root / "release"
    (root / "second-app" / "test_ok.py").write_text(
        "import pathlib, time\n\n"
        "def test_ok():\n"
        f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
        "    deadline = time.monotonic() + 30\n"
        f"    while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n", encoding="utf-8")
    (core,) = (root / ".planted" / "core").glob("*.whl")
    env = planted.environ(root / ".planted" / "lock", str(core), root / ".bundle-venvs")
    gate = subprocess.Popen([sys.executable, str(root / "scripts" / "gate.py"), "--results",
                             str(root / "out"), "bundles", "--bundle", "second-app"], cwd=root,
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists(), "the bundle never started"
    runner = next(int(line.split()[1].rstrip(",")) for line in
                  (root / ".bundle-venvs" / ".runner.lock").read_text().splitlines())
    os.kill(gate.pid, signal.SIGKILL)
    os.kill(runner, signal.SIGKILL)
    gate.wait()
    try:
        run = _gate(root, "bundles", "--bundle", "first-app", results="out")
        assert run.returncode == 2, run.stdout + run.stderr
        assert "--results" in run.stderr
    finally:
        release.touch()


# -- the static and rails parts hold the results folder too, and Ctrl-C ----------------------------

def _waits(marker: Path, release: Path, indent: str = "") -> str:
    lines = [
        "import pathlib, time",
        f"pathlib.Path({str(marker)!r}).write_text('x')",
        "deadline = time.monotonic() + 30",
        f"while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline:",
        "    time.sleep(0.02)",
    ]
    return "".join(f"{indent}{line}\n" for line in lines)


def _until(path: Path, seconds: float = 60) -> None:
    import time

    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert path.exists(), f"{path.name} never appeared"


def _free_again(root: Path, *args: str, seconds: float = 60) -> subprocess.CompletedProcess:
    """A gate on the same folder, retried until the last of the stopped run has let it go."""
    import time

    deadline = time.monotonic() + seconds
    while True:
        run = _gate(root, *args)
        if run.returncode != 2 or time.monotonic() > deadline:
            return run
        time.sleep(0.2)


@pytest.mark.deep  # waits on the wall clock
@pytest.mark.parametrize("part", ["static", "rails"])
def test_a_static_or_rails_part_left_running_by_a_killed_gate_keeps_a_second_gate_out(
        tmp_path, part):
    # The static part writes static.json, which a later gate's receipt reads; the rails part runs
    # in the same folder's checkout. Either, outliving its gate, holds the folder.
    import os
    import signal

    marker, release = tmp_path / "started", tmp_path / "release"
    if part == "static":
        root = _seeded(tmp_path, check=_waits(marker, release) + "print('OK')\n")
    else:
        root = _seeded(tmp_path, rail="def test_planted():\n" + _waits(marker, release, "    "))
    (core,) = (root / ".planted" / "core").glob("*.whl")
    env = planted.environ(root / ".planted" / "lock", str(core), root / ".bundle-venvs")
    gate = subprocess.Popen([sys.executable, str(root / "scripts" / "gate.py"), "--results",
                             str(root / "out"), part, "--jobs", "1"], cwd=root, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _until(marker)
        os.kill(gate.pid, signal.SIGKILL)
        gate.wait()
        run = _gate(root, "static")
        assert run.returncode == 2, run.stdout + run.stderr
        assert "--results" in run.stderr
    finally:
        release.touch()
    assert _free_again(root, "static").returncode == 0


WAITS_THROUGH_AN_INTERRUPT = """\
import pathlib, time

def _wait(release):
    deadline = time.monotonic() + 30
    while not pathlib.Path(release).exists() and time.monotonic() < deadline:
        time.sleep(0.02)

def test_ok():
    pathlib.Path({marker!r}).write_text('x')
    try:
        _wait({release!r})
    except KeyboardInterrupt:
        # A pytest finishing its own cleanup after Ctrl-C: still writing into the folder.
        pathlib.Path({interrupted!r}).write_text('x')
        _wait({release!r})
"""


def _popen_as_a_terminal_would(argv: list[str], **kw) -> subprocess.Popen:
    """Start *argv* with SIGINT at its default, as a terminal's foreground job has it.

    A command a non-interactive shell starts in the background (``cmd &``) starts with SIGINT
    ignored, and every process it starts inherits that; Python then never turns SIGINT into
    ``KeyboardInterrupt``, so Ctrl-C reaches nothing. A Python handler in this process becomes
    the default disposition across exec, so the gate starts with SIGINT at its default whatever
    the shell that started these tests ignores."""
    import signal

    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return subprocess.Popen(argv, **kw)
    finally:
        signal.signal(signal.SIGINT, previous)


def test_a_gate_started_for_the_interrupt_test_gets_sigint_at_its_default_when_it_is_ignored_here():
    # The control: these tests started in the background, where SIGINT is ignored. Without the
    # reset, the process below inherits the ignore and the interrupt test waits out its markers.
    import signal

    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        child = _popen_as_a_terminal_would(
            [sys.executable, "-c",
             "import signal; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)"],
            stdout=subprocess.PIPE, text=True)
        out, _ = child.communicate(timeout=60)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert out.strip() == "True", out


@pytest.mark.deep  # waits on the wall clock
def test_an_interrupt_keeps_a_second_gate_out_while_the_interrupted_pytest_finishes(tmp_path):
    # Ctrl-C reaches the gate, its runner and the bundle's pytest at once, as the terminal sends
    # SIGINT to the whole foreground process group.
    import json as _json
    import os
    import signal

    root = _seeded(tmp_path)
    marker, release = tmp_path / "started", tmp_path / "release"
    interrupted = tmp_path / "interrupted"
    (root / "second-app" / "test_ok.py").write_text(WAITS_THROUGH_AN_INTERRUPT.format(
        marker=str(marker), release=str(release), interrupted=str(interrupted)), encoding="utf-8")
    (core,) = (root / ".planted" / "core").glob("*.whl")
    env = planted.environ(root / ".planted" / "lock", str(core), root / ".bundle-venvs")
    gate = _popen_as_a_terminal_would(
        [sys.executable, str(root / "scripts" / "gate.py"), "--results", str(root / "out"),
         "bundles", "--bundle", "second-app"], cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        _until(marker)
        os.killpg(gate.pid, signal.SIGINT)
        gate.wait(timeout=60)
        _until(interrupted)
        run = _gate(root, "bundles", "--bundle", "first-app")
        assert run.returncode == 2, run.stdout + run.stderr
        assert "--results" in run.stderr
    finally:
        release.touch()
    assert _free_again(root, "bundles", "--bundle", "first-app").returncode == 0
    # The interrupted bundle never counts as passed.
    rows = _json.loads((root / "out" / "bundles" / "results.json").read_text())["bundles"]
    assert [r["bundle"] for r in rows] == ["first-app"], rows
