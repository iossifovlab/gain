# pylint: disable=W0621,C0114,C0116
import ast
import contextlib
import importlib.metadata
import io
import itertools
import logging
import pathlib
import random
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from itertools import starmap
from typing import Any, ClassVar

import duckdb
import fsspec
import fsspec.implementations.http as fsspec_http
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fsspec.implementations.http import HTTPFileSystem, HTTPStreamFile
from fsspec.implementations.local import LocalFileSystem
from fsspec.implementations.memory import MemoryFileSystem
from gain.genomic_resources import liftover_block_table
from gain.genomic_resources.cached_repository import GenomicResourceCachedRepo
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadOnlyProtocol,
    build_fsspec_protocol,
)
from gain.genomic_resources.liftover_block_table import (
    MissingBlockTableError,
)
from gain.genomic_resources.liftover_chain import (
    LiftoverChain,
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.repository import (
    GenomicResourceProtocolRepo,
    GenomicResourceRepo,
)
from gain.genomic_resources.testing import (
    build_filesystem_test_protocol,
    build_filesystem_test_repository,
    build_http_test_protocol,
    build_inmemory_test_protocol,
    copy_proto_genomic_resources,
    s3_test_protocol,
)
from gain.genomic_resources.testing.builders import a_basic_resource, a_grr
from gain.genomic_resources.testing.liftover_chain_builder import (
    LiftoverChainBuilder,
    a_liftover_chain,
)
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from tests.memory_guard import read_proc_status_bytes

from .conftest import RunInThreads, serving_http

BLOCK_TABLE = "statistics/blocks.parquet"

#: Three blocks with gaps between them, on the ``+`` strand.
GAPPED_CHR1 = """
chain 5000 chr1 200 + 10 150 chr1 300 + 20 135 1
30 10 5
40 20 0
40
"""

#: A second chain of ``chr1``, onto the ``-`` strand of ``chr7``.
REVERSED_CHR1_TAIL = """
chain 3000 chr1 200 + 160 190 chr7 500 - 100 130 2
30
"""

#: ``chr2`` onto the ``-`` strand of ``chr2``, with a gap on both sides.
REVERSED_CHR2 = """
chain 4000 chr2 100 + 0 60 chr2 100 - 10 75 3
20 10 15
30
"""

#: The queries of the comparison. The callers name contigs without the
#: ``chr`` prefix, and the chain lacks ``chr3``.
QUERIES = [
    *(("1", pos) for pos in range(1, 202)),
    *(("2", pos) for pos in range(1, 102)),
    ("3", 1), ("3", 50),
]


def a_chain_with_gaps_strands_and_renames() -> LiftoverChainBuilder:
    return a_liftover_chain() \
        .with_chain(GAPPED_CHR1) \
        .with_chain(REVERSED_CHR1_TAIL) \
        .with_chain(REVERSED_CHR2) \
        .with_chrom_prefix(
            variant_coordinates={"add_prefix": "chr"},
            target_coordinates={"del_prefix": "chr"})


def repair(root: pathlib.Path) -> None:
    cli_manage(["repo-repair", "-R", str(root), "-j", "1"])


def repair_resource(root: pathlib.Path) -> None:
    cli_manage([
        "resource-repair", "-R", str(root), "--resource", "chain",
        "-j", "1"])


#: The two repair commands that build the table of the ``chain`` resource.
REPAIRS = {"repo-repair": repair, "resource-repair": repair_resource}


def chain_repo(
    root: pathlib.Path, cache: pathlib.Path, *, cached: bool,
) -> GenomicResourceRepo:
    """Read the filesystem GRR at ``root``, through a cache if asked."""
    repo: GenomicResourceRepo = build_filesystem_test_repository(root)
    if cached:
        repo = GenomicResourceCachedRepo(repo, str(cache))
    return repo


@contextlib.contextmanager
def served_repo(
    root: pathlib.Path, scheme: str,
) -> Generator[GenomicResourceRepo, None, None]:
    """Serve the repaired filesystem GRR at ``root`` over ``scheme``."""
    if scheme == "file":
        yield GenomicResourceProtocolRepo(
            build_filesystem_test_protocol(root))
        return
    if scheme == "http":
        with build_http_test_protocol(root) as http_proto:
            yield GenomicResourceProtocolRepo(http_proto)
        return
    if scheme == "inmemory":
        dest = build_inmemory_test_protocol({})
    elif scheme == "s3":
        dest = s3_test_protocol()
    else:
        raise ValueError(f"unexpected protocol scheme: <{scheme}>")
    source: FsspecReadOnlyProtocol = build_filesystem_test_protocol(root)
    copy_proto_genomic_resources(dest, source)
    yield GenomicResourceProtocolRepo(dest)


def lift_three_ways(
    chain: LiftoverChain, queries: list[tuple[str, int]] = QUERIES,
) -> tuple[list, list, list]:
    points = list(starmap(chain.lookup_coordinate, queries))
    batch = chain.lookup_coordinates(queries)
    assert chain.liftover is None
    chain.open()
    reference = list(starmap(chain.convert_coordinate, queries))
    return points, batch, reference


@pytest.mark.parametrize("repair_with", REPAIRS.values(), ids=REPAIRS.keys())
def test_repair_builds_the_block_table_of_a_chain(
    tmp_path: pathlib.Path, repair_with: Callable[[pathlib.Path], None],
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)

    repair_with(tmp_path)

    assert (tmp_path / "chain" / BLOCK_TABLE).is_file()


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
def test_the_table_lookups_agree_with_pyliftover(
    tmp_path: pathlib.Path, grr_scheme: str, cached: bool,
) -> None:
    root = tmp_path / "grr"
    a_grr().with_resource("chain", a_chain_with_gaps_strands_and_renames()) \
        .build_repo(root)
    repair(root)

    with served_repo(root, grr_scheme) as served:
        repo = served
        if cached:
            repo = GenomicResourceCachedRepo(served, str(tmp_path / "cache"))
        chain = build_liftover_chain_from_resource(repo.get_resource("chain"))
        points, batch, reference = lift_three_ways(chain)

    assert any(lifted is None for lifted in reference)
    assert {lifted[2] for lifted in reference if lifted} == {"+", "-"}
    assert points == reference
    assert batch == reference


#: Batches that start inside a block, cover one contig or a sub-range,
#: or come in an order that is not sorted.
BATCH_SHAPES = {
    "mid-block": [("1", 25), ("1", 60)],
    "one-contig-sub-range": [("2", pos) for pos in range(30, 70)],
    "reversed": QUERIES[::-1],
    "shuffled": random.Random(2653).sample(  # ruff: ignore[suspicious-non-cryptographic-random-usage]
        QUERIES, 40),
}


@pytest.mark.parametrize(
    "queries", BATCH_SHAPES.values(), ids=BATCH_SHAPES.keys())
def test_the_batch_lookup_agrees_with_pyliftover_on_any_batch(
    tmp_path: pathlib.Path, queries: list[tuple[str, int]],
) -> None:
    repo = a_grr().with_resource(
        "chain", a_chain_with_gaps_strands_and_renames()).build_repo(tmp_path)
    repair(tmp_path)
    chain = build_liftover_chain_from_resource(repo.get_resource("chain"))

    points, batch, reference = lift_three_ways(chain, queries)

    assert any(lifted is not None for lifted in reference)
    assert points == reference
    assert batch == reference


#: A zero-size block that starts where the next block of its chain starts.
ZERO_SIZE_BLOCK_AT_A_BLOCK_START = (
    "chain 1000 chr1 100 + 10 30 chr1 100 + 10 35 1\n0 0 5\n20",
)

#: A zero-size block of one chain inside a block of another chain.
ZERO_SIZE_BLOCK_INSIDE_ANOTHER_CHAIN = (
    "chain 2000 chr1 100 + 0 60 chr1 100 + 0 60 1\n60",
    "chain 1000 chr1 100 + 30 80 chr5 100 + 30 80 2\n0 40 40\n10",
)


@pytest.mark.parametrize("chains", [
    ZERO_SIZE_BLOCK_AT_A_BLOCK_START,
    ZERO_SIZE_BLOCK_INSIDE_ANOTHER_CHAIN,
], ids=["at-a-block-start", "inside-another-chain"])
def test_the_lookups_skip_zero_size_blocks_as_pyliftover_does(
    tmp_path: pathlib.Path, chains: tuple[str, ...],
) -> None:
    builder = a_liftover_chain()
    for chain_text in chains:
        builder = builder.with_chain(chain_text)
    repo = a_grr().with_resource("chain", builder).build_repo(tmp_path)
    repair(tmp_path)
    chain = build_liftover_chain_from_resource(repo.get_resource("chain"))
    queries = [("chr1", pos) for pos in range(1, 101)]

    assert chain.has_block_table()
    points, batch, reference = lift_three_ways(chain, queries)

    assert any(lifted is not None for lifted in reference)
    assert points == reference
    assert batch == reference


def _top_level_imports(module: pathlib.Path) -> set[str]:
    names: set[str] = set()
    for node in ast.parse(module.read_text()).body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and \
                node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_the_block_table_imports_only_runtime_dependencies() -> None:
    module = pathlib.Path(liftover_block_table.__file__)
    pyproject = tomllib.loads(
        (pathlib.Path(__file__).parents[3] / "pyproject.toml").read_text())
    declared = {
        canonicalize_name(Requirement(spec).name)
        for spec in pyproject["project"]["dependencies"]}
    distributions = importlib.metadata.packages_distributions()
    third_party = {
        name for name in _top_level_imports(module)
        if name not in sys.stdlib_module_names
        and name not in {"__future__", "gain"}}

    undeclared = {
        name for name in third_party
        if not {canonicalize_name(dist) for dist in distributions[name]}
        & declared}

    assert third_party
    assert undeclared == set()


_SECRET = "s3cr3t-do-not-log"  # ruff: ignore[hardcoded-password-string]


def _error_chain(error: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


@pytest.mark.parametrize("lookup", [
    lambda chain: chain.lookup_coordinate("chr1", 5),
    lambda chain: chain.lookup_coordinates([("chr1", 5)]),
], ids=["point", "batch"])
def test_a_lookup_error_carries_no_url_credentials(
    tmp_path: pathlib.Path, lookup: Callable[[LiftoverChain], object],
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)
    repair(tmp_path)
    (tmp_path / "chain" / BLOCK_TABLE).write_bytes(b"not a parquet file")

    with serving_http(tmp_path) as url:
        authed = url.replace("http://", f"http://alice:{_SECRET}@")
        repo = GenomicResourceProtocolRepo(
            build_fsspec_protocol("authed-chain", authed))
        chain = build_liftover_chain_from_resource(repo.get_resource("chain"))
        with pytest.raises(duckdb.Error) as caught:
            lookup(chain)

    messages = [str(error) for error in _error_chain(caught.value)]
    assert "127.0.0.1" in " ".join(messages)
    assert not any(_SECRET in message for message in messages)


def test_a_chain_that_is_not_repaired_has_no_table(
    tmp_path: pathlib.Path,
) -> None:
    repo = a_grr().with_resource("unrepaired", a_liftover_chain()) \
        .build_repo(tmp_path)
    chain = build_liftover_chain_from_resource(
        repo.get_resource("unrepaired"))

    assert not chain.has_block_table()
    with pytest.raises(MissingBlockTableError, match="<unrepaired>"):
        chain.lookup_coordinate("chr1", 5)
    with pytest.raises(MissingBlockTableError, match="<unrepaired>"):
        chain.lookup_coordinates([("chr1", 5)])


def test_a_repaired_chain_has_a_table(tmp_path: pathlib.Path) -> None:
    repo = a_grr().with_resource("chain", a_liftover_chain()) \
        .build_repo(tmp_path)
    repair(tmp_path)

    chain = build_liftover_chain_from_resource(repo.get_resource("chain"))

    assert chain.has_block_table()


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
@pytest.mark.parametrize("repair_with", REPAIRS.values(), ids=REPAIRS.keys())
def test_a_repair_after_a_moved_block_gives_the_new_target(
    tmp_path: pathlib.Path, repair_with: Callable[[pathlib.Path], None],
    cached: bool,
) -> None:
    root, cache = tmp_path / "grr", tmp_path / "cache"
    a_grr().with_resource("chain", a_liftover_chain().with_chain(
        "chain 1000 chr1 100 + 0 100 chr1 110 + 10 110 1\n100",
    )).build_repo(root)
    repair_with(root)
    before = build_liftover_chain_from_resource(
        chain_repo(root, cache, cached=cached).get_resource("chain"),
    ).lookup_coordinate("chr1", 5)

    a_liftover_chain().with_chain(
        "chain 1000 chr1 100 + 0 100 chr1 150 + 50 150 1\n100",
    ).realize_into(root / "chain")
    repair_with(root)
    after = build_liftover_chain_from_resource(
        chain_repo(root, cache, cached=cached).get_resource("chain"),
    ).lookup_coordinate("chr1", 5)

    assert before == ("chr1", 15, "+", 1000)
    assert after == ("chr1", 55, "+", 1000)


#: Two chains whose source blocks overlap on ``chr1:[40, 60)``.
OVERLAPPING_CHAINS = (
    "chain 2000 chr1 100 + 0 60 chr1 100 + 0 60 1\n60",
    "chain 1000 chr1 100 + 40 100 chr5 100 + 40 100 2\n60",
)


def a_chain_with_overlapping_blocks() -> LiftoverChainBuilder:
    builder = a_liftover_chain()
    for chain in OVERLAPPING_CHAINS:
        builder = builder.with_chain(chain)
    return builder


def test_a_chain_with_overlapping_blocks_gets_no_table(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    a_grr().with_resource("overlapping", a_chain_with_overlapping_blocks()) \
        .build_repo(tmp_path)

    with caplog.at_level(logging.WARNING):
        repair(tmp_path)

    assert not (tmp_path / "overlapping" / BLOCK_TABLE).exists()
    assert any(
        record.levelno == logging.WARNING
        and "<overlapping>" in record.getMessage()
        and "overlap" in record.getMessage()
        for record in caplog.records)


def test_a_repair_drops_the_table_when_blocks_start_to_overlap(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)
    repair(tmp_path)
    assert (tmp_path / "chain" / BLOCK_TABLE).is_file()

    a_chain_with_overlapping_blocks().realize_into(tmp_path / "chain")
    repair(tmp_path)

    assert not (tmp_path / "chain" / BLOCK_TABLE).exists()
    chain = build_liftover_chain_from_resource(
        build_filesystem_test_repository(tmp_path).get_resource("chain"))
    assert not chain.has_block_table()


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
def test_a_lookup_after_the_table_is_dropped_raises_the_named_error(
    tmp_path: pathlib.Path, cached: bool,
) -> None:
    root, cache = tmp_path / "grr", tmp_path / "cache"
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(root)
    repair(root)
    chain = build_liftover_chain_from_resource(
        chain_repo(root, cache, cached=cached).get_resource("chain"))
    assert chain.lookup_coordinate("chr1", 5) is not None

    a_chain_with_overlapping_blocks().realize_into(root / "chain")
    repair(root)

    with pytest.raises(MissingBlockTableError, match="<chain>"):
        chain.lookup_coordinate("chr1", 5)
    with pytest.raises(MissingBlockTableError, match="<chain>"):
        chain.lookup_coordinates([("chr1", 5)])


def a_chain_of_unit_blocks(chrom: str, blocks: int, chain_id: int) -> str:
    """One chain of ``blocks`` one-base blocks, with a one-base gap."""
    size = 2 * blocks - 1
    header = (
        f"chain 1000 {chrom} {size} + 0 {size} {chrom} {size} + 0 {size} "
        f"{chain_id}")
    lines = [
        header,
        *(["1 1 1"] * (blocks - 1)),
        "1",
    ]
    return "\n".join(lines)


def test_the_block_table_layout(tmp_path: pathlib.Path) -> None:
    a_grr().with_resource("chain", a_liftover_chain()
        .with_chain(a_chain_of_unit_blocks("chr2", 150_000, 1))
        .with_chain(a_chain_of_unit_blocks("chr1", 60_000, 2)),
    ).build_repo(tmp_path)

    repair(tmp_path)

    parquet = pq.ParquetFile(tmp_path / "chain" / BLOCK_TABLE)
    table = parquet.read()
    assert table.column_names == [
        "chrom", "start", "end", "tchrom", "tstart", "tend",
        "strand", "score", "chain_id"]
    keys = list(zip(
        table.column("chrom").to_pylist(),
        table.column("start").to_pylist(), strict=True))
    assert table.num_rows == 210_000
    assert keys == sorted(keys)
    groups = [
        parquet.metadata.row_group(i)
        for i in range(parquet.metadata.num_row_groups)]
    assert [group.num_rows for group in groups] == [100_000, 100_000, 10_000]
    assert {
        group.column(i).compression
        for group in groups for i in range(group.num_columns)
    } == {"ZSTD"}


@pytest.mark.parametrize("scheme", ["file", "inmemory"])
def test_the_lookups_are_safe_from_several_threads(
    tmp_path: pathlib.Path, scheme: str, run_in_threads: RunInThreads,
) -> None:
    root = tmp_path / "grr"
    a_grr().with_resource("chain", a_chain_with_gaps_strands_and_renames()) \
        .build_repo(root)
    repair(root)

    with served_repo(root, scheme) as repo:
        chain = build_liftover_chain_from_resource(repo.get_resource("chain"))

        def lift() -> tuple[list, list]:
            return (
                chain.lookup_coordinates(QUERIES),
                list(starmap(chain.lookup_coordinate, QUERIES[::10])))

        results, errors = run_in_threads(lift, 8)
        expected = (
            chain.lookup_coordinates(QUERIES),
            list(starmap(chain.lookup_coordinate, QUERIES[::10])))

    assert errors == []
    assert results == [expected] * 8


def test_a_duckdb_file_keeps_a_read_position_for_each_thread(
    tmp_path: pathlib.Path, grr_scheme: str,
) -> None:
    root = tmp_path / "grr"
    a_grr().with_resource(
        "res", a_basic_resource().with_file("data.bin", bytes(range(256))),
    ).build_repo(root)
    a_seeked, b_seeked, a_read, b_read = (
        threading.Event() for _ in range(4))
    reads: dict[str, list] = {"a": [], "b": []}

    with served_repo(root, grr_scheme) as repo:
        resource = repo.get_resource("res")
        proto = resource.proto
        assert isinstance(proto, FsspecReadOnlyProtocol)
        url = proto.get_resource_file_url(resource, "data.bin")
        duckdb_fs = liftover_block_table._duckdb_filesystem(  # pylint: disable=protected-access
            proto.filesystem)

        with duckdb_fs.open(url, "rb") as shared:

            def thread_a() -> None:
                shared.seek(0)
                a_seeked.set()
                b_seeked.wait(10)
                reads["a"] += [shared.read(10), shared.tell()]
                a_read.set()
                b_read.wait(10)
                reads["a"].append(shared.read(10))

            def thread_b() -> None:
                a_seeked.wait(10)
                shared.seek(100)
                b_seeked.set()
                a_read.wait(10)
                reads["b"] += [shared.tell(), shared.read(10)]
                b_read.set()

            threads = [
                threading.Thread(target=thread_a),
                threading.Thread(target=thread_b)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        with proto.filesystem.open(url, "rb") as stock:
            stock_class = type(stock)

    assert reads == {
        "a": [bytes(range(10)), 10, bytes(range(10, 20))],
        "b": [100, bytes(range(100, 110))],
    }
    assert stock_class.__module__.startswith(("fsspec.", "s3fs."))


class SizedFile(io.BytesIO):
    """A fake http file: the bytes, and the ``size`` of an fsspec file."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.size = len(data)


class UnreadFile(SizedFile):
    """A first file that a file for each thread must never read."""

    def seek(self, *_args: object) -> int:
        raise AssertionError("the first file was seeked")

    def read(self, *_args: object) -> bytes:
        raise AssertionError("the first file was read")


@pytest.fixture(params=["locked", "per-thread"])
def positioned_file(
    request: pytest.FixtureRequest,
) -> liftover_block_table._PositionedFile:  # pylint: disable=protected-access
    """A file of the bytes 0 to 255, in each mode of `_PositionedFile`."""
    data = bytes(range(256))
    if request.param == "locked":
        return liftover_block_table._PositionedFile(io.BytesIO(data))  # pylint: disable=protected-access
    return liftover_block_table._PositionedFile(  # pylint: disable=protected-access
        UnreadFile(data), lambda: SizedFile(data))


def test_a_duckdb_file_seeks_from_its_position_and_from_the_end(
    positioned_file: liftover_block_table._PositionedFile,  # pylint: disable=protected-access
) -> None:
    file = positioned_file
    other_positions: list[int] = []

    file.seek(100)
    relative = file.seek(5, 1)
    relative_data = file.read(2)
    from_end = file.seek(-6, 2)
    worker = threading.Thread(
        target=lambda: other_positions.append(file.tell()))
    worker.start()
    worker.join(10)
    end_data = file.read()

    assert relative == 105
    assert relative_data == bytes([105, 106])
    assert from_end == 250
    assert other_positions == [0]
    assert end_data == bytes(range(250, 256))
    assert file.tell() == 256


def test_a_duckdb_file_reads_into_a_buffer_at_the_thread_position(
    positioned_file: liftover_block_table._PositionedFile,  # pylint: disable=protected-access
) -> None:
    file = positioned_file
    buffer = bytearray(10)

    file.seek(250)
    count = file.readinto(buffer)

    assert count == 6
    assert buffer == bytes(range(250, 256)) + bytes(4)
    assert file.tell() == 256


@pytest.mark.parametrize(("offset", "whence"), [
    (0, 3), (-1, 0), (-11, 1),
])
def test_a_duckdb_file_refuses_a_bad_seek_and_keeps_the_position(
    offset: int, whence: int,
    positioned_file: liftover_block_table._PositionedFile,  # pylint: disable=protected-access
) -> None:
    file = positioned_file
    file.seek(10)

    with pytest.raises(ValueError, match=r"whence|negative"):
        file.seek(offset, whence)

    assert file.tell() == 10


def test_two_threads_read_one_http_duckdb_file_at_the_same_time() -> None:
    data = bytes(range(256))
    started = {"a": threading.Event(), "b": threading.Event()}
    overlapped: dict[str, bool] = {}
    reads: dict[str, bytes] = {}

    class WaitingFile(SizedFile):
        """Wait in each ``read`` until the other thread reads too."""

        def read(self, size: int | None = -1) -> bytes:
            name = threading.current_thread().name
            other = "b" if name == "a" else "a"
            started[name].set()
            overlapped[name] = started[other].wait(5)
            return super().read(size)

    file = liftover_block_table._PositionedFile(  # pylint: disable=protected-access
        SizedFile(data), lambda: WaitingFile(data))

    def read(name: str, position: int) -> None:
        file.seek(position)
        reads[name] = file.read(4)

    threads = [
        threading.Thread(target=read, args=("a", 0), name="a"),
        threading.Thread(target=read, args=("b", 100), name="b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert reads == {"a": bytes(range(4)), "b": bytes(range(100, 104))}
    assert overlapped == {"a": True, "b": True}


def test_an_http_duckdb_file_opens_one_file_for_each_reading_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://grr.example/blocks.parquet"
    calls: list[tuple[str, str, dict]] = []
    opened: list[SizedFile] = []

    def open_a_fake(
        _filesystem: HTTPFileSystem, path: str, mode: str = "rb",
        **kwargs: object,
    ) -> SizedFile:
        calls.append((path, mode, kwargs))
        opened.append(SizedFile(bytes(range(256))))
        return opened[-1]

    monkeypatch.setattr(HTTPFileSystem, "_open", open_a_fake)
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()  # pylint: disable=protected-access
    file = filesystem._open(  # pylint: disable=protected-access
        url, "rb", block_size=1024, cache_options={"maxblocks": 2},
        cache_type="bytes", headers={"X-Probe": "1"})
    first_kwargs = calls.pop()[2]
    file.tell()
    with pytest.raises(ValueError, match="whence"):
        file.seek(0, 7)
    calls_after_tell = len(calls)
    reads: list[bytes] = []
    # Both threads live until both read: a later thread can reuse the
    # ident of a thread that ended, and with it the file of that thread.
    both_read = threading.Barrier(2, timeout=5)

    def read_twice(position: int) -> None:
        file.seek(position)
        reads.append(file.read(2) + file.read(2))
        both_read.wait()

    threads = [
        threading.Thread(target=read_twice, args=(position,))
        for position in (10, 200)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    file.close()

    assert calls_after_tell == 0
    assert sorted(reads) == [bytes(range(10, 14)), bytes(range(200, 204))]
    assert calls == [(url, "rb", {**first_kwargs, "size": 256})] * 2
    assert first_kwargs == {
        "block_size": 1024, "autocommit": True,
        "cache_options": {"maxblocks": 2}, "cache_type": "bytes",
        "headers": {"X-Probe": "1"}}
    assert opened[1] is not opened[2]
    assert all(fake.closed for fake in opened)


def test_a_duckdb_file_closes_the_file_of_each_thread_on_exit() -> None:
    data = bytes(range(256))
    opened: list[SizedFile] = []

    def open_file() -> SizedFile:
        opened.append(SizedFile(data))
        return opened[-1]

    first = SizedFile(data)
    with liftover_block_table._PositionedFile(first, open_file) as file:  # pylint: disable=protected-access
        file.read(4)
        worker = threading.Thread(target=lambda: file.read(4))
        worker.start()
        worker.join(10)

    assert len(opened) == 2
    assert all(fake.closed for fake in [first, *opened])


@pytest.mark.parametrize("filesystem_class", [
    MemoryFileSystem, LocalFileSystem,
])
def test_the_other_duckdb_filesystems_read_one_file_under_a_lock(
    filesystem_class: type[fsspec.AbstractFileSystem],
) -> None:
    # The memory filesystem gives the one stored file for each open, so
    # a file for each thread would bring back the race of #2750.
    positioned = liftover_block_table._positioned_class(  # pylint: disable=protected-access
        filesystem_class)

    assert positioned._file_for_each_thread is False  # pylint: disable=protected-access


class FakeStreamFile(HTTPStreamFile):
    """A fake http file of a server without range reads."""

    def __init__(self, data: bytes) -> None:  # pylint: disable=super-init-not-called
        self._data = io.BytesIO(data)

    def seek(self, loc: int, whence: int = 0) -> int:
        return self._data.seek(loc, whence)

    def read(self, length: int = -1) -> bytes:
        return self._data.read(length)

    def close(self) -> None:
        self._data.close()


def test_an_http_duckdb_file_of_a_stream_reads_one_file_under_a_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def open_a_stream(
        _filesystem: HTTPFileSystem, path: str, *_args: object,
        **_kwargs: object,
    ) -> FakeStreamFile:
        calls.append(path)
        return FakeStreamFile(bytes(range(256)))

    monkeypatch.setattr(HTTPFileSystem, "_open", open_a_stream)
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()  # pylint: disable=protected-access
    file = filesystem._open("http://grr.example/blocks.parquet", "rb")  # pylint: disable=protected-access
    reads: list[bytes] = []
    worker = threading.Thread(target=lambda: reads.append(file.read(4)))

    file.seek(10)
    reads.append(file.read(4))
    worker.start()
    worker.join(10)

    assert reads == [bytes(range(10, 14)), bytes(range(4))]
    assert calls == ["http://grr.example/blocks.parquet"]


class _CountingLocalFileSystem(LocalFileSystem):  # pylint: disable=abstract-method
    """A local filesystem that records the handle and the OS thread of
    each per-thread open.

    A per-thread open passes the keyword arguments of the first open,
    the ``handle`` tag too, plus the ``size`` of the first file.
    """

    opens: ClassVar[list[tuple[int, int]]] = []

    def _open(
        self, path: str, mode: str = "rb", block_size: int | None = None,
        autocommit: bool = True,
        cache_options: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        handle = kwargs.pop("handle")
        if kwargs.pop("size", None) is not None:
            self.opens.append((handle, threading.get_ident()))
        return super()._open(
            path, mode, block_size=block_size, autocommit=autocommit,
            cache_options=cache_options, **kwargs)


class _PerThreadLocalFileSystem(  # pylint: disable=abstract-method
        liftover_block_table._PositionedReads,  # pylint: disable=protected-access
        _CountingLocalFileSystem):
    """A local filesystem that opens a file for each reading thread.

    It tags each open with a new ``handle`` number.
    """

    protocol = "perthread"
    _file_for_each_thread = True
    handles: ClassVar[itertools.count] = itertools.count()

    @classmethod
    def _strip_protocol(cls, path: str) -> str:
        return str(path).removeprefix("perthread://")

    def _open(
        self, path: str, mode: str = "rb", block_size: int | None = None,
        autocommit: bool = True,
        cache_options: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        return super()._open(
            path, mode, block_size=block_size, autocommit=autocommit,
            cache_options=cache_options, handle=next(self.handles),
            **kwargs)


def test_a_duckdb_query_opens_one_file_for_each_handle_and_thread(
    tmp_path: pathlib.Path,
) -> None:
    path = tmp_path / "rows.parquet"
    pq.write_table(
        pa.table({"a": list(range(40_000))}), path, row_group_size=1_000)
    _CountingLocalFileSystem.opens = []
    _PerThreadLocalFileSystem.clear_instance_cache()
    connection = liftover_block_table._connect()  # pylint: disable=protected-access

    with connection:
        connection.register_filesystem(_PerThreadLocalFileSystem())
        total = connection.execute(
            "SELECT sum(a) FROM read_parquet($url)",
            {"url": f"perthread://{path}"}).fetchone()
    opens = _CountingLocalFileSystem.opens

    assert total == (sum(range(40_000)),)
    assert opens
    assert len(opens) == len(set(opens))


def a_chain_of_many_blocks(contig: int, blocks: int) -> str:
    """Chain ``blocks`` blocks of 10 bases, with gaps of 5, onto ``+3``."""
    size = 15 * blocks
    end = 15 * (blocks - 1) + 10
    return "\n".join([
        (f"chain 1000 chr{contig} {size} + 0 {end} "
         f"chr{contig} {size} + 3 {end + 3} {contig}"),
        *(["10 5 5"] * (blocks - 1)),
        "10",
    ])


@pytest.fixture
def small_http_blocks(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Make fsspec read http files in blocks of 16 KiB.

    fsspec caches a filesystem instance by its constructor arguments, so
    the fixture clears the cache: a cached instance keeps 5 MiB blocks.
    """
    filesystems = (HTTPFileSystem, liftover_block_table._DuckDBHTTPFileSystem)  # pylint: disable=protected-access
    monkeypatch.setattr(fsspec_http, "DEFAULT_BLOCK_SIZE", 16 * 1024)
    for filesystem in filesystems:
        filesystem.clear_instance_cache()
    yield
    for filesystem in filesystems:
        filesystem.clear_instance_cache()


@pytest.mark.grr_http
@pytest.mark.usefixtures("small_http_blocks")
def test_the_http_lookups_agree_with_the_file_lookups_over_many_row_groups(
    tmp_path: pathlib.Path, grr_scheme: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        liftover_block_table, "BLOCK_TABLE_ROW_GROUP_SIZE", 100)
    builder = a_liftover_chain()
    for contig in range(1, 21):
        builder = builder.with_chain(a_chain_of_many_blocks(contig, 1000))
    root = tmp_path / "grr"
    a_grr().with_resource("chain", builder).build_repo(root)
    repair(root)
    rng = random.Random(2750)  # ruff: ignore[suspicious-non-cryptographic-random-usage]
    queries = [
        (f"chr{rng.randint(1, 20)}", rng.randrange(15_000))
        for _ in range(2000)]

    with served_repo(root, "file") as local:
        expected = build_liftover_chain_from_resource(
            local.get_resource("chain")).lookup_coordinates(queries)
    with served_repo(root, grr_scheme) as served:
        resource = served.get_resource("chain")
        proto = resource.proto
        assert isinstance(proto, FsspecReadOnlyProtocol)
        block_size = liftover_block_table._duckdb_filesystem(  # pylint: disable=protected-access
            proto.filesystem).block_size
        chain = build_liftover_chain_from_resource(resource)
        lifted = [chain.lookup_coordinates(queries) for _ in range(3)]

    assert block_size == 16 * 1024
    assert pq.ParquetFile(
        root / "chain" / BLOCK_TABLE).num_row_groups == 200
    assert any(hit is not None for hit in expected)
    assert lifted == [expected] * 3


@pytest.mark.parametrize(("info", "expected"), [
    ({}, datetime(1970, 1, 1, tzinfo=UTC)),
    ({"Last-Modified": ""}, datetime(1970, 1, 1, tzinfo=UTC)),
    ({"Last-Modified": "Wed, 16 Dec 2026 10:20:30 GMT"},
     datetime(2026, 12, 16, 10, 20, 30, tzinfo=UTC)),
], ids=["no-header", "empty-header", "header"])
def test_the_http_filesystem_of_duckdb_gives_an_aware_modified_time(
    monkeypatch: pytest.MonkeyPatch, info: dict[str, str],
    expected: datetime,
) -> None:
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()  # pylint: disable=protected-access
    monkeypatch.setattr(filesystem, "info", lambda _path: info)

    modified = filesystem.modified("http://grr.example/blocks.parquet")

    assert modified == expected
    assert modified.utcoffset() == timedelta(0)


#: Bound ``RLIMIT_DATA`` at the ``VmData`` of now plus half of the budget
#: of the memory guard, then connect and run one query (#2724). The bound
#: holds for the whole call, so the probe connection of ``_connect()`` is
#: under it too. When a thread stack does not fit under the bound, DuckDB
#: can start fewer threads and raise nothing. So the script also prints
#: the smallest headroom under the bound right after each
#: ``duckdb.connect()`` and after the query.
_CONNECT_UNDER_HALF_THE_BUDGET = """
import resource

import duckdb

from gain.genomic_resources import liftover_block_table
from tests.memory_guard import DEFAULT_BUDGET_GB, read_proc_status_bytes

vm_data = read_proc_status_bytes("VmData")
old_soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
bound = vm_data + int(DEFAULT_BUDGET_GB * (1 << 30)) // 2
if old_soft != resource.RLIM_INFINITY:
    bound = min(bound, old_soft)
headroom = []
connect = duckdb.connect


def connect_and_measure(*args, **kwargs):
    connection = connect(*args, **kwargs)
    headroom.append(bound - read_proc_status_bytes("VmData"))
    return connection


duckdb.connect = connect_and_measure
resource.setrlimit(resource.RLIMIT_DATA, (bound, hard))
try:
    connection = liftover_block_table._connect()
    try:
        result = connection.execute(
            "SELECT count(*) FROM range(1000)").fetchone()
        headroom.append(bound - read_proc_status_bytes("VmData"))
    finally:
        connection.close()
finally:
    resource.setrlimit(resource.RLIMIT_DATA, (old_soft, hard))
print(result[0], min(headroom))
"""

#: The headroom under the bound that a connection must leave. A thread
#: stack is 8 MiB, so a connection that filled the bound leaves less.
_MIN_HEADROOM = 64 << 20


def test_a_duckdb_connection_fits_in_half_of_the_memory_guard_budget(
) -> None:
    # A fresh process, because a test process that already ran other
    # tests has free heap that changes where the bound falls, and a
    # failed allocation of thread-local data aborts the whole process.
    if read_proc_status_bytes("VmData") is None:
        pytest.skip("/proc gives no VmData")
    core_dir = pathlib.Path(__file__).parents[3]

    result = subprocess.run(
        [sys.executable, "-c", _CONNECT_UNDER_HALF_THE_BUDGET],
        capture_output=True, text=True, check=False, cwd=core_dir)

    assert result.returncode == 0, result.stderr
    count, headroom = map(int, result.stdout.split())
    assert count == 1000
    assert headroom >= _MIN_HEADROOM, (
        f"{headroom >> 20} MiB left under the bound")


def test_the_connection_of_a_block_table_reader_runs_four_threads(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "grr"
    a_grr().with_resource("chain", a_chain_with_gaps_strands_and_renames()) \
        .build_repo(root)
    repo = chain_repo(root, tmp_path / "cache", cached=False)
    reader = liftover_block_table.BlockTableReader(repo.get_resource("chain"))
    with duckdb.connect() as default:
        default_threads = default.execute(
            "SELECT current_setting('threads')").fetchone()

    cursor = reader._cursor()  # pylint: disable=protected-access
    with cursor:
        threads = cursor.execute(
            "SELECT current_setting('threads')").fetchone()

    if default_threads == (4,):
        pytest.skip("DuckDB runs 4 threads by default on this host")
    assert threads == (4,)


def test_importing_the_grr_facade_loads_no_duckdb() -> None:
    probe = (
        "import sys, gain.grr; "
        "print('duckdb' in sys.modules)")

    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, check=True)

    assert result.stdout.strip() == "False"


@pytest.mark.parametrize(("chain_text", "message"), [
    (("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1 1\n"
      "chain 10 chr1 20 + 10 20 chr1 20 + 10 20 2\n10\n"),
     "chain 1 has no last block line"),
    ("10\n", "a block line comes before any chain header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1\n",
     "invalid block line"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n9\n",
     "the blocks of chain 1 do not match its header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 12 1\n10\n",
     "the blocks of chain 1 do not match its header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1 1\n",
     "chain 1 has no last block line"),
], ids=[
    "header-before-last-block", "block-before-header", "two-field-block",
    "short-source", "short-target", "file-ends-in-a-chain",
])
def test_read_chain_blocks_refuses_a_malformed_chain(
    chain_text: str, message: str,
) -> None:
    with pytest.raises(
            liftover_block_table.ChainFormatError, match=message):
        liftover_block_table.read_chain_blocks(chain_text.splitlines())


def test_read_chain_blocks_skips_comments_and_blank_lines() -> None:
    lines = [
        "#comment", "",
        "chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1", "4 1 1", "5", "",
    ]

    table = liftover_block_table.read_chain_blocks(lines)

    assert table.column("start").to_pylist() == [0, 5]
    assert table.column("tstart").to_pylist() == [0, 5]
