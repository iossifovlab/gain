# pylint: disable=W0621,C0114,C0116,C0415,W0212,W0613
# ruff: file-ignore[private-member-access]
# SLF001, ruff's twin of the W0212 above: helpers shared by the test modules
# reach protocol internals (the ``.state`` path) that the modules may.

import contextlib
import functools
import gzip
import hashlib
import http.server
import itertools
import logging
import os
import pathlib
import shutil
import textwrap
import threading
from collections.abc import Callable, Generator, Iterable, Iterator
from importlib import metadata
from typing import Any, ClassVar
from unittest import mock

import gain
import gain.templates
import pytest
import pytest_mock
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.cli_manifest import _create_contents_db
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadOnlyProtocol,
    FsspecReadWriteProtocol,
    FsspecRepositoryProtocol,
)
from gain.genomic_resources.genomic_scores import AlleleScore, PositionScore
from gain.genomic_resources.repository import (
    GenomicResource,
    GenomicResourceProtocolRepo,
)
from gain.genomic_resources.repository_factory import (
    build_resource_implementation,
)
from gain.genomic_resources.repository_ids import (
    GR_CONF_FILE_NAME,
    GR_CONTENTS_FILE_NAME,
    GR_INDEX_FILE_NAME,
    GR_SQLITE_META_FILE_NAME,
)
from gain.genomic_resources.repository_manifest import ResourceFileState
from gain.genomic_resources.testing import (
    build_filesystem_test_protocol,
    build_http_test_protocol,
    build_inmemory_test_protocol,
    convert_to_tab_separated,
    copy_proto_genomic_resources,
    s3_test_protocol,
    setup_directories,
)
from gain.genomic_resources.testing.builders import ResourceBuilder, a_grr
from gain.genomic_resources.testing.table_score_builder import a_position_score
from gain.genomic_resources.testing.vcf_info_score_builder import (
    VcfInfoScoreBuilder,
)

from tests.small.templates.conftest import make_entry_point

logger = logging.getLogger(__name__)


@pytest.fixture(scope="session")
def alabala_gz() -> bytes:
    return gzip.compress(b"alabala")


@pytest.fixture
def content_fixture(alabala_gz: bytes) -> dict[str, Any]:
    demo_gtf_content = "TP53\tchr3\t300\t200"

    return {
        "one": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "alabala",
            "data.txt.gz": alabala_gz,
        },
        "sub": {
            "two": {
                GR_CONF_FILE_NAME: "",
            },
            "two(1.0)": {
                GR_CONF_FILE_NAME: "type: gene_models\nfile: genes.gtf",
                "genes.gtf": demo_gtf_content,
            },
        },
        "three(2.0)": {
            GR_CONF_FILE_NAME: "",
            "sub1": {
                "a.txt": "a",
            },
            "sub2": {
                "b.txt": "b",
            },
        },
        "xxxxx-genome": {
            "genomic_resource.yaml": "type: genome\nfilename: chr.fa",
            "chr.fa": convert_to_tab_separated(
                """
                    >xxxxx
                    NNACCCAAAC
                    GGGCCTTCCN
                    NNNA
                """),
            "chr.fa.fai": "xxxxx\t24\t7\t10\t11\n",
        },
    }


@pytest.fixture
def fsspec_proto(
    content_fixture: dict[str, Any],
    tmp_path: pathlib.Path,
    grr_scheme: str,
    mocker: pytest_mock.MockerFixture,
) -> Generator[FsspecRepositoryProtocol, None, None]:

    root_path = tmp_path
    setup_directories(root_path, content_fixture)

    if grr_scheme == "file":
        yield build_filesystem_test_protocol(root_path)
        return

    if grr_scheme == "s3":
        mocker.patch.dict(os.environ, {
            "AWS_SECRET_ACCESS_KEY": "minioadmin",
            "AWS_ACCESS_KEY_ID": "minioadmin",
        })
        proto = s3_test_protocol()
        copy_proto_genomic_resources(
            proto,
            build_filesystem_test_protocol(root_path))
        yield proto
        return

    if grr_scheme == "inmemory":
        yield build_inmemory_test_protocol(content=content_fixture)
        return

    if grr_scheme == "http":
        with build_http_test_protocol(root_path) as http_proto:
            yield http_proto
        return

    raise ValueError(f"unexpected protocol scheme: <{grr_scheme}>")


@pytest.fixture
def s3_enabled(request: pytest.FixtureRequest) -> None:
    """Skip unless the run was started with ``--enable-s3-testing``.

    For tests that speak to the s3 protocol directly rather than through
    the ``grr_scheme`` parametrization -- what they cover is s3-specific,
    not a behaviour every scheme shares -- so they need the same gate the
    parametrization applies, applied by hand.
    """
    if not request.config.getoption("enable_s3"):
        pytest.skip("S3 testing not enabled")


#: Run a callable in N threads whose starts are aligned by a barrier, and
#: return ``(results, errors)``. See the ``run_in_threads`` fixture.
RunInThreads = Callable[..., tuple[list[Any], list[BaseException]]]


