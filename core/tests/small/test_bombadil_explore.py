# pylint: disable=W0621,C0116
"""``scripts/bombadil_explore.sh`` runs the Bombadil exploration.

The ``explore`` service of ``web_infra/compose-jenkins.yaml`` runs the
script as its entrypoint. The script forwards ``127.0.0.1:8080`` to the
frontend with ``socat``, because Bombadil 0.8.x drops each script on an
origin that is not ``127.0.0.1`` (antithesishq/bombadil#483). Stub
``bombadil`` and ``socat`` commands first on ``PATH`` record each call,
so the tests start no browser and open no port.
"""
import os
import pathlib
import shutil
import stat
import subprocess
import textwrap
import time

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "bombadil_explore.sh"

ORIGIN = "http://127.0.0.1:8080"

# Each stub appends one line for each call to $STUB_LOG/<name>.calls:
# the arguments of the call, each one followed by a tab.
RECORD = textwrap.dedent("""\
    printf '%s\\t' "$@" >> "$STUB_LOG/{name}.calls"
    echo >> "$STUB_LOG/{name}.calls"
    """)

# `bombadil browser test` writes the file of --output-path unless
# STUB_TRACE_BIN is "no", and exits STUB_TEST_RC. `bombadil trace`
# prints one JSON line and exits STUB_TRACE_RC.
STUB_BOMBADIL = "#!/bin/sh\n" + RECORD.format(name="bombadil") + \
    textwrap.dedent("""\
    case "$1" in
    browser)
        out=""
        prev=""
        for arg in "$@"; do
            if [ "$prev" = "--output-path" ]; then out="$arg"; fi
            prev="$arg"
        done
        if [ "$STUB_TRACE_BIN" != "no" ]; then echo bin > "$out"; fi
        exit "$STUB_TEST_RC"
        ;;
    trace)
        echo '{"state": 1}'
        exit "$STUB_TRACE_RC"
        ;;
    esac
    exit 99
    """)

# The forward (the call with TCP-LISTEN) records its pid and then
# stays alive, unless STUB_SOCAT is "fail": then it exits at once. A
# check of the port succeeds only when STUB_SOCAT is "ok". The messages
# of the stub do not name socat, so only a message of the script passes
# the checks for "socat" in the output.
STUB_SOCAT = "#!/bin/sh\n" + RECORD.format(name="socat") + \
    textwrap.dedent("""\
    case "$1" in
    TCP-LISTEN:*)
        if [ "$STUB_SOCAT" = "fail" ]; then
            echo "stub: bind refused" >&2
            exit 1
        fi
        echo "$$" >> "$STUB_LOG/forward.pids"
        exec sleep 300 > /dev/null 2>&1
        ;;
    esac
    if [ "$STUB_SOCAT" = "ok" ]; then exit 0; fi
    echo "stub: connection refused" >&2
    exit 1
    """)


@pytest.fixture
def stub_bin(tmp_path: pathlib.Path) -> pathlib.Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("bombadil", STUB_BOMBADIL), ("socat", STUB_SOCAT)):
        stub = bin_dir / name
        stub.write_text(text)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return bin_dir


