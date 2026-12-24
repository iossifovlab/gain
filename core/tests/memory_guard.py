"""Bound a test process's heap so a runaway cannot OOM the host (#1366).

A single test that allocates without bound takes the whole machine with it.
On 2026-09-10 one grew at ~1GB/s to 121GB and was kernel-OOM-killed four
times in a morning, each time killing sshd and the developer's session with
it: a ``MagicMock()`` standing in for an fsspec filesystem handed
``yaml.safe_load`` a mock file object, and yaml's encoding sniffer looped on
``stream.read()`` because a mock read never returns an empty chunk.  Nothing
in the suite bounded it.

This arms ``RLIMIT_DATA`` so the offending allocation raises ``MemoryError``
at the line that made it, with a traceback and a nodeid, instead of the
kernel killing the process from the outside.  It is the memory counterpart of
the hang diagnostic in ``pytest.ini`` (ADR 0004): both turn a run that
destroys its own evidence into a named failing test.

The bound is re-armed before every test at ``VmData_now + budget``, so the
budget is what one *test* may add rather than an absolute ceiling.  In
collection it is re-armed before the import of every test module, so there the
budget is what one *module* may add (#2798).  See
``docs/adr/0028-a-test-may-not-grow-the-heap-past-its-own-budget.md`` for why
``RLIMIT_DATA`` and not ``RLIMIT_AS`` or an RSS watchdog, and why a measured
budget beats a flat number.

The moment a phase raises ``MemoryError`` the bound is also *widened* by one
budget, before pytest builds the report (#1449).  The runaway's frame stays
pinned by the traceback until the next test's call phase, so the process sits
at the ceiling through the next test's setup -- and the re-arm there has to
open ``/proc`` before it can raise anything, which is exactly the allocation
that fails.  Widening from the bound already known needs no read.  A module
that trips the bound at import gets the same widening, for the next module.

DuckDB's ``OutOfMemoryException`` and Python's refusal to start a thread are
the same trip under other names, so they get the same treatment.  The report
of each names this guard, its budget and the variable that changes it, because
the bare error reads like a machine short of RAM (#2731).

Once the report exists the runaway's frames are *released* (#1451): their
locals are cleared, so the data goes back to the allocator right away instead
of at the next full collection -- or, for a scoped fixture whose failure
pytest caches for the rest of its scope, never.  The data of a module that ran
away at import is in its globals, which no frame owns.  So a full collection
frees it, before the re-arm for the next module's import or the next test
(#2798).  The re-arm right after the failed import still counts that data; the
later one replaces its bound.

Registered from ``pytest.ini``'s ``addopts`` (``-p tests.memory_guard``),
alongside the dask guard.
"""
import contextlib
import gc
import os
import resource
import sys
import traceback
from collections.abc import Generator, Iterator

import pytest

#: Budget in GiB that any one test, or the import of any one test module, may
#: add to the memory already mapped when it starts. ``0`` disables the guard
#: entirely.
BUDGET_ENV_VAR = "GAIN_PYTEST_MEMORY_LIMIT_GB"

#: Ownership token, carrying the limit this guard last armed. rlimits are
#: inherited across ``fork``/``exec``, so an xdist worker starts life under
#: the *controller's* limit -- armed from the controller's much smaller
#: VmData, since it never imports the test modules. Without a way to tell
#: that bound apart from a deliberately stricter outer one, the worker
#: refuses to raise it and runs the whole session under a ceiling meant for
#: a process that does no work. Passing the value through the environment is
#: what lets a child recognise its parent's bound as this guard's own.
OWNED_ENV_VAR = "_GAIN_PYTEST_MEMORY_GUARD_ARMED"
DEFAULT_BUDGET_GB = 2.0

#: What Python says when the system refuses a new thread.
NO_NEW_THREAD = "can't start new thread"

_GIB = 1 << 30
_MIB = 1 << 20

# Single-assignment holder (pylint reads a reassigned module-level name as a
# mis-cased constant), so tests can assert on what was actually armed rather
# than on the guard merely having run.
_ARMED: dict[str, int | None] = {"baseline": None, "limit": None}

# Whether a module ran away at import since the last full collection.
_RUNAWAY_MODULE: dict[str, bool] = {"pending": False}


