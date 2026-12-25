# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""Guard the runaway-allocation bound armed by ``tests.memory_guard`` (#1366).

A test that allocates without bound must fail as itself, with a traceback,
rather than have the kernel kill the process -- and the whole machine's other
work -- from the outside. Two things can quietly take that away: the plugin
not being armed at all, and the bound being armed somewhere ``pytest -n``
cannot carry a report back from. The tests here cover both, the second by
running a genuinely runaway test in a subprocess.

See ``docs/adr/0028-a-test-may-not-grow-the-heap-past-its-own-budget.md``.
"""
import gc
import io
import os
import re
import resource
import subprocess
import sys
import traceback
import types
from collections.abc import Callable, Generator
from pathlib import Path

import duckdb
import pytest

from tests import memory_guard

# Small so the inner runs trip in well under a second and never put the host
# under real memory pressure. The runaway allocates far faster than this.
INNER_BUDGET_GB = "0.25"

# Generous: it bounds interpreter start-up and collection, not the runaway.
# Reaching it means the bound failed to stop the child at all.
OUTER_TIMEOUT = 120.0

CORE_DIR = Path(__file__).resolve().parent.parent

# 16MiB at a time: fast enough to trip a 0.25GiB budget immediately, small
# enough that the failing allocation is the guard's, not a single absurd
# request the allocator would refuse anyway. Every probe below allocates
# through this one line, and one assertion looks for it in a report.
RUNAWAY_ALLOCATION = "chunks.append(bytearray(16 * 1024 * 1024))"

_RUNAWAY_LOOP = f"""\
    chunks = []
    while True:
        {RUNAWAY_ALLOCATION}
"""

# How the note in the report of a failure begins; one per note.
NOTE_START = "tests.memory_guard limits RLIMIT_DATA"

RUNAWAY_TEST = "def test_allocates_without_bound():\n" + _RUNAWAY_LOOP + """\


def test_an_ordinary_test_after_it_still_passes():
    assert sum(range(1000)) == 499500
"""

# The same runaway in chunks under glibc's mmap threshold (128 KiB), so
# every allocation comes from the brk heap and the runaway fills it to the
# last byte before the bound refuses it. A 16 MiB chunk is mapped on its own
# and leaves up to 16 MiB of headroom under the ceiling when refused; this
# leaves none, which is the case the guard's own recovery has to survive.
NO_HEADROOM_RUNAWAY_TEST = RUNAWAY_TEST.replace(
    "bytearray(16 * 1024 * 1024)", "bytearray(64 * 1024)")

# The same heap with no headroom, but the error that surfaces is DuckDB's. It is
# raised outside the ``except`` block, so no ``MemoryError`` is in its context.
# A stub, because importing the real module maps more than the whole budget on
# a machine with many cores.
DUCKDB_RUNAWAY_TEST = """\
import sys
import types


class OutOfMemoryException(Exception):
    pass


sys.modules["duckdb"] = types.ModuleType("duckdb")
sys.modules["duckdb"].OutOfMemoryException = OutOfMemoryException


def test_duckdb_runs_out_of_memory():
    chunks = []
    try:
        while True:
            chunks.append(bytearray(64 * 1024))
    except MemoryError:
        pass
    raise OutOfMemoryException("Allocation failure")


def test_an_ordinary_test_after_it_still_passes():
    assert sum(range(1000)) == 499500
"""

# pytest hands over the error of a ``TestCase`` later than any other. The bound
# is checked in the teardown, before the next setup measures it again.
UNITTEST_PROBE = """\
import unittest

import pytest

from tests.memory_guard import armed_limit, budget_bytes


@pytest.fixture(autouse=True)
def bound_is_widened():
    before = armed_limit()
    yield
    assert armed_limit() == before + budget_bytes()


class TestRunaway(unittest.TestCase):
    def test_runs_out_of_memory(self):
        raise MemoryError
"""

XFAIL_PROBE = """\
import pytest


@pytest.mark.xfail
def test_runs_out_of_memory():
    raise MemoryError
"""

ARMED_PROBE = """\
import resource

from tests.memory_guard import armed_baseline, armed_limit


def test_the_limit_reaching_the_kernel_is_the_budgeted_one():
    limit = armed_limit()
    assert limit is not None
    assert limit == armed_baseline() + int(0.25 * (1 << 30))
    soft, _hard = resource.getrlimit(resource.RLIMIT_DATA)
    assert soft == limit
"""

DISABLED_PROBE = """\
from tests.memory_guard import armed_limit


def test_the_guard_did_not_arm():
    assert armed_limit() is None
"""

# Resident memory before and after a runaway, read from the tests around it.
# The runaway takes nearly the whole 0.25 GiB budget; "released" means the
# test after it sees the process back within 64 MB of where it was, not a
# budget above it. ``MALLOC_MMAP_THRESHOLD_`` in the child's environment keeps
# every 16 MiB chunk mapped individually, also after the first release, so a
# freed list is unmapped at once and the drop shows in RSS.
_RSS_PROBE_PRELUDE = """\
import pytest

from tests.memory_guard import read_proc_status_bytes


def _rss_mb():
    return read_proc_status_bytes("VmRSS") // (1 << 20)


def test_records_rss_before_the_runaway():
    with open("rss_before", "w", encoding="utf-8") as out:
        out.write(str(_rss_mb()))
"""

_RSS_PROBE_EPILOGUE = """\


def test_the_runaways_memory_was_released():
    with open("rss_before", encoding="utf-8") as recorded:
        before = int(recorded.read())
    after = _rss_mb()
    assert after < before + 64, (
        f"still resident: {before} MB before the runaway, {after} MB after")