@pytest.fixture
def reports(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "reports"
    path.mkdir()
    return path


@pytest.fixture
def stub_log(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "log"
    path.mkdir()
    return path


def run_explore(
    stub_bin: pathlib.Path,
    reports: pathlib.Path,
    stub_log: pathlib.Path,
    **stub_env: str,
) -> subprocess.CompletedProcess[str]:
    if not SCRIPT.exists():
        pytest.fail(f"{SCRIPT} is missing; the CI image must copy scripts/")
    env = {
        "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
        "BOMBADIL_REPORTS": str(reports),
        "STUB_LOG": str(stub_log),
        "STUB_SOCAT": "ok",
        "STUB_TRACE_BIN": "yes",
        "STUB_TEST_RC": "0",
        "STUB_TRACE_RC": "0",
    }
    env.update(stub_env)
    return subprocess.run(
        [shutil.which("sh") or "sh", str(SCRIPT)],
        env=env, capture_output=True, text=True, check=False, timeout=60)


def calls(stub_log: pathlib.Path, name: str) -> list[list[str]]:
    path = stub_log / f"{name}.calls"
    if not path.exists():
        return []
    return [
        line.split("\t")[:-1]
        for line in path.read_text().splitlines()]


def test_the_first_socat_call_forwards_the_loopback_port_to_the_frontend(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    run_explore(stub_bin, reports, stub_log)

    # The background forward and the first port check can record their
    # calls in either order, so find the forward by its content.
    forwards = [
        call for call in calls(stub_log, "socat")
        if call[0].startswith("TCP-LISTEN:")]
    assert forwards == [[
        "TCP-LISTEN:8080,bind=127.0.0.1,reuseaddr,fork", "TCP:frontend:80"]]


def test_bombadil_tests_the_loopback_origin_into_the_reports_folder(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    run_explore(stub_bin, reports, stub_log)

    test_call = calls(stub_log, "bombadil")[0]
    assert test_call[:2] == ["browser", "test"]
    output = test_call.index("--output-path")
    assert test_call[output + 1] == str(reports / "trace.bin")
    assert f"{ORIGIN}/single-annotation" in test_call


def test_bombadil_trace_writes_the_json_lines_of_the_trace(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    run_explore(stub_bin, reports, stub_log)

    assert calls(stub_log, "bombadil")[1] == [
        "trace", "--json", str(reports / "trace.bin")]
    assert (reports / "trace.jsonl").read_text() == '{"state": 1}\n'


def test_no_trace_bin_means_no_bombadil_trace(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    run_explore(stub_bin, reports, stub_log, STUB_TRACE_BIN="no")

    assert [call[0] for call in calls(stub_log, "bombadil")] == ["browser"]


@pytest.mark.parametrize("test_rc", [0, 1, 2])
def test_the_script_exits_with_the_code_of_bombadil_browser_test(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
    test_rc: int,
) -> None:
    result = run_explore(
        stub_bin, reports, stub_log, STUB_TEST_RC=str(test_rc))

    assert result.returncode == test_rc, result.stderr


@pytest.mark.parametrize(("test_rc", "expected_rc"), [(0, 1), (2, 2)])
def test_a_failed_bombadil_trace_turns_only_a_clean_run_into_1(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
    test_rc: int, expected_rc: int,
) -> None:
    result = run_explore(
        stub_bin, reports, stub_log,
        STUB_TEST_RC=str(test_rc), STUB_TRACE_RC="3")

    assert [call[0] for call in calls(stub_log, "bombadil")] == [
        "browser", "trace"]
    assert result.returncode == expected_rc, result.stderr


def test_a_wait_that_is_not_whole_seconds_starts_no_forward(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    result = run_explore(
        stub_bin, reports, stub_log, BOMBADIL_FORWARD_WAIT="1.5")

    assert result.returncode == 1
    assert "socat" in result.stdout + result.stderr
    assert calls(stub_log, "socat") == []
    assert calls(stub_log, "bombadil") == []


def test_a_socat_that_exits_at_once_stops_the_script_before_bombadil(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    start = time.monotonic()
    result = run_explore(stub_bin, reports, stub_log, STUB_SOCAT="fail")
    elapsed = time.monotonic() - start

    assert result.returncode == 1
    assert elapsed < 3
    assert "socat" in result.stdout + result.stderr
    assert calls(stub_log, "bombadil") == []


def test_a_forward_that_never_opens_stops_the_script_before_bombadil(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
) -> None:
    result = run_explore(
        stub_bin, reports, stub_log,
        STUB_SOCAT="closed", BOMBADIL_FORWARD_WAIT="1")

    assert result.returncode == 1
    assert "socat" in result.stdout + result.stderr
    assert calls(stub_log, "bombadil") == []


def pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("stub_env", [
    {},
    {"STUB_TEST_RC": "2"},
    {"STUB_TRACE_BIN": "no"},
    {"STUB_TRACE_RC": "3"},
    {"STUB_SOCAT": "fail"},
    {"STUB_SOCAT": "closed", "BOMBADIL_FORWARD_WAIT": "1"},
])
def test_no_forward_is_left_after_the_script_exits(
    stub_bin: pathlib.Path, reports: pathlib.Path, stub_log: pathlib.Path,
    stub_env: dict[str, str],
) -> None:
    run_explore(stub_bin, reports, stub_log, **stub_env)

    pids_file = stub_log / "forward.pids"
    pids = (
        [int(line) for line in pids_file.read_text().split()]
        if pids_file.exists() else [])
    assert [pid for pid in pids if pid_is_alive(pid)] == []