def armed_limit() -> int | None:
    """Return the soft ``RLIMIT_DATA`` this guard set, or None if it did not."""
    return _ARMED["limit"]


def armed_baseline() -> int | None:
    """Return the ``VmData`` baseline the budget was measured from."""
    return _ARMED["baseline"]


def budget_bytes() -> int:
    """Return the configured budget in bytes; ``0`` means the guard is off."""
    raw = os.environ.get(BUDGET_ENV_VAR)
    gb = DEFAULT_BUDGET_GB if raw is None or raw == "" else float(raw)
    return 0 if gb <= 0 else int(gb * _GIB)


def read_vm_data_bytes() -> int | None:
    """Return this process's ``VmData``, or None where /proc does not say.

    ``VmData`` is the quantity ``RLIMIT_DATA`` bounds -- the data segment plus
    private anonymous mappings -- which is *not* resident memory.  Reading it
    here is what lets the budget be a budget rather than a guess.
    """
    return read_proc_status_bytes("VmData")


def read_proc_status_bytes(field: str) -> int | None:
    """Return a ``kB`` field of ``/proc/self/status`` in bytes, or None."""
    value = _read_proc_status(field)
    try:
        return None if value is None else int(value) * 1024
    except ValueError:
        return None


def _read_proc_status(field: str) -> str | None:
    """Return the first word of a ``/proc/self/status`` field, or None."""
    try:
        with open("/proc/self/status", encoding="utf-8") as status:
            for line in status:
                if line.startswith(f"{field}:"):
                    return line.split()[1]
    except (OSError, ValueError, IndexError):
        return None
    return None


def pytest_configure() -> None:
    """Arm a first bound, for what pytest does before it imports a module.

    ``pytest_make_collect_report()`` sets the bound again for each module.

    Declared without ``config``: pluggy passes a hook only the arguments its
    signature asks for, and this one needs none.
    """
    _arm()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    """Give each test module a budget, and recover from one that trips it.

    pytest imports a module inside the ``yield``, so the bound is set before
    it.

    A failure has to widen the bound before pytest formats the report, for
    the reasons in ``pytest_runtest_makereport``.  Here pytest does both
    inside the ``yield``, and ``repr_failure()`` is the first thing it calls
    after the failure.  So the widening goes in front of that method.

    A module that swallows its own runaway has no failure to widen for.  So
    the bound is set again after the import too: pytest allocates before the
    next one, and also after the last one.
    """
    is_module = isinstance(collector, pytest.Module)
    if is_module:
        _free_runaway_modules()
        _arm_in_collection()
    render = collector.repr_failure

    def widen_and_render(
        excinfo: pytest.ExceptionInfo[BaseException],
    ) -> object:
        if _runaway_of(excinfo) is not None:
            _widen()
            _RUNAWAY_MODULE["pending"] = True
        return render(excinfo)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(collector, "repr_failure", widen_and_render)
        report = yield
        if is_module:
            _arm_in_collection()
        return report


