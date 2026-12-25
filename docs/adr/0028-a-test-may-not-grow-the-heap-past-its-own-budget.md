# 28. A test may not grow the heap past its own budget

- **Status:** accepted
- **Date:** 2026-09-10
- **Issues:** [gain#1366](https://github.com/iossifovlab/gain/issues/1366)

## Context

A test that allocates without bound takes the whole machine with it. On
2026-09-10 one grew at ~1GB/s to 121GB and was kernel-OOM-killed four times in
a single morning on `piglet`, each time taking sshd and the developer's session
down with it (`Out of memory: Killed process ... (python) anon-rss:121550104kB`).
The cause was a `MagicMock()` standing in for an fsspec filesystem: the
unindexed VCF open consulted the manifest, `load_manifest` handed the mock file
object to `yaml.safe_load`, and yaml's encoding sniffer looped on
`stream.read()` forever, because a mock read never returns an empty chunk.

Nothing in the suite bounded it. This is the memory sibling of ADR 0004: there,
a test that stopped making progress destroyed its own evidence by consuming the
job timeout in silence; here, a test that allocates destroys its evidence by
being killed from outside the process — no traceback, no nodeid, and usually no
session left to read the log in.

A host-side cgroup cap now exists on `piglet` and `pooh`, but it protects those
two hosts only, and it still kills rather than reports. A guard that travels
with the repository protects every developer machine and CI — where, notably,
the `docker run` in the root `Jenkinsfile` passes no `--memory`, so a runaway in
CI grows until the *agent host* dies, not a bounded container.

### A flat ceiling cannot work

`RLIMIT_DATA` bounds `VmData`: the data segment plus private anonymous
mappings. That is address space, not resident memory, and the two diverge
enormously at import time. On a 32-core box:

| after | `VmData` | `VmRSS` | threads |
| --- | --- | --- | --- |
| interpreter start | 5 MB | 11 MB | 1 |
| `import numpy` | **1319 MB** | 27 MB | **32** |
| `import numpy`, `OPENBLAS_NUM_THREADS=1` | 79 MB | 27 MB | 1 |

numpy starts one OpenBLAS thread per core and each reserves ~40MB of address
space it never makes resident, so a flat 2GiB budget is two-thirds spent before
the first test runs — and the amount spent **scales with the core count of
whatever machine the suite lands on**. Armed that way the suite does not fail on
a runaway; it fails during *collection*, with `MemoryError` at 291MB of actual
resident memory. (`MALLOC_ARENA_MAX=2` was measured and changes nothing: these
are OpenBLAS's own reservations, not glibc arenas.)

### Measuring once at startup makes it a lifetime budget

`VmData` largely ratchets: lazily-created thread pools are never given back, and
what an allocator keeps in its arenas is not returned. Measured across
`core/tests/small` at `-n 5`:

| worker | tests | `VmData` at start | at end | growth |
| --- | --- | --- | --- | --- |
| gw0 | 1228 | 1452 MB | 4025 MB | 2573 MB |
| gw1 | 1088 | 1453 MB | 4019 MB | 2566 MB |
| gw2 | 1857 | 1452 MB | 3581 MB | 2129 MB |
| gw3 | 1840 | 1452 MB | 3599 MB | 2147 MB |
| gw4 | 1771 | 1452 MB | 4074 MB | 2622 MB |

Every worker grows 2.1-2.6GB over its life, so a 2GiB budget measured once at
startup is exhausted by ordinary work — and gets tighter with every test added.

The growth is not attributable to greedy tests. Charged per test protocol, the
largest single growth on each worker is 1024-1064MB, and it lands on a
different, unrelated test on each one — the signature of a one-time lazy import
or thread pool, not of the test that happened to trigger it. The runner-up on
every worker is 120MB or less, and the peak *resident* set of a worker over the
whole run is only 512-547MB.

## Decision

**`core/tests/memory_guard.py` re-arms `RLIMIT_DATA` before every test at
`VmData_now + budget`, where `budget` defaults to 2GiB and is overridable
through `GAIN_PYTEST_MEMORY_LIMIT_GB` (`0` disables). It is registered from
`pytest.ini`'s `addopts` as `-p tests.memory_guard`, beside the dask guard.**

The budget is therefore *what one test may add*, not a ceiling on the process.
That is both the intent — no unit test should need much memory — and the shape
of the failure being guarded, which was a single test growing without bound. It
is also the only version that stays correct as the suite grows: a lifetime
budget would have to be raised periodically by whoever happened to trip it.

2GiB is roughly double the largest growth any single test legitimately shows
(1064MB), and the whole of `core/tests/small` plus the top-level suites — 7896
tests at `-n 5` — passes under it with no `MemoryError`.

### The inheritance trap

Getting this right needs one non-obvious thing, and it is the part a later
reader is most likely to undo.

The guard refuses to *raise* a soft limit it does not recognise, so that a
deliberately stricter outer bound — a container, a cgroup, an outer test run —
is always respected. But rlimits are inherited by child processes, and an xdist
worker is a child of the controller. The controller imports almost nothing (it
collects, it does not run tests), so it arms a limit from a much smaller
`VmData` than any worker will have. Every worker then starts life under the
controller's ceiling, finds its own target above it, and — treating it as a
stricter outer bound — declines to move it.

The result is silent and total: the guard reports itself armed, while every
process that actually runs a test is pinned under a limit computed for a
process that does no work. In this suite that meant workers running under a
~3.5GB ceiling they exceed by ~600MB in normal operation, which surfaced as the
xdist controller dying with `INTERNALERROR ... assert not crashitem` (exit 3)
and *no failing test named*, because the `MemoryError` struck while pytest was
formatting the report for it.

So the guard publishes the limit it armed in an environment variable, and a
child treats an inherited soft limit matching that value as its own to move.
Anything else stays untouched. `tests/test_memory_guard.py` covers both halves
— the inherited-from-parent bound being raised, and a foreign bound still being
respected — because a token that is checked too loosely turns the whole refusal
into a no-op.

`setrlimit` failing, a non-Linux platform, and an unreadable `/proc` are all
silent no-ops — a best-effort guard must not be the thing that takes a run down.

### Why not the alternatives

- **`RLIMIT_AS`.** Strictly worse: it bounds all address space, so it breaks
  anything that reserves large virtual ranges without touching it — the JVM,
  torch, onnxruntime — and the numpy effect above would be larger still.
- **Pinning `OPENBLAS_NUM_THREADS=1`.** This does make a flat budget workable
  (79MB baseline, measured above), but it silently changes how every numeric
  test in the suite executes, to buy a number that measuring gives us for free.
  It also depends on winning an import race: the variable must be set before
  numpy loads, which is true at plugin *module import* but already false by
  `pytest_configure`.
- **An RSS watchdog thread.** Resident memory is what actually OOMs the host, so
  this is the theoretically better instrument, and no rlimit provides it
  (`RLIMIT_RSS` is unenforced on modern Linux). Not adopted because it costs a
  sampling thread in every worker and can only kill, not raise — which puts it
  back in the class of thing that destroys its own evidence.

## Consequences

- A runaway test is now a named failing test with a `MemoryError` traceback,
  serially and under `-n`, instead of an OOM kill. `tests/test_memory_guard.py`
  guards that by running a genuinely runaway test in a subprocess both ways.
- **Cumulative growth across a worker is deliberately not bounded.** A slow leak
  spread over many tests, each staying inside its own budget, is invisible here.
  Bounding it is what the ratchet measurement above rejects. The host-side
  cgroup cap remains the thing that bounds the machine.
- The ceiling floats upward with `VmData` rather than being fixed, and it is per
  process, so the machine-wide worst case is `(VmData_at_the_time + budget) ×
  workers`. Late in a `core/tests/small` run that is ~4.0GB + 2GiB per worker:
  ~30GB at CI's `-n 5`, ~195GB at a local `-n 32`.
- **A tripped bound is widened by one budget before the report is built**
  (amended 2026-09-14, [gain#1449](https://github.com/iossifovlab/gain/issues/1449)).
  The failing frame's locals stay pinned by the traceback pytest retains until
  the *next* test's call phase, so after a runaway the process sits at the
  ceiling through the next test's setup — where the re-arm has to open
  `/proc/self/status` before it can raise anything. That read is the allocation
  that fails there: `python-matrix #167` (3.14) errored the test *after* the
  runaway at setup with a bare `MemoryError` raised from the guard itself. How
  much headroom the runaway leaves is an accident of its chunk size — a 16 MiB
  chunk is mapped on its own and leaves up to 16 MiB unused under the ceiling
  when refused; chunks under glibc's 128 KiB mmap threshold fill the brk heap
  to the last byte and leave none, which makes the failure deterministic on
  3.14 (30/30) where 3.12 and 3.13 still find slack (0/30). So
  `pytest_runtest_makereport` (`tryfirst`, before pytest formats the report)
  adds a budget to the bound *already armed*, measuring nothing; the next
  re-arm measures again and settles the ceiling where it would have put it
  anyway. Measured with the no-headroom runaway on 3.14: a single runaway,
  three in a row, and one under `-n 2` all recover (`N failed, 1 passed`, 30/30,
  10/10, 10/10) where before the fix every later item errored. The earlier
  observation that several runaways cascade — later items erroring in setup and
  teardown, and under `-n` the controller dying with `INTERNALERROR` naming no
  test, the same signature the inheritance bug produced — was this mechanism,
  and a 256MB ballast released on `MemoryError` could not fix it because
  releasing the ballast is itself Python that runs after the failing
  allocation.
- **A runaway's frames are released once its report exists** (amended
  2026-09-14, [gain#1451](https://github.com/iossifovlab/gain/issues/1451)).
  Widening leaves the runaway's data itself in place, and how long it stays
  depends on who holds it. A runaway in a test body is pinned by
  `sys.last_traceback` until the next test's call phase, and after that by the
  exception → traceback → frame reference cycle until a full collection gets
  to it — measured at ~50 small tests later, so that case self-heals late
  rather than never. A runaway in a session- or module-scoped fixture is
  different: pytest caches the failure as `(exc, traceback)` on the fixture for
  the rest of its scope and re-raises it to every later user, which pinned
  240 MB through 400 following tests — one budget per such runaway for the
  rest of the worker, counted by every re-arm. So a `trylast`
  `pytest_exception_interact` clears the locals of every frame in the
  exception's cause/context chain. That hook fires for every failed phase
  after the report is built and — being `trylast` — after `--pdb` has
  post-mortemed the same frames, which is why it is not a wrapper around the
  report hook. The traceback itself stays, so a cached fixture failure still
  renders its source line for later users; only the values are gone. Two
  things a later reader will be tempted to simplify away: on 3.12
  `frame.clear()` alone frees nothing, because pytest read `f_locals` on every
  frame while formatting the report and there that materialises a dict stored
  on the frame which `clear()` leaves intact (RSS 486 → 486 MB); reading
  `f_locals` once more resyncs it from the emptied fast locals (→ 230 MB), and
  3.13+ keeps a proxy that clears its own cache. And a frame still executing
  refuses to be cleared with `RuntimeError`; that one is skipped, the rest of
  the chain still released. Measured right after the report, 16 MiB chunks:
  485 → 229 MB on 3.12 and 294 → 54 MB on 3.14 for a test-body runaway,
  469 → 229 MB for the session-fixture one, before the next test's setup.
  What returns to the OS is the allocator's business, not the guard's: with
  64 KiB chunks from the brk heap 3.12 gives it all back and 3.14 about half.
- **The guard recognises two more errors, and it names itself in the report**
  (amended 2026-12-23, [gain#2731](https://github.com/iossifovlab/gain/issues/2731)).
  A refused allocation is not always a `MemoryError`. DuckDB raises
  `duckdb.OutOfMemoryException`, which is not a subclass of `MemoryError`. A
  thread that gets no stack is a `RuntimeError` with the message
  `can't start new thread`. Linux counts thread stacks against `RLIMIT_DATA`,
  so many threads can use the budget with no large allocation. In
  [gain#2724](https://github.com/iossifovlab/gain/issues/2724), one DuckDB 2
  connection started 128 more threads than a DuckDB 1.5 connection and added
  about 1.3 GiB to `VmData`. Two connections went over the budget. The guard
  now widens the bound and releases the frames for all three errors. Without
  the wider bound, a DuckDB runaway under `-n 1` ended with an `INTERNALERROR`
  in 4 of 10 runs. The guard looks up the DuckDB class in `sys.modules`. It
  does not import `duckdb`, because each pytest process loads the guard, and
  the import alone took `VmData` to 272 MiB on a host with 32 cores.
  The report of such a failure has a note. The note gives the budget, the
  variable `GAIN_PYTEST_MEMORY_LIMIT_GB`, the count of threads and the soft
  limit of the stack size. It says that the guard *can be* the cause, because
  a test can raise these errors for a reason of its own. The note is absent
  when the bound in force is not a bound of the guard. The guard puts the note
  in the text of the failure and not in `report.sections`, because only that
  text reaches the JUnit file. The guard does not use `add_note()` on the
  exception for two reasons. pytest repeats the message of the exception in
  the JUnit file, so the file has such a note twice. pytest also raises a
  cached fixture failure again as the same object, so the notes pile up.
- **In collection the budget covers one test module** (amended 2026-12-24,
  [gain#2798](https://github.com/iossifovlab/gain/issues/2798)). Before this
  amendment, the bound that `pytest_configure` sets covered the whole
  collection, so the imports of all test modules shared one budget. Those
  imports start the thread pools of numpy, scipy and DuckDB, and the cost of
  the BLAS pools grows with the core count. At 40 CPUs, collection of the
  `core` tests needs 3967 MiB, and the bound was 3822 MiB. All three `core`
  cells of build 278 of `gain-python-matrix` died in collection on a host with
  40 cores. `pytest_make_collect_report` now measures `VmData` and sets the
  bound again before the import of each `pytest.Module`. A larger budget for
  collection was rejected: it fails again when a module adds a pool or a host
  has more cores.
  A collection that fails with an error of the limit also widens the bound by
  one budget. The next module needs this, because its re-arm reads
  `/proc/self/status`, and the read allocates. A module that fills its budget
  with small chunks leaves no memory for that read. The widening comes before
  pytest formats the report, because the format allocates too. With the
  widening after the report, Python 3.12 ended with an `INTERNALERROR` that
  names no module in 15 of 15 runs. pytest imports the module and formats the
  failure inside one hook, so code after the `yield` of a wrapper is too late.
  The guard therefore puts the widening in front of `collector.repr_failure()`.
  A module can also fill its budget and catch the `MemoryError` itself. Its
  collection then succeeds, and nothing widens the bound. pytest allocates
  after each import, also after the last one, and an error there ends the
  session. So the guard also sets the bound again after the import of each
  module. That re-arm can fail itself. The guard then catches the
  `MemoryError`, widens the bound and measures again.
  The data of a module that ran away at import is in its globals, and
  `frame.clear()` does not free those. Without a release, each such module adds
  one budget of resident memory: with a budget of 0.25 GiB, RSS was 268, 508 and
  748 MiB before modules 2, 3 and 4. The guard therefore runs a full garbage
  collection before the re-arm for the next module's import or the next test,
  but only after such a failure. The re-arm right after the failed import still
  counts the data of the runaway, and the later re-arm replaces that bound. The
  guard does not clear the globals, because an object that outlives the import
  can use them.
  One module that needs more than one budget still fails. The next amendment
  says when a host with many more cores can cause this failure.
- **The root `conftest.py` loads `scipy.linalg` before the guard measures**
  (amended 2026-12-25,
  [gain#2799](https://github.com/iossifovlab/gain/issues/2799)). SciPy has its
  own copy of OpenBLAS, so `scipy.linalg` starts a second pool of BLAS threads.
  Before [gain#2802](https://github.com/iossifovlab/gain/issues/2802),
  `import gain.grr` loaded `anndata`, `dask.array` and then `scipy.linalg`. The
  first module in collection that imported `gain.grr` paid for the whole pool.
  That module, `test_docs_annotators.py`, added 1616 MiB to `VmData` at 40 CPUs
  and 2576 MiB at 64 CPUs. Collection failed at 56 and at 64 CPUs.
  Since gain#2802, `import gain.grr` loads none of the three packages (ADR
  0033). The preload is still necessary, because some test modules import
  `anndata` at module level, and `anndata` loads `scipy.linalg`. Without the
  preload, the first of these modules pays for the whole pool.
  The root `conftest.py` now imports `scipy.linalg`. pytest loads that file
  before it calls `pytest_configure`, so the pool is in the first measurement
  and no module pays for it. The budget and the number of BLAS threads do not
  change, so each numeric test runs as before. The import is not in
  `tests.memory_guard`, because the child pytest runs in the tests of the guard
  load the guard and do not need SciPy.
  With the import, collection passed at 40, 56, 64 and 128 CPUs. Triage set
  these CPU counts with a fake count. The largest growth in one module was
  321 MiB at 40 CPUs, 513 MiB at 64 CPUs and 1031 MiB at 128 CPUs. This growth
  was about 8 MiB for each CPU, so it can still use up a budget on a host with
  many more than 128 CPUs. All figures of this amendment are from before
  gain#2802, and nobody measured them again after it.
- Re-arming costs one `/proc/self/status` read and one `setrlimit` per test,
  and two of each per test module.
  Against ~7900 items it is not visible in the suite's wall time (74s at `-n 5`).
- Child processes inherit the limit. That is usually right — a runaway in a
  task-graph subprocess is still a runaway — but a test that deliberately shells
  out to something memory-hungry inherits a bound it did not ask for. None exist
  today; the escape hatch is the environment variable.
- The window before the first `pytest_configure` — importing the root
  `conftest.py` itself — is not covered. An import-time runaway is still an OOM
  kill.
- The guard is `core`-only, matching ADR 0004's scope. `web_api` and
  `spliceai_annotator` are unbounded and un-faulthandled; that gap is filed
  separately.