"""

RELEASED_AFTER_RUNAWAY_PROBE = (
    _RSS_PROBE_PRELUDE
    + "\n\ndef test_allocates_without_bound():\n" + _RUNAWAY_LOOP
    + _RSS_PROBE_EPILOGUE)

# A fixture failure is cached for the fixture's whole scope and re-raised to
# every later user, so a session-scoped runaway is pinned for the rest of the
# process unless the guard lets go of it -- the one case where "a budget per
# runaway for the rest of the worker's life" is literally true.
RELEASED_AFTER_FIXTURE_RUNAWAY_PROBE = (
    _RSS_PROBE_PRELUDE
    + '\n\n@pytest.fixture(scope="session")\ndef broken():\n' + _RUNAWAY_LOOP
    + """\


def test_first_user_of_the_fixture(broken):
    pass


def test_second_user_of_the_fixture(broken):
    pass
""" + _RSS_PROBE_EPILOGUE)

# The runaway under ``--pdb``, with a debugger that records what the
# post-mortem was handed instead of prompting. Goes through pytest's real
# post-mortem entry, so it proves the release runs after the debugger.
PDB_SEES_THE_LOCALS_PROBE = """\
import pdb
import traceback


class RecordingPdb(pdb.Pdb):
    def interaction(self, frame, tb_or_exc):
        # 3.13+ post-mortems the exception itself; earlier, its traceback.
        tb = getattr(tb_or_exc, "__traceback__", tb_or_exc)
        deepest, _lineno = list(traceback.walk_tb(tb))[-1]
        print("POST_MORTEM_LOCALS=" + repr(sorted(deepest.f_locals)))


""" + RUNAWAY_TEST


# Three of these are more than one budget, and one is well inside it.
HOLDS_100_MIB_MODULE = """\
HELD = bytearray(100 * 1024 * 1024)


def test_the_module_was_imported():
    assert len(HELD) == 100 * 1024 * 1024
"""

# A runaway at import, and the same one without headroom under the ceiling.
RUNAWAY_MODULE = f"""\
chunks = []
while True:
    {RUNAWAY_ALLOCATION}
"""

NO_HEADROOM_RUNAWAY_MODULE = RUNAWAY_MODULE.replace(
    "bytearray(16 * 1024 * 1024)", "bytearray(16 * 1024)")

# The same runaway, with a small block that outlives it above each chunk. The
# list is on ``sys``, so the collection that frees the chunks keeps the blocks.
RUNAWAY_BETWEEN_LIVE_BLOCKS_MODULE = f"""\
import sys

sys.live_blocks = getattr(sys, "live_blocks", [])
chunks = []
while True:
    {RUNAWAY_ALLOCATION}
    sys.live_blocks.append(bytearray(100_000))
"""

# This one swallows its error, so its collection succeeds and nothing widens
# the bound for it. The chunks are small enough to leave no room for the read
# of ``/proc``, or for what pytest does after the last import.
SWALLOWED_RUNAWAY_MODULE = """\
chunks = []
try:
    while True:
        chunks.append(bytearray(4000))
except MemoryError:
    pass


def test_the_module_was_imported():
    assert chunks
"""

# Resident memory when each module is imported, and when its test runs.
RSS_AT_IMPORT_MODULE = """\
from tests.memory_guard import read_proc_status_bytes


def _rss_mb():
    return read_proc_status_bytes("VmRSS") // (1 << 20)


AT_IMPORT = _rss_mb()


def test_reports_rss():
    print(f"RSS={AT_IMPORT},{_rss_mb()}")