def pytest_runtest_setup() -> None:
    """Re-measure and re-arm, so the budget is *per test*.

    ``VmData`` is a high-water mark that only ratchets: memory a test frees
    stays mapped in the allocator's arenas, and lazily-created thread pools
    are never given back.  Measured over ``core/tests/small`` at ``-n 5``, a
    worker starts at ~1450MB and ends at 3581-4074MB -- 2.1-2.6GB of growth
    that no single test is responsible for.  A budget measured once at
    startup is therefore a *lifetime* budget for the worker, and gets tighter
    every time the suite grows a test.

    Re-arming here makes the budget mean what it says: how much one test may
    add.  That is both the intent -- no unit test should need much memory --
    and the shape of the failure being guarded, which was a single test
    growing without bound.
    """
    _free_runaway_modules()
    _arm()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Widen the bound the moment a phase trips it, and say so in the report.

    The widening comes before the ``yield``, so before pytest formats the
    report: formatting allocates too, and under ``-n`` a ``MemoryError`` there
    kills the worker with ``INTERNALERROR`` and names no test.

    The note goes on the finished report rather than on the exception.  pytest
    re-raises a cached fixture failure as the same object for every later
    user, so a note added to it would pile up (#2731).

    The error of a ``unittest.TestCase`` method reaches ``call`` only inside
    the ``yield``, where pytest's own hook puts it.  So its bound is widened
    after the report, still in time for the next test's setup.
    """
    widened = _runaway_of(call.excinfo) is not None
    if widened:
        _widen()
    report = yield
    if _runaway_of(call.excinfo) is None:
        return report
    if not widened:
        _widen()
    if report.failed:
        _add_note(report)
    return report


@pytest.hookimpl(trylast=True)
def pytest_exception_interact(call: pytest.CallInfo[object]) -> None:
    """Release a runaway's frames once nothing needs them any more.

    pytest calls this for every failed phase after the report is built --
    and after ``--pdb`` has run its post-mortem on the same frames, which is
    why ``trylast`` and not a wrapper around the report hook (#1451).
    """
    runaway = _runaway_of(call.excinfo)
    if runaway is not None:
        _release_frames(runaway)


def _runaway_of(
    excinfo: pytest.ExceptionInfo[BaseException] | None,
) -> BaseException | None:
    """Return the exception that tripped the guard, if one did.

    That is one raised from an error that the bound can cause -- as itself or
    as the cause or context of what surfaced -- while the guard is switched on
    at all.
    """
    if excinfo is None or budget_bytes() == 0:
        return None
    exc = excinfo.value
    if any(_can_come_from_the_bound(e) for e in _exception_chain(exc)):
        return exc
    return None


def _can_come_from_the_bound(exc: BaseException) -> bool:
    """Say whether ``exc`` is what a refused allocation looks like (#2731).

    DuckDB reports one with its own class, which is no ``MemoryError``.  That
    class is looked up rather than imported: this module loads in every pytest
    process, and importing DuckDB maps a thread pool.  A process that never
    imported it cannot raise its error.

    A thread that finds no room for its stack is a bare ``RuntimeError``, so
    only its message tells it apart.  That is read from ``args``: ``str()`` can
    run code of the test, and an error out of a hook ends the whole session.
    """
    if isinstance(exc, MemoryError):
        return True
    duckdb_error = getattr(
        sys.modules.get("duckdb"), "OutOfMemoryException", None)
    if isinstance(duckdb_error, type) and isinstance(exc, duckdb_error):
        return True
    if not isinstance(exc, RuntimeError) or len(exc.args) != 1:
        return False
    message = exc.args[0]
    return isinstance(message, str) and message == NO_NEW_THREAD


def _add_note(report: pytest.TestReport) -> None:
    """Name this guard in the text of a failure that it can have caused.

    In that text, and not in ``report.sections``, so that the note reaches
    the JUnit file as well as the console.  Nothing is added when the bound
    in force is someone else's.
    """
    if _own_limits() is None:
        return
    # Every failure that pytest renders from an exception has this method;
    # the attribute is typed wider than that.
    add_section = getattr(report.longrepr, "addsection", None)
    if add_section is not None:
        add_section("memory guard", _note())


def _note() -> str:
    """Say what the guard limits, by how much, and what counts against it.

    It says "can be", because a test can raise the same errors for a reason
    of its own.
    """
    lines = [
        "tests.memory_guard limits RLIMIT_DATA for each test.",
        "This limit can be the cause of the failure.",
        f"budget of one test: {budget_bytes() / _GIB:g} GiB",
        f"variable that changes the budget: {BUDGET_ENV_VAR}",
        "Thread stacks count against the limit.",
    ]
    threads = _count_threads()
    if threads is not None:
        lines.append(f"threads of this process: {threads}")
    lines.append(f"soft limit of the stack size: {_stack_size()}")
    return "\n".join(lines)


def _count_threads() -> int | None:
    """Return the number of threads of this process, or None if unknown."""
    try:
        value = _read_proc_status("Threads")
        return None if value is None else int(value)
    except (MemoryError, ValueError):
        # The note is an extra; it must not cost the failure its report.
        return None


def _stack_size() -> str:
    soft, _hard = resource.getrlimit(resource.RLIMIT_STACK)
    if soft == resource.RLIM_INFINITY:
        return "unlimited"
    return f"{soft / _MIB:g} MiB"


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    """Yield ``exc`` and what it was raised from, cause before context."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        yield current
        seen.add(id(current))
        current = current.__cause__ or current.__context__


def _release_frames(exc: BaseException) -> None:
    """Drop the locals of every frame in ``exc``'s traceback chain.

    The traceback itself stays: line numbers and source still render, only
    the values are gone.  A frame that is still executing refuses to be
    cleared; that one is left alone.  (A suspended generator's frame refuses
    too from 3.13 on; 3.12 closes the generator instead.  Nothing in pytest's
    own machinery leaves one in a ``MemoryError``'s traceback.)

    Clearing is not enough on 3.12: pytest read ``f_locals`` on every frame
    while formatting the report, and there that materialises a dict stored on
    the frame which ``clear()`` leaves intact.  Reading it once more resyncs
    it from the emptied fast locals.  3.13+ keeps a proxy instead and clears
    its own cache.
    """
    for current in _exception_chain(exc):
        for frame, _lineno in traceback.walk_tb(current.__traceback__):
            try:
                frame.clear()
            except RuntimeError:
                continue
            _ = frame.f_locals


def _free_runaway_modules() -> None:
    """Free the globals of the modules that ran away at import, if any did.

    pytest has dropped the failure by now, so only reference cycles hold them.
    A full collection rather than ``clear()`` on the globals: an object that
    outlives the failed import may still use them.
    """
    if _RUNAWAY_MODULE["pending"]:
        _RUNAWAY_MODULE["pending"] = False
        gc.collect()


def _arm_in_collection() -> None:
    """Re-arm from the collection hook, where an error would end the session.

    A module that fills its budget and swallows the ``MemoryError`` is
    collected without a failure.  So nothing has widened the bound, and the
    read of ``/proc`` can fail here.  When it fails again after the widening,
    the bound is not this guard's, and collection goes on under it as it is.
    """
    try:
        _arm()
    except MemoryError:
        _widen()
        with contextlib.suppress(MemoryError):
            _arm()


def _widen() -> None:
    """Add a budget to our own bound without measuring anything.

    Reading ``/proc/self/status`` is the allocation that fails at the
    ceiling, so this works from the soft limit already armed instead.  The
    re-arm for the next test or module measures again and settles the ceiling
    where it would have put it anyway.
    """
    limits = _own_limits()
    if limits is None:
        return
    soft, hard = limits
    limit = soft + budget_bytes()
    if hard != resource.RLIM_INFINITY and hard < limit:
        return
    try:
        resource.setrlimit(resource.RLIMIT_DATA, (limit, hard))
    except (OSError, ValueError):
        return
    _ARMED["baseline"] = soft
    _ARMED["limit"] = limit
    os.environ[OWNED_ENV_VAR] = str(limit)


def _arm() -> None:
    budget = budget_bytes()
    if budget == 0:
        return
    if not sys.platform.startswith("linux"):
        # RLIMIT_DATA is not reliably enforced elsewhere (notably macOS).
        # CI and the developer boxes that OOM are Linux; the rest is a no-op
        # rather than a false sense of a bound.
        return

    baseline = read_vm_data_bytes()
    if baseline is None:
        return

    limit = baseline + budget
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    except (OSError, ValueError):
        return

    # Never raise an inherited bound: a lower one (a container, a cgroup, an
    # outer test run) is someone deliberately being stricter than us. A bound
    # this guard armed -- here or in the parent we were forked from -- is the
    # exception; moving that one along is the whole point of re-arming.
    if hard != resource.RLIM_INFINITY and hard < limit:
        return
    if (soft != resource.RLIM_INFINITY
            and soft < limit
            and not _is_our_own(soft)):
        return

    try:
        resource.setrlimit(resource.RLIMIT_DATA, (limit, hard))
    except (OSError, ValueError):
        # Best-effort by design; a kernel or sandbox that refuses the call
        # must not take the test run down with it.
        return

    _ARMED["baseline"] = baseline
    _ARMED["limit"] = limit
    os.environ[OWNED_ENV_VAR] = str(limit)


def _own_limits() -> tuple[int, int] | None:
    """Return the soft and hard limit in force, or None if not this guard's."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    except (OSError, ValueError):
        return None
    if soft == resource.RLIM_INFINITY or not _is_our_own(soft):
        return None
    return soft, hard


def _is_our_own(soft: int) -> bool:
    """Say whether ``soft`` is a bound this guard armed, here or in a parent."""
    if soft == _ARMED["limit"]:
        return True
    inherited = os.environ.get(OWNED_ENV_VAR)
    if inherited is None:
        return False
    try:
        return int(inherited) == soft
    except ValueError:
        return False