# This does not catch a check-then-act race on a memo: 8 threads x 25
# rounds pass against unfixed code (gain#458). For that, swap the lock
# for a one-shot wrapper whose __exit__ fires the racing call.
@pytest.fixture
def run_in_threads() -> RunInThreads:
    """Run a callable concurrently in several threads, starts aligned.

    The barrier is what makes a check-then-populate race reproducible rather
    than merely likely: every thread is released into ``work`` at the same
    moment. Every thread is joined with a timeout and its liveness asserted,
    so a lock-ordering regression fails the test loudly instead of hanging
    the suite.
    """

    def run(
        work: Callable[[], Any],
        threads_count: int = 8,
        timeout: float = 60.0,
    ) -> tuple[list[Any], list[BaseException]]:
        barrier = threading.Barrier(threads_count)
        guard = threading.Lock()
        results: list[Any] = []
        errors: list[BaseException] = []

        def target() -> None:
            # pylint: disable=broad-exception-caught
            try:
                barrier.wait()
                result = work()
            except BaseException as exc:  # ruff: ignore[blind-except]
                with guard:
                    errors.append(exc)
            else:
                with guard:
                    results.append(result)

        # Daemon threads on purpose: a thread stuck on a lock would otherwise
        # keep the interpreter alive at exit and hang the whole suite long
        # after this test has already reported its failure.
        threads = [
            threading.Thread(target=target, daemon=True)
            for _ in range(threads_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=timeout)
            assert not thread.is_alive(), \
                "thread did not finish in time -- deadlock?"

        return results, errors

    return run


def overlap_two_opens(
    target: object, attr: str, work: Callable[[], Any],
    *, fake_result: Any = None,
) -> None:
    """Run ``work`` on two threads whose library opens are forced to overlap.

    For a process-global save/suppress/restore bracket around a library open
    -- fd 2 for libBigWig, htslib's verbosity level for pysam -- two brackets
    that overlap strand the global: the second thread saves the FIRST one's
    suppressed value as its "previous" and restores *that* last. ``target.attr``
    (``pyBigWig.open``, ``pysam.TabixFile``, ...) is patched for the duration
    with a stand-in that returns ``fake_result`` and choreographs the two
    calls; ``work`` is whatever reaches that open. The patch is undone before
    returning, so the caller's probe gets the real library.

    The interleaving is FORCED rather than raced for. Thread two is started
    only once thread one is known to be inside the open, and thread one is
    held there until thread two has entered it too -- so thread two saves
    the suppressed value -- and thread two then waits for thread one to
    RETURN before it leaves, so it is the one that restores last. Left to
    chance this reproduces only sometimes: which thread restores last is a
    scheduling accident, and the same test passed and then failed on
    consecutive runs before it was pinned this way.

    Thread one's wait is bounded because on CORRECT code thread two never
    enters the open at all -- it blocks on the lock, which is the fix -- so
    the wait must end by itself rather than deadlock. It is kept short by
    waiting for thread two to REACH the call first: once that is known, the
    only remaining gap is the microseconds thread two would need to get
    inside were it not blocked, so the bound covers scheduling jitter rather
    than thread start-up. Waiting for entry directly would have to cover
    both and would be paid in full on every green run.

    Asserts only that both threads finished; what the overlap did to the
    global is for the caller to assert, on the consequence.
    """
    first_inside = threading.Event()
    first_done = threading.Event()
    second_started = threading.Event()
    second_inside = threading.Event()
    counter = itertools.count()

    def fake_open(*_args: Any, **_kwargs: Any) -> Any:
        if next(counter) == 0:
            first_inside.set()
            assert second_started.wait(timeout=10.0), "second thread stalled"
            second_inside.wait(timeout=0.25)
        else:
            second_inside.set()
            # Outlast the first thread's restore, so this one -- holding the
            # suppressed value as its "previous" -- is the one that restores
            # last. Immediate on correct code, where the first is long done.
            first_done.wait(timeout=10.0)
        return fake_result

    def run(*, second: bool = False) -> None:
        if second:
            # Set BEFORE the call, so the wait above covers only the gap
            # between reaching the open and being inside it.
            second_started.set()
        try:
            work()
        finally:
            if not second:
                first_done.set()

    with mock.patch.object(target, attr, side_effect=fake_open):
        first = threading.Thread(target=run, daemon=True)
        first.start()
        assert first_inside.wait(timeout=5.0), "first thread never opened"
        second = threading.Thread(
            target=run, kwargs={"second": True}, daemon=True)
        second.start()
        first.join(timeout=30.0)
        second.join(timeout=30.0)
        assert not first.is_alive()
        assert not second.is_alive()


#: Resource ids of the small repository ``setup_small_repo`` lays out, and
#: that the ``read_only_proto`` / ``read_write_proto`` fixtures serve. Shared
#: by the two modules covering the resource memo's concurrency and
#: invalidation semantics (#458, #513): they need the identical repository,
#: and keeping two copies of the setup is how one of them silently drifted
#: into needing an FTS index the other did not build.
SMALL_REPO_RESOURCE_IDS = ("one", "two", "three")

#: The files ``content_fixture``'s ``one`` resource publishes, in manifest
#: order. Pinned rather than derived because the tests that use it assert a
#: per-file cost, and a resource that quietly lost its files would make those
#: assertions vacuous rather than failing. Shared by the four modules
#: covering what a sync must not spend -- three on the download (re-reading
#: the md5 (#865), re-stating the stat (#936), probing directories (#1042))
#: and one on the cache verdict for a file it keeps (#1039) -- for the reason
#: above: a second copy of one list is how the first of them would silently
#: stop describing the fixture. Assert it through
#: :func:`assert_published_one` rather than by hand.
ONE_RESOURCE_FILES = ["data.txt", "data.txt.gz", "genomic_resource.yaml"]

#: The filesystem operations that ask the store about a path without moving
#: any of its bytes -- what a per-file budget counts. Shared for the reason
#: :data:`ONE_RESOURCE_FILES` is: an operation added to one copy of this
#: tuple and not to the other is how a budget stops noticing the call that
#: regressed. Pass it to :func:`record_filesystem_calls`.
METADATA_OPERATIONS = ("info", "exists", "modified", "ls")

#: What a budget on a ``.state`` key counts: the metadata operations plus
#: the ``open`` that moves its bytes. The read is the call that matters
#: there -- by raising, it also reports a state that is not there -- and
#: :data:`METADATA_OPERATIONS` leaves it out because the stored file's
#: budgets must not count the bytes its md5 is read from. Shared for the
#: reason that tuple is.
STATE_OPERATIONS = (*METADATA_OPERATIONS, "open")

#: The file of ``content_fixture``'s ``one`` resource a cache verdict's
#: budgets are asserted over -- what it asks about the stored file (#1039)
#: and about its ``.state`` (#1083). One file rather than all three: the
#: budget is per file and identical for each, and naming one keeps the
#: arrangement -- the state that has to be removed or spoiled -- readable.
CACHED_FILE = "data.txt"

#: What is asked about a stored file whose recorded state is current, per
#: ``grr_full`` scheme -- by a manifest build and by a cache verdict alike,
#: since each judges the state on the stat it opens with (gain#1659). On s3
#: the state carries a change token and that stat carries the same one, so
#: nothing is left to ask. The local filesystem has no tokens: the state is
#: judged by size and modification time, and the time is not read out of
#: the stat (see ``_StoredFileStat``). Sorted, as :func:`calls_for`'s
#: output is compared.
CURRENT_STATE_BUDGET = {
    "file": ["info", "modified"],
    "s3": ["info"],
}


def forget_the_recorded_state(
    proto: FsspecReadWriteProtocol, resource: GenomicResource,
    name: str = CACHED_FILE,
) -> None:
    """Remove ``name``'s ``.state``, leaving the file itself."""
    proto.filesystem.rm(
        proto._get_resource_file_state_path(resource, name))


@pytest.fixture
def download_dest(
    grr_scheme: str, tmp_path: pathlib.Path,
) -> FsspecReadWriteProtocol:
    """An empty read-write destination on the scheme under test.

    One branch per read-write scheme, and an unknown scheme raises rather
    than falling through to a local protocol -- the same enumeration
    discipline ``fsspec_proto`` above keeps, and for a sharper reason
    here. ``test_grr_scheme_parametrization`` exists to hold the
    ``grr_rw`` set honest against the markers; a silent fallthrough would
    hand every test parametrized on a newly added scheme a ``file``
    protocol and pass, defeating that guard one layer down.

    Empty because the tests that ask for it measure a *first* download; a
    destination that already held the resource would take the cache
    branch and copy nothing.
    """
    if grr_scheme == "s3":
        return s3_test_protocol()
    if grr_scheme == "inmemory":
        return build_inmemory_test_protocol({})
    if grr_scheme == "file":
        dest_root = tmp_path / "dest"
        dest_root.mkdir()
        return build_filesystem_test_protocol(dest_root)

    raise ValueError(f"unexpected read-write scheme: <{grr_scheme}>")


@contextlib.contextmanager
def record_filesystem_calls(
    proto: FsspecReadWriteProtocol,
    operations: Iterable[str],
) -> Iterator[list[tuple[str, str]]]:
    """Log every call in ``operations`` made inside the block, as (op, path).

    Only the outermost call is logged -- see the re-entrancy guard.

    Wrapped on the filesystem the protocol was handed, which ADR 0021
    names as the protocol's real contract boundary -- the same seam the
    fault tests inject at, here reading rather than writing. Counting
    anywhere higher would count the protocol's own vocabulary instead of
    the round trips, which is the thing that costs.

    ``test_s3_test_protocol_population`` records the same shape one layer
    down, at ``AioBaseClient._make_api_call`` -- actual HTTP requests
    rather than protocol calls. That is the sharper instrument and the
    s3-only one; this counts what the protocol asks for, on every
    scheme, which is what a per-field fetch would regress.

    Shared rather than copied per module for the reason
    :data:`ONE_RESOURCE_FILES` is: the re-entrancy guard below is the
    whole correctness of the count, and a second copy of it is how one
    of its consumers would drift into counting a different thing.

    ``mock.patch.object``, not ``monkeypatch.setattr``, because of what
    the wrapped object can be. On the ``inmemory`` scheme
    ``proto.filesystem`` is fsspec's process-global ``MemoryFileSystem``,
    shared with every other in-memory protocol for the whole session.
    Patching an *instance* attribute that is really inherited from the
    class is the case the two libraries treat differently: monkeypatch's
    undo puts the class's bound method back as a permanent instance
    attribute, where ``patch.object`` deletes what was never there and
    leaves the singleton as it found it.

    Note also that on that scheme the recorder cannot attribute a call
    to one protocol: a source and a destination built in the same test
    *are* the same filesystem object, so both protocols' calls land in
    one log and share the one re-entrancy flag. Callers therefore filter
    by path -- see :func:`calls_for` -- and a caller wanting a total
    rather than a per-path count would need to say which scheme it means.
    """
    calls: list[tuple[str, str]] = []
    filesystem = proto.filesystem
    inside = False

    def wrap(operation: str, inner: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(path: str, *args: Any, **kwargs: Any) -> Any:
            nonlocal inside
            if inside:
                # A call one of these makes for itself, not one the
                # protocol asked for: fsspec's local ``modified`` and
                # ``exists`` are both ``info`` underneath, and
                # ``makedirs`` is ``mkdir``, so counting the inner call
                # would make the number a property of the backend rather
                # than of what the protocol requested.
                return inner(path, *args, **kwargs)
            calls.append((operation, str(path)))
            inside = True
            try:
                return inner(path, *args, **kwargs)
            finally:
                inside = False
        return wrapped

    with contextlib.ExitStack() as patches:
        for operation in operations:
            patches.enter_context(mock.patch.object(
                filesystem, operation,
                wrap(operation, getattr(filesystem, operation))))
        yield calls


def calls_for(calls: list[tuple[str, str]], path: str) -> list[str]:
    """The operations asked about ``path``, in the order they were made.

    The one reader of :func:`record_filesystem_calls`'s log format, so
    that the modules asserting over it -- a per-file budget (#936), a
    per-directory one (#1042) -- do not each spell out the filtering.
    """
    return [operation for operation, called in calls if called == path]


def a_source_resource(content_fixture: dict[str, Any]) -> GenomicResource:
    """The ``one`` resource of ``content_fixture``, to be copied from.

    In memory because the tests that copy it measure what the
    *destination* spends; a source that cost round trips of its own
    would be counted by any recorder wrapping a shared filesystem.
    """
    return build_inmemory_test_protocol(content_fixture).get_resource("one")


def assert_published_one(
    proto: FsspecReadWriteProtocol, resource: GenomicResource,
) -> list[str]:
    """Assert the copy published :data:`ONE_RESOURCE_FILES`, and return it.

    Shared for the reason the constant itself is: this assertion is what
    stops the per-file budgets from passing vacuously against a resource
    that quietly lost its files, and it is worth exactly one spelling.
    """
    published = sorted(entry.name for entry in proto.get_manifest(resource))
    assert published == ONE_RESOURCE_FILES, "fixture changed; update this pin"
    return published


def copy_one_resource(
    src_resource: GenomicResource, dest_proto: FsspecReadWriteProtocol,
) -> tuple[GenomicResource, list[str]]:
    """Copy ``src_resource`` in, and return it with its published names.

    Takes the source rather than the fixture dict so a caller that also
    needs it -- a cache verdict is asked against the same remote the
    cache was filled from -- passes the one it holds. Building a second
    source would populate the fixture twice, under two roots, and leave
    the reader to establish that the two are the same thing.
    """
    dest_resource = dest_proto.copy_resource(src_resource)
    return dest_resource, assert_published_one(dest_proto, dest_resource)


def assert_state_matches_accessors(
    proto: FsspecReadWriteProtocol, resource: GenomicResource, name: str,
) -> None:
    """Assert the recorded state is what the accessors report for ``name``.

    The claim every path that assembles a state from fields it holds --
    a download (#936), a cache verdict (#1039), a manifest build (#1084)
    -- has to keep: a field that now comes from somewhere else must
    still read identically, to its rounding and to the ``None`` a store
    without tokens reports. Spelled once, because a copy that misses a
    newly added field stops comparing it without failing.
    """
    recorded = proto.load_resource_file_state(resource, name)
    assert recorded is not None, name
    assert recorded == ResourceFileState(
        filename=name,
        size=proto.get_resource_file_size(resource, name),
        timestamp=proto.get_resource_file_timestamp(resource, name),
        md5=proto.compute_md5_sum(resource, name),
        change_token=proto.get_resource_file_change_token(resource, name),
    ), name


def setup_small_repo(root_path: pathlib.Path) -> None:
    """Lay out a small repository: manifests, contents and FTS index."""
    setup_directories(root_path, {
        resource_id: {
            GR_CONF_FILE_NAME: "type: basic\n",
            "data.txt": "alabala",
        }
        for resource_id in SMALL_REPO_RESOURCE_IDS
    })
    # Repairs the repository: writes every manifest and the ``.CONTENTS`` a
    # read-only protocol needs in order to load anything at all.
    rw_proto = build_filesystem_test_protocol(root_path)
    # ``search_resources`` answers from the FTS index, not from ``.CONTENTS``,
    # so a test that goes through it needs the index to exist.
    _create_contents_db(rw_proto)


@pytest.fixture
def read_only_proto(tmp_path: pathlib.Path) -> FsspecReadOnlyProtocol:
    """A read-only protocol over a freshly repaired small repository."""
    root_path = tmp_path / "grr"
    setup_small_repo(root_path)
    return build_filesystem_test_protocol(
        root_path, repair=False, read_only=True)


@pytest.fixture
def read_write_proto(tmp_path: pathlib.Path) -> FsspecReadWriteProtocol:
    """A read-write protocol over a freshly repaired small repository."""
    root_path = tmp_path / "grr"
    setup_small_repo(root_path)
    return build_filesystem_test_protocol(root_path, repair=False)


#: Id of the single ``type: basic`` resource ``BASIC_RESOURCE_LAYOUT`` lays
#: out and the ``resource`` fixture below serves. Shared by the two modules
#: covering the resource itself -- what makes two of them the same value
#: (#524) and its manifest memo surviving a concurrent invalidate (#519):
#: they need the identical resource, and keeping two copies of one setup is
#: how the pair above silently drifted apart.
BASIC_RESOURCE_ID = "one"

BASIC_RESOURCE_LAYOUT = {
    BASIC_RESOURCE_ID: {
        GR_CONF_FILE_NAME: "type: basic\n",
        "data.txt": "alabala",
    },
}


@pytest.fixture
def resource(tmp_path: pathlib.Path) -> GenomicResource:
    """A resource whose manifest is written and loadable."""
    root_path = tmp_path / "grr"
    setup_directories(root_path, BASIC_RESOURCE_LAYOUT)
    # Repairing the repository is what writes the manifest.
    proto = build_filesystem_test_protocol(root_path)
    return proto.get_resource(BASIC_RESOURCE_ID)


#: Every repository-global artifact the scope contract of gain#760 is
#: about: what a `repo-index` publishes and a `resource-*` command must
#: leave untouched. Shared by every module pinning that contract, so
#: none can drift to a subset. The uncompressed ``.CONTENTS.json`` is
#: not here: since #758 it is a legacy artifact nothing publishes.
GLOBAL_ARTIFACTS = (
    GR_CONTENTS_FILE_NAME,
    GR_SQLITE_META_FILE_NAME,
    GR_INDEX_FILE_NAME,
)


def read_published_contents(repo_path: pathlib.Path) -> str:
    """The text of the repository's published (gzipped) contents index."""
    return gzip.decompress(
        (repo_path / GR_CONTENTS_FILE_NAME).read_bytes()).decode("utf8")


def empty_the_repository(repo_path: pathlib.Path) -> None:
    """Delete every resource of ``settled_repo``, globals left behind.

    The state a repository is in after its last resource was deleted:
    the resource is gone from disk but every published global artifact
    still advertises it.
    """
    shutil.rmtree(repo_path / "sub")
    assert "sub/one" in read_published_contents(repo_path)


def snapshot_globals(repo_path: pathlib.Path) -> dict[str, bytes]:
    """The bytes of every repository-global artifact, to compare against.

    What "left untouched" means for a command that must not publish:
    equal bytes, not merely a file that still exists.
    """
    return {
        artifact: (repo_path / artifact).read_bytes()
        for artifact in GLOBAL_ARTIFACTS
    }


@pytest.fixture(scope="session")
def _settled_grr_template(
        tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """A repaired two-score repository, built once per session.

    A full ``repo-repair`` is the most expensive CLI operation the small
    tests run; the per-test ``settled_repo`` below copies this tree
    instead of re-repairing it.
    """
    path = tmp_path_factory.mktemp("settled_grr_template")
    repo = a_grr()
    for rid in ("sub/one", "sub/two"):
        repo = repo.with_resource(
            rid,
            a_position_score()
            .with_score("phastCons", "float")
            .with_data("""
                chrom  pos_begin  phastCons
                1      10         0.1
                1      11         0.2
            """),
        )
    repo.build_repo(path)
    cli_manage(["repo-repair", "-R", str(path), "-j", "1"])
    return path


@pytest.fixture
def settled_repo(
    _settled_grr_template: pathlib.Path,
    tmp_path: pathlib.Path,
) -> pathlib.Path:
    """A two-score repository fully repaired, globals included."""
    repo_path = tmp_path / "grr"
    # copy2 (copytree's default) keeps mtimes, so the `.grr` state
    # receipts stay valid in the copy.
    shutil.copytree(_settled_grr_template, repo_path)
    return repo_path


def captured_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The message of every warning-or-worse record captured."""
    return [
        record.getMessage() for record in caplog.records
        if record.levelno >= logging.WARNING
    ]


def _as_bytes(content: bytes | str) -> bytes:
    return content if isinstance(content, bytes) else content.encode("utf8")


def md5_of(content: bytes | str) -> str:
    """The manifest's digest of ``content``, computed independently."""
    return hashlib.md5(  # ruff: ignore[hashlib-insecure-hash-function]
        _as_bytes(content)).hexdigest()


def size_of(content: bytes | str) -> int:
    return len(_as_bytes(content))


def dvc_sidecar(path: str, content: bytes | str) -> str:
    """The ``.dvc`` sidecar DVC writes for ``path`` holding ``content``."""
    return textwrap.dedent(f"""
        outs:
        - md5: {md5_of(content)}
          size: {size_of(content)}
          path: {path}
    """)


def keep_under_dvc(payload: pathlib.Path) -> None:
    """Put a ``.dvc`` pointer beside ``payload``, so a rebuild that
    finds it stale reports it and leaves it in place."""
    payload.with_name(payload.name + ".dvc").write_text(
        dvc_sidecar(payload.name, payload.read_bytes()))


def leave_as_a_pointer(payload: pathlib.Path) -> None:
    """Replace ``payload`` with the ``.dvc`` sidecar that describes it:
    an unpulled DVC checkout of the same resource."""
    keep_under_dvc(payload)
    payload.unlink()


#: Every value a curator can write for a label that names a resource
#: which cannot be one, paired with how the narrowing reports it.
#: ``None`` is absent rather than unusable and is covered separately.
#:
#: Shared by the three readers gain#1053 narrowed -- the score info
#: page, the score statistics build and the liftover chain -- so a
#: shape added here is pinned at all of them at once.  gain#1050's
#: gene-models file keeps its own copy deliberately: that issue's tests
#: are the evidence that hoisting the helper changed nothing, which is
#: worth more than sharing a list with them.
UNUSABLE_RESOURCE_ID_LABELS = [
    pytest.param(2019, "int", id="an-int"),
    pytest.param(0, "int", id="the-int-zero"),
    pytest.param(False, "bool", id="a-bool"),
    pytest.param(["a", "b"], "list", id="a-list"),
    pytest.param({"k": "v"}, "dict", id="a-nested-mapping"),
    pytest.param("", "empty", id="an-empty-string"),
]


def label_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Only the warnings a ``meta.labels`` read emitted.

    :func:`captured_warnings` is the right assertion where the fixture
    is quiet, and the sharper one: it catches a second warning nobody
    meant to emit.  It cannot be used where the resource under test
    warns about something else as well -- a score table that omits
    ``zero_based`` says so once per open -- and counting those in would
    pin an unrelated message's arity.  Selected on the label prefix
    every such warning starts with, so a narrowing that stops reporting
    still fails the count (gain#1053).
    """
    return [
        message for message in captured_warnings(caplog)
        if "meta.labels." in message
    ]


def overlap_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Only the warnings the contig-overlap check emitted (gain#1575),
    selected on the phrase every one of them carries -- the same
    selection as :func:`label_warnings`, for a resource that warns
    about its label as well."""
    return [
        message for message in captured_warnings(caplog)
        if "of the score's" in message
    ]


def a_resource_whose_meta_is(
    tmp_path: pathlib.Path, meta: Any,
) -> GenomicResource:
    """A resource under a real id whose whole ``meta:`` block is ``meta``.

    Built through a GRR rather than as a lone resource: ``build_resource``
    gives the resource an EMPTY id, against which ``id in message`` holds
    for every message ever written and pins nothing.

    Shared by the two files that cover the shape of the block -- the
    ``meta.labels`` level (gain#654) and the ``meta`` level (gain#1004).
    """
    return (
        a_grr()
        .with_resource(
            "scores/broken", a_position_score().with_raw_meta(meta))
        .build_repo(tmp_path)
        .get_resource("scores/broken")
    )


def count_calls(
    monkeypatch: pytest.MonkeyPatch, name: str, *modules: object,
) -> list[tuple[Any, ...]]:
    """Spy on the callable ``name`` and answer the list its calls land in.

    Each call is recorded as its positional arguments and then passed
    through, so what is counted is exactly what the production code does.

    Patched in EVERY module handed over, because ``from x import name``
    copies a binding: a spy on the defining module alone misses a caller
    that imported the name, and one on the caller alone misses a helper
    that still calls its own copy.  A test that pins "derived once per
    read" is only as good as its module list, which is why the list is
    passed rather than guessed here -- the wrapped callable is the one
    the FIRST module binds.
    """
    calls: list[tuple[Any, ...]] = []
    real = getattr(modules[0], name)

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    for module in modules:
        monkeypatch.setattr(module, name, counting)
    return calls


def a_flag_score(tmp_path: pathlib.Path) -> PositionScore:
    """A one-record ``bool`` position score, unopened.

    ``bool`` is the one value type whose class default aggregator is
    deliberately ``None``: there is no reduction to pick on the caller's
    behalf, so a request naming ``flag`` and no aggregator is refusable on
    that ground alone -- and can be made invalid on two grounds at once.

    Shared by the files that cover that refusal (gain#1087) -- the request
    list's surface and the position score's query surface.  One resource
    and not one per file, because what those tests assert is that the two
    surfaces word the refusal identically, and a copy of the resource that
    drifted would have them comparing messages about two different scores
    and agreeing for the wrong reason.
    """
    repo = a_grr().with_resource("flags", (
        a_position_score()
        .with_score("flag", "bool")
        .with_data("""
            chrom  pos_begin  pos_end  flag
            1      10         10       True
        """)
    )).build_repo(tmp_path)
    return PositionScore(repo.get_resource("flags"))


def opened_allele_score(
    builder: VcfInfoScoreBuilder, tmp_path: pathlib.Path,
) -> AlleleScore:
    """The allele score ``builder`` realizes into ``tmp_path``, opened.

    Shared by the files about what a ``scores:`` block over a VCF does,
    each of which realizes its own VCF a dozen ways and reads every one
    back through ``AlleleScore``.  Construction is where a contradicting
    entry is refused (gain#1336), so a ``pytest.raises`` around this call
    sees that refusal.
    """
    return AlleleScore(builder.build_resource(tmp_path)).open()


def named_allele_score(
    builder: VcfInfoScoreBuilder, tmp_path: pathlib.Path, resource_id: str,
) -> AlleleScore:
    """The allele score ``builder`` realizes as ``resource_id``, unopened.

    The counterpart of :func:`opened_allele_score` for the files whose
    refusal has to NAME the resource: those go through a repository,
    because ``build_resource`` hands back the id ``""``, which cannot show
    that the id reached the message.  Unopened, because the refusal is
    raised where the score is built, and a test that also opens puts the
    open inside its own ``raises``.
    """
    repo = a_grr().with_resource(resource_id, builder).build_repo(tmp_path)
    return AlleleScore(repo.get_resource(resource_id))


def index_row(resource: GenomicResource) -> dict[str, str]:
    """The resource's FTS index row, keyed by the column it lands in.

    Shared by the files that cover what a row carries -- the shape of the
    ``meta`` block it is collected from (gain#1004), the values the
    meta-derived columns end up with (gain#1008) and what a list-valued
    label stores (gain#1225).
    """
    header, row = build_resource_implementation(resource).collect_index_info()
    return dict(zip(header, row, strict=True))


class QuietHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """A file-serving handler that keeps its access log out of the capture.

    Silenced on the CLASS: handler instances never consult an attribute set
    on the ``functools.partial`` that constructs them, so assigning
    ``log_message`` there leaves the access log printing to stderr -- into
    the very captured stream a test asserting on stderr then reads.
    """

    def log_message(self, format: str, *args: Any) -> None:  # ruff: ignore[builtin-argument-shadowing]
        """Suppress the access log."""


class CutShortHTTPRequestHandler(QuietHTTPRequestHandler):
    """A handler that sends half the body of some files, then hangs up.

    ``cuts`` maps the end of a url path to the number of GETs to cut short.
    A subclass sets it, because each test needs counters of its own.
    """

    cuts: ClassVar[dict[str, int]]

    def copyfile(self, source: Any, outputfile: Any) -> None:
        """Send the file, or its first half while a cut is left for it."""
        for path_end, left in self.cuts.items():
            if left and self.path.endswith(path_end):
                self.cuts[path_end] = left - 1
                body = source.read()
                outputfile.write(body[:len(body) // 2])
                return
        super().copyfile(source, outputfile)


@contextlib.contextmanager
def serving_http(
    serve_dir: pathlib.Path,
    handler_cls: type[http.server.SimpleHTTPRequestHandler] = (
        QuietHTTPRequestHandler),
) -> Iterator[str]:
    """Serve ``serve_dir`` over localhost http; yield the base url.

    The poll interval is dropped from ``serve_forever``'s default half a
    second because ``shutdown()`` blocks until the polling loop notices it:
    at the default, that wait -- not the request under test -- is the bulk of
    such a test's runtime (measured 0.50s of a 0.52s test).
    """
    handler = functools.partial(handler_cls, directory=str(serve_dir))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd:
        threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True).start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()


def indexed_repo(
    tmp_path: pathlib.Path, resources: dict[str, ResourceBuilder],
) -> GenomicResourceProtocolRepo:
    """Realize ``resources`` as a GRR and build its FTS index.

    Returns the repository the index can be searched through.  The index
    build is asserted to have skipped nothing, so a test that then finds
    no rows is reporting its own query rather than a resource that never
    indexed at all.  Shared by the same files as :func:`index_row`.
    """
    grr = a_grr()
    for resource_id, builder in resources.items():
        grr = grr.with_resource(resource_id, builder)
    grr.build_repo(tmp_path)

    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    assert _create_contents_db(proto) == frozenset()
    return GenomicResourceProtocolRepo(proto)


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list:
    """The Axes a statistics-chart plotter actually drew on.

    The chart itself is the behaviour under test -- which scale, which
    bars, which labels, what size -- and a PNG cannot be asked.  So the
    figure the plotter builds is captured on its way out of matplotlib
    and read back afterwards; closing a figure does not discard its
    artists.
    """
    import matplotlib
    matplotlib.use("agg")
    import matplotlib.pyplot as plt

    captured: list = []
    subplots = plt.subplots

    def capturing_subplots(*args: Any, **kwargs: Any) -> Any:
        figure, axes = subplots(*args, **kwargs)
        captured.append(axes)
        return figure, axes

    monkeypatch.setattr(plt, "subplots", capturing_subplots)
    return captured


#: Set to regenerate a golden test's checked-in expectation instead of
#: comparing against it.  The test then FAILS on purpose, so a
#: regeneration can never be mistaken for a passing run.
GOLDEN_UPDATE_ENV = "GAIN_UPDATE_GOLDEN"


# Pin an info page by the <h2> section a statistic renders into, never the
# whole page: the Files table carries htslib's bgzip/tabix md5s and every
# page inlines the shared CSS, so a whole-page golden goes red for others.
def assert_golden(golden_path: pathlib.Path, actual: str, *, what: str) -> None:
    """Compare ``actual`` byte-for-byte with a checked-in golden file.

    Under :data:`GOLDEN_UPDATE_ENV` the golden is rewritten from
    ``actual`` and the test fails naming the file, so the diff gets
    reviewed before it is committed.  Otherwise a missing golden fails
    with the command that creates it, and a mismatch fails with both
    texts in full.  ``what`` names the output in the mismatch message.
    """
    if os.environ.get(GOLDEN_UPDATE_ENV):
        golden_path.parent.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(actual, encoding="utf-8")
        pytest.fail(
            f"golden file regenerated at {golden_path}; review the diff, "
            f"then re-run without {GOLDEN_UPDATE_ENV}")

    assert golden_path.exists(), (
        f"missing golden file {golden_path}; regenerate it with "
        f"{GOLDEN_UPDATE_ENV}=1")
    expected = golden_path.read_text(encoding="utf-8")
    if actual != expected:
        pytest.fail(
            f"{what} changed.\n"
            f"--- expected ({golden_path})\n{expected}\n"
            f"--- actual\n{actual}")


def phrase_sites(
    package: pathlib.Path, phrase: str, *, min_sources: int,
) -> list[str]:
    """Where ``phrase`` is spelled under ``package``, as ``path:count``.

    The scan behind the "written in exactly one place" fences: tests that
    two surfaces emit the same words are satisfied just as well by two
    copies that agree, so the fences count spellings in the source instead.
    OCCURRENCES, not files: a second copy in the same module is still a
    second statement.  It matches raw text, so a copy whose f-string wraps
    mid-phrase evades it -- which is why a fence's anchor is kept short.

    ``min_sources`` guards against a scan that silently matches nothing: a
    fence over an empty file list is not a fence.
    """
    sources = sorted(package.rglob("*.py"))
    assert len(sources) >= min_sources, len(sources)
    return sorted(
        f"{path.relative_to(package)}:{count}"
        for path in sources
        if (count := path.read_text().count(phrase))
    )


@pytest.fixture
def provided_template(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[str], None]]:
    """Supply one page template through a provider entry point.

    The fixture returns a setter of the source of the template. Each call
    resets the template caches, as a new process would start afresh.
    """
    sources = {"provided.jinja": ""}
    entry_point = make_entry_point("provided", lambda: dict(sources))
    monkeypatch.setattr(
        gain.templates, "entry_points", lambda **_: [entry_point])

    def set_source(source: str) -> None:
        sources["provided.jinja"] = source
        gain.templates.reset_caches()

    yield set_source
    gain.templates.reset_caches()


@pytest.fixture
def newer_gain_version(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], None]:
    """Return a setter that makes gain report a newer version.

    The setter patches ``gain.__version__`` and the version that
    ``importlib.metadata.version`` reports for ``gain-core``.
    """
    real_version = metadata.version

    def version(name: str) -> str:
        if name == "gain-core":
            return "9999.0.0"
        return real_version(name)

    def set_newer() -> None:
        monkeypatch.setattr(metadata, "version", version)
        monkeypatch.setattr(gain, "__version__", "9999.0.0")

    return set_newer