"""


def _run_inner(
    tmp_path: Path,
    body: str,
    *extra_args: str,
    budget_gb: str = INNER_BUDGET_GB,
) -> subprocess.CompletedProcess[str]:
    """Run ``body`` as a test file in a child pytest with the guard armed."""
    return _run_inner_files(
        tmp_path, {"test_memory_probe.py": body}, *extra_args,
        budget_gb=budget_gb)


def _run_inner_files(
    tmp_path: Path,
    bodies: dict[str, str],
    *extra_args: str,
    budget_gb: str = INNER_BUDGET_GB,
) -> subprocess.CompletedProcess[str]:
    """Run test files, collected in the order given, in one child pytest."""
    for name, body in bodies.items():
        (tmp_path / name).write_text(body)
    env = {
        **os.environ,
        "GAIN_PYTEST_MEMORY_LIMIT_GB": budget_gb,
        # The child is not rooted in `core`, so make the plugin importable
        # by the same dotted name `pytest.ini` uses.
        "PYTHONPATH": str(CORE_DIR),
        # The venv's entry-point plugins (anndata's, zarr's, django's...) cost
        # each child ~1.8s of imports and a numba/OpenBLAS thread pool, for
        # nothing the probes use. Anything a probe needs is named with -p.
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        # glibc's own initial value, but a set value stays fixed. Otherwise
        # the first freed 16 MiB chunk raises it, later chunks come from the
        # heap, and one small live block above them keeps them in VmRSS after
        # the guard has freed them (#2801).
        "MALLOC_MMAP_THRESHOLD_": "131072",
    }
    argv = [
        sys.executable, "-m", "pytest",
        "-p", "no:cacheprovider",
        "-p", "tests.memory_guard",
        # Without this the summary arrives with ANSI colour interleaved
        # ("1 failed" and "1 passed" separately wrapped), and asserting on
        # the counts becomes a test of the terminal rather than the guard.
        "--color=no",
        *extra_args,
        *bodies,
    ]
    try:
        return subprocess.run(
            argv, cwd=tmp_path, capture_output=True, text=True,
            timeout=OUTER_TIMEOUT, check=False, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        # The bound failed to stop the child: exactly the bug this file
        # exists to catch. TimeoutExpired shows none of the child's output,
        # so surface it as a readable failure instead.
        msg = (
            f"the runaway test was not stopped within {OUTER_TIMEOUT}s\n"
            f"stdout: {exc.stdout!r}\n"
            f"stderr: {exc.stderr!r}"
        )
        raise AssertionError(msg) from exc


def test_the_guard_is_armed_for_this_very_run() -> None:
    """The suite running this is itself bounded, or nothing here means much."""
    limit = memory_guard.armed_limit()
    assert limit is not None, (
        "tests.memory_guard did not arm; check that pytest.ini's addopts "
        "still registers it and that GAIN_PYTEST_MEMORY_LIMIT_GB is not 0")
    soft, _hard = resource.getrlimit(resource.RLIMIT_DATA)
    assert soft == limit


def test_the_budget_is_measured_from_what_is_already_mapped() -> None:
    """The measured baseline is the point of the design -- see ADR 0028.

    A flat ceiling cannot work: importing numpy alone maps ~1.3GB of VmData
    on a 32-core box (one OpenBLAS thread per core, each reserving address
    space it never makes resident), so a flat 2GiB is mostly spent before the
    first test runs, and the amount spent varies with the core count of
    whatever machine the suite lands on.
    """
    baseline = memory_guard.armed_baseline()
    assert baseline is not None
    assert memory_guard.armed_limit() == baseline + memory_guard.budget_bytes()


def test_re_arming_moves_our_own_previous_bound_along(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per-test re-arming is pointless if the guard refuses its own bound.

    The refusal that protects a stricter *inherited* limit must not also
    freeze the guard at the first value it ever set: VmData ratchets upward
    all run, so every later arming raises the previous one.
    """
    calls: list[int] = []
    readings = iter([1000, 5000])
    state = {"soft": resource.RLIM_INFINITY}

    def _set(_res: int, limits: tuple[int, int]) -> None:
        state["soft"] = limits[0]
        calls.append(limits[0])

    monkeypatch.setattr(
        memory_guard, "read_vm_data_bytes", lambda: next(readings))
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    monkeypatch.setattr(
        memory_guard.resource,
        "getrlimit",
        lambda _res: (state["soft"], resource.RLIM_INFINITY))
    monkeypatch.setattr(memory_guard.resource, "setrlimit", _set)
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": None, "limit": None})

    memory_guard._arm()
    memory_guard._arm()

    assert calls == [1100, 5100]


def test_a_bound_inherited_from_our_own_parent_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The xdist case, and the one a single-process run cannot show.

    A worker inherits the controller's soft limit, armed from the
    controller's much smaller VmData because it never imports the test
    modules. Treating that as a stricter outer bound leaves every worker --
    which is to say every process that actually runs a test -- pinned under a
    ceiling meant for a process that does no work.
    """
    calls: list[int] = []
    inherited_soft = 1500

    monkeypatch.setattr(memory_guard, "read_vm_data_bytes", lambda: 5000)
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    monkeypatch.setattr(
        memory_guard.resource,
        "getrlimit",
        lambda _res: (inherited_soft, resource.RLIM_INFINITY))
    monkeypatch.setattr(
        memory_guard.resource,
        "setrlimit",
        lambda _res, limits: calls.append(limits[0]))
    # A fresh process: nothing armed here yet, only the parent's token.
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": None, "limit": None})
    monkeypatch.setenv(memory_guard.OWNED_ENV_VAR, str(inherited_soft))

    memory_guard._arm()

    assert calls == [5100]


def test_a_stricter_bound_from_anyone_else_is_still_respected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The token must not turn into a licence to raise any limit at all."""
    calls: list[int] = []

    monkeypatch.setattr(memory_guard, "read_vm_data_bytes", lambda: 5000)
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    monkeypatch.setattr(
        memory_guard.resource,
        "getrlimit",
        lambda _res: (1500, resource.RLIM_INFINITY))
    monkeypatch.setattr(
        memory_guard.resource,
        "setrlimit",
        lambda _res, limits: calls.append(limits[0]))
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": None, "limit": None})
    # A token naming some *other* limit: this 1500 is not ours.
    monkeypatch.setenv(memory_guard.OWNED_ENV_VAR, "9999")

    memory_guard._arm()

    assert not calls, f"a foreign bound was raised: {calls}"


def test_the_default_budget_is_two_gib(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(memory_guard.BUDGET_ENV_VAR, raising=False)
    assert memory_guard.budget_bytes() == 2 * (1 << 30)


@pytest.mark.parametrize("value", ["0", "0.0"])
def test_zero_disables_the_budget(
    monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv(memory_guard.BUDGET_ENV_VAR, value)
    assert memory_guard.budget_bytes() == 0


def test_an_explicit_budget_is_honoured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(memory_guard.BUDGET_ENV_VAR, "4")
    assert memory_guard.budget_bytes() == 4 * (1 << 30)


@pytest.mark.parametrize(
    ("inherited", "branch"),
    [
        ((resource.RLIM_INFINITY, 1024), "hard"),
        ((1024, resource.RLIM_INFINITY), "soft"),
    ],
)
def test_a_lower_inherited_limit_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
    inherited: tuple[int, int],
    branch: str,
) -> None:
    """A stricter outer bound is someone being deliberate; never raise it.

    The two cases are separate because they are separate branches and the
    hard one is checked first: a single fixture with *both* limits lowered
    would return at the hard check and leave the soft check unproven.
    """
    calls: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(
        memory_guard.resource, "getrlimit", lambda _res: inherited)
    monkeypatch.setattr(
        memory_guard.resource,
        "setrlimit",
        lambda res, limits: calls.append((res, limits)))
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": None, "limit": None})

    memory_guard._arm()

    assert not calls, f"the guard raised a stricter inherited bound: {calls}"
    assert memory_guard.armed_limit() is None


def test_a_refused_setrlimit_does_not_take_the_run_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _refuse(_res: int, _limits: tuple[int, int]) -> None:
        raise OSError("not permitted here")

    monkeypatch.setattr(memory_guard.resource, "setrlimit", _refuse)
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": None, "limit": None})

    memory_guard._arm()

    assert memory_guard.armed_limit() is None


def _run_away(error: Exception) -> None:
    """Raise ``error`` from a frame with something in it to release."""
    hoard = bytearray(1)
    assert hoard
    raise error


def _as_the_cause(error: Exception) -> None:
    try:
        _run_away(error)
    except Exception as exc:
        raise ValueError("wrapped") from exc


def _as_the_context(error: Exception) -> None:
    try:
        _run_away(error)
    finally:
        raise ValueError("wrapped")


def _failed_call(
    error: Exception,
    surface: Callable[[Exception], None] = _run_away,
) -> pytest.CallInfo[None]:
    return pytest.CallInfo.from_call(lambda: surface(error), when="call")


def _start_report(
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Run the report hook up to where pytest builds the report."""
    hook = memory_guard.pytest_runtest_makereport(call)
    next(hook)
    return hook


def _report_text(call: pytest.CallInfo[None], item: pytest.Item) -> str:
    """Return the failure text of the report that ``call`` ends up with."""
    hook = _start_report(call)
    with pytest.raises(StopIteration) as finished:
        hook.send(pytest.TestReport.from_item_and_call(item, call))
    report: pytest.TestReport = finished.value.value
    return report.longreprtext


def _frame_that_raised(error: Exception) -> types.FrameType:
    """Return the frame of ``_run_away``, however ``error`` surfaced."""
    *_, (frame, _lineno) = traceback.walk_tb(error.__traceback__)
    return frame


# Factories, not instances: a shared exception would carry the traceback, and
# with it the frames, of one test into the next.
each_error_of_the_limit = pytest.mark.parametrize("make_error", [
    pytest.param(MemoryError, id="memory-error"),
    pytest.param(
        lambda: duckdb.OutOfMemoryException("Allocation failure"),
        id="duckdb-out-of-memory"),
    pytest.param(
        lambda: RuntimeError("can't start new thread"), id="no-new-thread"),
])

each_way_to_surface = pytest.mark.parametrize("surface", [
    pytest.param(_run_away, id="itself"),
    pytest.param(_as_the_cause, id="cause"),
    pytest.param(_as_the_context, id="context"),
])


serially_and_under_xdist = pytest.mark.parametrize("mode", [
    pytest.param([], id="serial"),
    pytest.param(["-p", "xdist", "-n", "2"], id="xdist"),
])


class _UnprintableError(RuntimeError):
    def __str__(self) -> str:
        raise AttributeError("no message to give")


class _Incomparable:
    def __eq__(self, other: object) -> bool:
        raise ValueError("no answer to give")

    __hash__ = object.__hash__


each_ordinary_error = pytest.mark.parametrize("make_error", [
    pytest.param(lambda: ValueError("not a memory error"), id="value-error"),
    pytest.param(
        lambda: RuntimeError("another message"), id="other-runtime-error"),
    # Code of the test under run: an error out of the guard's hooks ends the
    # whole session.
    pytest.param(_UnprintableError, id="failing-str"),
    pytest.param(lambda: RuntimeError(_Incomparable()), id="failing-eq"),
])


class _ArmedGuard:
    """The guard under a budget of 100 bytes, and rlimits that only it sees.

    Opening ``/proc`` raises ``open_error`` unless ``proc_status`` is set, and
    ``read_at`` records the bound at the time of each read.
    """

    BUDGET = 100
    BOUND = 5100

    def __init__(self) -> None:
        self.data_limit = self.BOUND
        self.stack_limit = 8 * (1 << 20)
        self.proc_status: str | None = None
        self.open_error: type[Exception] = OSError
        self.read_at: list[int] = []

    def getrlimit(self, which: int) -> tuple[int, int]:
        soft = {
            resource.RLIMIT_DATA: self.data_limit,
            resource.RLIMIT_STACK: self.stack_limit,
        }[which]
        return soft, resource.RLIM_INFINITY

    def setrlimit(self, which: int, limits: tuple[int, int]) -> None:
        assert which == resource.RLIMIT_DATA
        self.data_limit = limits[0]

    def open(self, *_args: object, **_kwargs: object) -> io.StringIO:
        self.read_at.append(self.data_limit)
        if self.proc_status is None:
            raise self.open_error("no /proc here")
        return io.StringIO(self.proc_status)


@pytest.fixture
def armed_guard(monkeypatch: pytest.MonkeyPatch) -> _ArmedGuard:
    guard = _ArmedGuard()
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: guard.BUDGET)
    monkeypatch.setattr(memory_guard.resource, "getrlimit", guard.getrlimit)
    monkeypatch.setattr(memory_guard.resource, "setrlimit", guard.setrlimit)
    monkeypatch.setattr(memory_guard, "open", guard.open, raising=False)
    monkeypatch.setattr(
        memory_guard, "_ARMED", {"baseline": 5000, "limit": guard.BOUND})
    # The guard exports each bound that it sets; keep these fake ones here.
    monkeypatch.setenv(memory_guard.OWNED_ENV_VAR, str(guard.BOUND))
    return guard


def _fail_a_test(
    raise_error: Callable[[], None],
    _guard: _ArmedGuard,
    _session: pytest.Session,
) -> None:
    _start_report(pytest.CallInfo.from_call(raise_error, when="call"))


def _fail_a_collection(
    raise_error: Callable[[], None],
    guard: _ArmedGuard,
    session: pytest.Session,
) -> None:
    """Fail an import, up to where pytest has the text of the failure.

    The hook does not get past its ``yield``, so a bound that moves only after
    the report is built counts as one that did not move.
    """
    module = pytest.Module.from_parent(session, path=Path(__file__))
    hook = memory_guard.pytest_make_collect_report(module)
    next(hook)
    # The re-arm reads before the import, and only there. The tests ask about
    # reads after the failure.
    assert guard.read_at
    guard.read_at.clear()
    call = pytest.CallInfo.from_call(raise_error, when="collect")
    assert call.excinfo is not None
    module.repr_failure(call.excinfo)


each_place_to_fail = pytest.mark.parametrize("fail", [
    pytest.param(_fail_a_test, id="test"),
    pytest.param(_fail_a_collection, id="collection"),
])


@each_place_to_fail
@each_way_to_surface
@each_error_of_the_limit
def test_an_error_of_the_limit_widens_our_own_bound_by_a_budget(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    make_error: Callable[[], Exception],
    surface: Callable[[Exception], None],
    fail: Callable[..., None],
) -> None:
    """The ceiling moves *before* the report is built, and without a read.

    After a runaway the process sits at the ceiling with the failing frame
    still pinned, and the next test's re-arm has to open ``/proc`` before it
    can raise anything -- which is exactly the allocation that fails there
    (#1449). So the widening must not measure; it adds a budget to the bound
    it already knows.
    """
    fail(lambda: surface(make_error()), armed_guard, request.session)

    assert armed_guard.data_limit == 5200
    assert memory_guard.armed_limit() == 5200
    assert memory_guard.armed_baseline() == 5100
    assert not armed_guard.read_at


@each_place_to_fail
def test_a_memory_error_under_a_foreign_bound_leaves_it_alone(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    fail: Callable[..., None],
) -> None:
    armed_guard.data_limit = 1500

    fail(lambda: _run_away(MemoryError()), armed_guard, request.session)

    assert armed_guard.data_limit == 1500


@each_place_to_fail
@each_ordinary_error
def test_an_ordinary_failure_does_not_touch_the_bound(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    make_error: Callable[[], Exception],
    fail: Callable[..., None],
) -> None:
    fail(lambda: _run_away(make_error()), armed_guard, request.session)

    assert armed_guard.data_limit == armed_guard.BOUND


def test_a_passing_phase_does_not_touch_the_bound(
    armed_guard: _ArmedGuard,
) -> None:
    _start_report(pytest.CallInfo.from_call(lambda: None, when="call"))

    assert armed_guard.data_limit == armed_guard.BOUND


@each_way_to_surface
@each_error_of_the_limit
@pytest.mark.usefixtures("armed_guard")
def test_the_report_of_an_error_of_the_limit_names_the_guard(
    request: pytest.FixtureRequest,
    make_error: Callable[[], Exception],
    surface: Callable[[Exception], None],
) -> None:
    text = _report_text(_failed_call(make_error(), surface), request.node)

    assert text.count(NOTE_START) == 1, text


@each_ordinary_error
@pytest.mark.usefixtures("armed_guard")
def test_the_report_of_an_ordinary_failure_does_not_name_the_guard(
    request: pytest.FixtureRequest,
    make_error: Callable[[], Exception],
) -> None:
    text = _report_text(_failed_call(make_error()), request.node)

    assert "memory_guard limits" not in text


def test_a_disabled_guard_is_not_named_in_the_report(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    armed_guard: _ArmedGuard,
) -> None:
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 0)

    text = _report_text(_failed_call(MemoryError()), request.node)

    assert NOTE_START not in text
    assert armed_guard.data_limit == armed_guard.BOUND


@pytest.mark.parametrize("foreign", [1500, resource.RLIM_INFINITY])
def test_the_report_does_not_blame_the_guard_for_a_foreign_bound(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    foreign: int,
) -> None:
    armed_guard.data_limit = foreign

    text = _report_text(_failed_call(MemoryError()), request.node)

    assert NOTE_START not in text


def test_the_note_states_the_count_of_threads(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
) -> None:
    armed_guard.proc_status = "VmData:\t    4096 kB\nThreads:\t37\n"

    text = _report_text(_failed_call(MemoryError()), request.node)

    assert "threads of this process: 37\n" in text


@pytest.mark.parametrize("open_error", [OSError, MemoryError])
@pytest.mark.parametrize(("stack_limit", "stated"), [
    (8 * (1 << 20), "8 MiB"),
    (resource.RLIM_INFINITY, "unlimited"),
])
def test_the_note_states_the_stack_size_without_a_count_of_threads(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    stack_limit: int,
    stated: str,
    open_error: type[Exception],
) -> None:
    """``/proc`` can be missing, or its read refused at the limit.

    The rest of the note does not need it.
    """
    armed_guard.stack_limit = stack_limit
    armed_guard.open_error = open_error

    text = _report_text(_failed_call(MemoryError()), request.node)

    assert f"soft limit of the stack size: {stated}" in text
    assert "threads of this process" not in text


@each_way_to_surface
@each_error_of_the_limit
def test_an_error_of_the_limit_has_its_frames_locals_released(
    monkeypatch: pytest.MonkeyPatch,
    make_error: Callable[[], Exception],
    surface: Callable[[Exception], None],
) -> None:
    """The traceback survives, source and line still render; the data does not.

    Reading ``f_locals`` here resyncs it, so this cannot see the 3.12 snapshot
    trap; the subprocess test reading ``VmRSS`` is what proves the release.
    """
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    error = make_error()
    call = _failed_call(error, surface)
    frame = _frame_that_raised(error)
    assert "hoard" in frame.f_locals

    memory_guard.pytest_exception_interact(call)

    assert frame.f_locals == {}
    assert frame.f_code.co_name == "_run_away"


@each_ordinary_error
def test_an_ordinary_failure_keeps_its_frames_locals(
    monkeypatch: pytest.MonkeyPatch,
    make_error: Callable[[], Exception],
) -> None:
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    error = make_error()
    call = _failed_call(error)

    memory_guard.pytest_exception_interact(call)

    assert "hoard" in _frame_that_raised(error).f_locals


def test_a_disabled_guard_releases_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``0`` switches the whole plugin off, this half of it included."""
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 0)
    error = MemoryError()
    call = _failed_call(error)

    memory_guard.pytest_exception_interact(call)

    assert "hoard" in _frame_that_raised(error).f_locals


def test_a_frame_that_refuses_to_be_cleared_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Best-effort: an executing frame in the chain must not take the run down.

    Re-raising an exception keeps its old traceback entries, so this test's
    own -- still executing -- frame ends up in the chain the guard walks,
    between the re-raise and the frame that first raised.
    """
    monkeypatch.setattr(memory_guard, "budget_bytes", lambda: 100)
    runaway = MemoryError()
    with pytest.raises(MemoryError):
        _run_away(runaway)

    def _reraise(error: Exception) -> None:
        raise error

    call = _failed_call(runaway, _reraise)
    assert call.excinfo is not None
    assert sys._getframe() in [e.frame.raw for e in call.excinfo.traceback]

    memory_guard.pytest_exception_interact(call)

    assert "runaway" in sys._getframe().f_locals
    # The refusal is per frame: the ones past it are still released.
    assert _frame_that_raised(runaway).f_locals == {}


def test_the_budgeted_limit_is_what_reaches_the_kernel(tmp_path: Path) -> None:
    """Assert the value, not merely that the code ran."""
    result = _run_inner(tmp_path, ARMED_PROBE)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_env_var_zero_really_disarms_it(tmp_path: Path) -> None:
    result = _run_inner(tmp_path, DISABLED_PROBE, budget_gb="0")
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_runaway_test_fails_as_itself_instead_of_being_oom_killed(
    tmp_path: Path,
) -> None:
    result = _run_inner(tmp_path, RUNAWAY_TEST, "--tb=line")
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    # Named, and named as a MemoryError: the two things the kernel's OOM
    # kill destroys and this exists to restore.
    assert "test_allocates_without_bound" in output, output
    assert "MemoryError" in output, output
    # The run survives the one runaway rather than collapsing behind it.
    assert "1 failed, 1 passed" in output, output


def test_a_runaway_that_leaves_no_headroom_still_lets_the_next_test_run(
    tmp_path: Path,
) -> None:
    """The recovery must not depend on how much the runaway left unused.

    Seen on python-matrix #167 under 3.14 with the 16 MiB runaway above: the
    next test errored at setup with a bare ``MemoryError`` raised from the
    guard's own ``/proc/self/status`` read, because the re-arm has to
    allocate before it can raise the bound. Small chunks make that
    deterministic (#1449).
    """
    result = _run_inner(tmp_path, NO_HEADROOM_RUNAWAY_TEST, "--tb=line")
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    assert "test_allocates_without_bound" in output, output
    assert "MemoryError" in output, output
    assert "1 failed, 1 passed" in output, output


def test_a_runaway_test_under_xdist_is_caught_in_the_worker(
    tmp_path: Path,
) -> None:
    """Not redundant with the serial case -- it is the one CI runs.

    ``core`` runs under ``-n``, and a bound armed only in the controller
    would leave every process that actually executes tests unguarded.
    """
    result = _run_inner(
        tmp_path, RUNAWAY_TEST, "-p", "xdist", "-n", "2", "--tb=line")
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    assert "test_allocates_without_bound" in output, output
    assert "MemoryError" in output, output
    assert "1 failed, 1 passed" in output, output


@serially_and_under_xdist
def test_each_module_has_a_budget_of_its_own_in_collection(
    tmp_path: Path, mode: list[str],
) -> None:
    """The imports of a whole suite may add up to more than one budget."""
    modules = {
        f"test_holds_memory_{n}.py": HOLDS_100_MIB_MODULE for n in range(3)}

    result = _run_inner_files(tmp_path, modules, *mode)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "3 passed" in output, output


def test_a_runaway_at_import_fails_collection_and_names_the_module(
    tmp_path: Path,
) -> None:
    result = _run_inner(tmp_path, RUNAWAY_MODULE)
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    assert "ERROR collecting test_memory_probe.py" in output, output
    assert RUNAWAY_ALLOCATION in output, output
    assert "MemoryError" in output, output


@serially_and_under_xdist
def test_a_module_that_leaves_no_headroom_still_lets_the_next_one_run(
    tmp_path: Path, mode: list[str],
) -> None:
    """The import of the next module starts with a read that allocates.

    So does the report of the failure, before that. ``--tb=short`` is the
    style that ends in an ``INTERNALERROR`` when the bound moves too late.
    """
    result = _run_inner_files(
        tmp_path,
        {
            "test_fills_the_budget.py": NO_HEADROOM_RUNAWAY_MODULE,
            "test_healthy.py": "def test_passes():\n    pass\n",
        },
        "--continue-on-collection-errors", "--tb=short", *mode)
    output = result.stdout + result.stderr

    assert "INTERNALERROR" not in output, output
    assert "ERROR collecting test_fills_the_budget.py" in output, output
    assert "MemoryError" in output, output
    assert "1 passed" in output, output


@pytest.mark.parametrize("order", [
    pytest.param(["test_swallows.py", "test_healthy.py"], id="first"),
    pytest.param(["test_healthy.py", "test_swallows.py"], id="last"),
])
@serially_and_under_xdist
def test_a_module_that_swallows_its_runaway_does_not_end_the_session(
    tmp_path: Path, mode: list[str], order: list[str],
) -> None:
    """The re-arm can fail itself, where no failed import has widened.

    After the last module no import follows, but pytest still allocates.
    """
    bodies = {
        "test_swallows.py": SWALLOWED_RUNAWAY_MODULE,
        "test_healthy.py": "def test_passes():\n    pass\n",
    }
    result = _run_inner_files(
        tmp_path, {name: bodies[name] for name in order}, "--tb=short", *mode)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "2 passed" in output, output


def test_a_refused_read_before_an_import_does_not_take_the_run_down(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
) -> None:
    """Under a foreign bound nothing widens, so the read fails for good.

    The import then fails by itself, in a report that names the module.
    """
    armed_guard.data_limit = 1500
    armed_guard.open_error = MemoryError
    module = pytest.Module.from_parent(request.session, path=Path(__file__))

    next(memory_guard.pytest_make_collect_report(module))

    assert armed_guard.data_limit == 1500


@pytest.fixture
def full_collections() -> Generator[list[None], None, None]:
    """Record each full collection that code asks for.

    The interpreter's own collections are off, so none of them counts.
    """
    seen: list[None] = []

    def record(phase: str, info: dict[str, int]) -> None:
        if phase == "start" and info["generation"] == 2:
            seen.append(None)

    was_enabled = gc.isenabled()
    gc.disable()
    gc.callbacks.append(record)
    yield seen
    gc.callbacks.remove(record)
    if was_enabled:
        gc.enable()


def test_a_runaway_at_import_costs_one_full_collection(
    request: pytest.FixtureRequest,
    armed_guard: _ArmedGuard,
    full_collections: list[None],
) -> None:
    """One before each module and each test would slow the whole suite."""
    _fail_a_collection(
        lambda: _run_away(MemoryError()), armed_guard, request.session)
    assert not full_collections, "collected with no runaway before it"

    memory_guard.pytest_runtest_setup()
    memory_guard.pytest_runtest_setup()
    assert len(full_collections) == 1


def _rss_readings(output: str) -> list[int]:
    """Return what each ``RSS_AT_IMPORT_MODULE`` printed, in MB."""
    return [
        int(mb)
        for pair in re.findall(r"RSS=(\d+),(\d+)", output) for mb in pair]


def test_runaways_at_import_do_not_add_up(tmp_path: Path) -> None:
    """The data of a runaway module is in its globals, not in a frame."""
    result = _run_inner_files(
        tmp_path,
        {
            "test_before.py": RSS_AT_IMPORT_MODULE,
            "test_runaway_1.py": RUNAWAY_MODULE,
            "test_runaway_2.py": RUNAWAY_MODULE,
            "test_between.py": RSS_AT_IMPORT_MODULE,
            "test_runaway_3.py": RUNAWAY_MODULE,
        },
        "--continue-on-collection-errors", "-s")
    output = result.stdout + result.stderr

    assert "2 passed, 3 errors" in output, output
    before, *later = _rss_readings(output)
    assert len(later) == 3, output
    assert max(later) < before + 64, (before, later)


def test_live_blocks_between_the_chunks_do_not_keep_a_runaway_resident(
    tmp_path: Path,
) -> None:
    """What the guard frees must show in ``VmRSS``, whatever else is alive.

    A chunk in the heap of glibc stays resident under a live block, and the
    test above then fails for memory that the guard did free (#2801).
    """
    result = _run_inner_files(
        tmp_path,
        {
            "test_before.py": RSS_AT_IMPORT_MODULE,
            "test_runaway_1.py": RUNAWAY_BETWEEN_LIVE_BLOCKS_MODULE,
            "test_runaway_2.py": RUNAWAY_BETWEEN_LIVE_BLOCKS_MODULE,
            "test_after.py": RSS_AT_IMPORT_MODULE,
        },
        "--continue-on-collection-errors", "-s")
    output = result.stdout + result.stderr

    assert "2 passed, 2 errors" in output, output
    before, *later = _rss_readings(output)
    assert len(later) == 3, output
    assert max(later) < before + 64, (before, later)


def test_a_runaways_memory_is_released_once_it_is_reported(
    tmp_path: Path,
) -> None:
    """The report is the last thing that needs the runaway's data (#1451).

    Left alone, the failing frame's locals stay reachable through the
    traceback pytest keeps until the next test's call phase, and after that
    through a reference cycle the next full collection gets to -- tens of
    tests later, with the ceiling floating a budget higher meanwhile.
    """
    result = _run_inner(tmp_path, RELEASED_AFTER_RUNAWAY_PROBE, "--tb=line")
    output = result.stdout + result.stderr

    assert "test_allocates_without_bound" in output, output
    assert "1 failed, 2 passed" in output, output


def test_a_scoped_fixtures_runaway_is_released_and_still_reported(
    tmp_path: Path,
) -> None:
    """A cached fixture failure is the case that never self-heals.

    Releasing it must not cost the later users their report: the second
    test still errors as a ``MemoryError`` at the fixture's own line.

    Not a fence for the 3.12 ``f_locals`` resync: formatting that second
    report re-reads ``f_locals`` on the cleared frames, which resyncs them
    for free. The test-body probe above is the one that catches it.
    """
    result = _run_inner(
        tmp_path, RELEASED_AFTER_FIXTURE_RUNAWAY_PROBE, "--tb=short")
    output = result.stdout + result.stderr

    assert "ERROR at setup of test_second_user_of_the_fixture" in output, output
    assert output.count(RUNAWAY_ALLOCATION) >= 2, output
    assert "2 passed, 2 errors" in output, output


def test_the_debugger_still_gets_the_runaways_locals_under_pdb(
    tmp_path: Path,
) -> None:
    """``--pdb`` post-mortems the same frames; it must see them intact."""
    result = _run_inner(
        tmp_path, PDB_SEES_THE_LOCALS_PROBE,
        "--pdb", "--pdbcls=test_memory_probe:RecordingPdb")
    output = result.stdout + result.stderr

    assert "POST_MORTEM_LOCALS=['chunks']" in output, output
    assert "1 failed, 1 passed" in output, output


def _assert_has_the_whole_note(output: str) -> None:
    assert NOTE_START in output, output
    assert "can be the cause" in output, output
    assert "0.25 GiB" in output, output
    assert "GAIN_PYTEST_MEMORY_LIMIT_GB" in output, output
    assert "Thread stacks count against" in output, output
    assert re.search(r"threads of this process: [1-9]\d*\b", output), output
    assert re.search(
        r"soft limit of the stack size: ([\d.]+ MiB|unlimited)", output), output


@pytest.mark.parametrize("tb_style", ["auto", "line"])
def test_a_runaways_report_names_the_guard(
    tmp_path: Path, tb_style: str,
) -> None:
    result = _run_inner(tmp_path, RUNAWAY_TEST, f"--tb={tb_style}")

    _assert_has_the_whole_note(result.stdout)


def test_a_runaways_report_names_the_guard_under_xdist_and_in_junit(
    tmp_path: Path,
) -> None:
    """The report crosses from the worker, and CI reads the JUnit file."""
    result = _run_inner(
        tmp_path, RUNAWAY_TEST,
        "-p", "xdist", "-n", "1", "--junitxml=report.xml")
    junit = (tmp_path / "report.xml").read_text(encoding="utf-8")

    _assert_has_the_whole_note(result.stdout)
    _assert_has_the_whole_note(junit)
    assert junit.count(NOTE_START) == 1, junit


def test_a_unittest_method_gets_the_wider_bound_and_the_note(
    tmp_path: Path,
) -> None:
    result = _run_inner(tmp_path, UNITTEST_PROBE)

    # A bound that did not move is an error of the fixture's teardown.
    assert "= 1 failed in" in result.stdout, result.stdout
    assert result.stdout.count(NOTE_START) == 1, result.stdout


def test_an_expected_failure_does_not_name_the_guard(tmp_path: Path) -> None:
    result = _run_inner(tmp_path, XFAIL_PROBE, "--xfail-tb")

    assert "1 xfailed" in result.stdout, result.stdout
    # The text that would carry the note is on show.
    assert "= XFAILURES =" in result.stdout, result.stdout
    assert NOTE_START not in result.stdout, result.stdout


def test_a_duckdb_runaway_under_xdist_is_reported_and_names_the_guard(
    tmp_path: Path,
) -> None:
    """DuckDB's own error needs the recovery that a ``MemoryError`` gets.

    Without it pytest builds the report at the ceiling, and in some runs that
    fails with an ``INTERNALERROR`` that names no test (#2727).
    """
    result = _run_inner(
        tmp_path, DUCKDB_RUNAWAY_TEST, "-p", "xdist", "-n", "1")
    output = result.stdout + result.stderr

    assert "INTERNALERROR" not in output, output
    assert "1 failed, 1 passed" in output, output
    _assert_has_the_whole_note(output)


def test_each_report_of_a_cached_fixture_failure_has_the_note_once(
    tmp_path: Path,
) -> None:
    """pytest raises the same exception object again for the second user."""
    _run_inner(
        tmp_path, RELEASED_AFTER_FIXTURE_RUNAWAY_PROBE,
        "--junitxml=report.xml")
    junit = (tmp_path / "report.xml").read_text(encoding="utf-8")
    errors = re.findall(r"<error .*?</error>", junit, re.DOTALL)

    assert [text.count(NOTE_START) for text in errors] == [1, 1], errors


def test_importing_the_guard_does_not_import_duckdb() -> None:
    """The guard loads in every pytest process, and DuckDB maps a lot."""
    result = subprocess.run(
        [
            sys.executable, "-c",
            "import sys, tests.memory_guard; print('duckdb' in sys.modules)",
        ],
        cwd=CORE_DIR, capture_output=True, text=True,
        timeout=OUTER_TIMEOUT, check=True,
    )

    assert result.stdout.strip() == "False"


def test_the_root_conftest_loads_scipys_blas_pool() -> None:
    """No test module pays for that pool out of its own budget (#2799)."""
    result = subprocess.run(
        [
            sys.executable, "-c",
            "import sys, tests.conftest; print('scipy.linalg' in sys.modules)",
        ],
        cwd=CORE_DIR, capture_output=True, text=True,
        timeout=OUTER_TIMEOUT, check=True,
    )

    assert result.stdout.strip() == "True"
