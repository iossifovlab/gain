# pylint: disable=W0621,C0114,C0116
import ast
import contextlib
import gzip
import importlib.metadata
import io
import itertools
import json
import pathlib
import random
import re
import subprocess
import sys
import threading
import time
import tomllib
import tracemalloc
from collections import Counter
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import starmap
from typing import Any, ClassVar

import duckdb
import fsspec.implementations.http as fsspec_http
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fsspec import AbstractFileSystem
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
from gain.genomic_resources.liftover_chain import (
    LiftoverChain,
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.repository import (
    GenomicResourceProtocolRepo,
    GenomicResourceRepo,
)
from gain.genomic_resources.resource_errors import MalformedResourceError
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

#: The data file of a chain resource that the builder writes as Parquet.
TABLE_FILE = "liftover.parquet"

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


#: The two repair commands of the ``chain`` resource.
REPAIRS = {"repo-repair": repair, "resource-repair": repair_resource}


def build_both_formats(
    root: pathlib.Path, builder: LiftoverChainBuilder,
) -> GenomicResourceRepo:
    """Write one chain as the resources ``chain`` and ``parquet``."""
    return a_grr() \
        .with_resource("chain", builder) \
        .with_resource("parquet", builder.as_parquet()) \
        .build_repo(root)


def opened(repo: GenomicResourceRepo, resource_id: str) -> LiftoverChain:
    return build_liftover_chain_from_resource(
        repo.get_resource(resource_id)).open()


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
    """Serve the filesystem GRR at ``root`` over ``scheme``."""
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


def assert_the_formats_agree(
    repo: GenomicResourceRepo, queries: list[tuple[str, int]] = QUERIES,
) -> list[tuple[str, int, str, int] | None]:
    """Convert with each method on each format; return the one result."""
    chain, parquet = opened(repo, "chain"), opened(repo, "parquet")
    assert (chain.format, parquet.format) == ("chain", "parquet")
    reference = list(starmap(chain.convert_coordinate, queries))

    assert chain.convert_coordinates(queries) == reference
    assert list(starmap(parquet.convert_coordinate, queries)) == reference
    assert parquet.convert_coordinates(queries) == reference
    assert parquet.liftover is None
    return reference


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
def test_the_two_formats_of_a_chain_convert_alike(
    tmp_path: pathlib.Path, grr_scheme: str, cached: bool,
) -> None:
    root = tmp_path / "grr"
    build_both_formats(root, a_chain_with_gaps_strands_and_renames())

    with served_repo(root, grr_scheme) as served:
        repo = served
        if cached:
            repo = GenomicResourceCachedRepo(served, str(tmp_path / "cache"))
        converted = assert_the_formats_agree(repo)

    assert any(lifted is None for lifted in converted)
    assert {lifted[2] for lifted in converted if lifted} == {"+", "-"}
    assert {lifted[0] for lifted in converted if lifted} == {"1", "2", "7"}


@pytest.mark.parametrize("resource_id", ["chain", "parquet"])
def test_an_empty_batch_converts_to_an_empty_list(
    tmp_path: pathlib.Path, resource_id: str,
) -> None:
    repo = build_both_formats(tmp_path, a_liftover_chain())

    assert opened(repo, resource_id).convert_coordinates([]) == []


@pytest.mark.parametrize("resource_id", ["chain", "parquet"])
@pytest.mark.parametrize("convert", [
    lambda chain: chain.convert_coordinate("chr1", 5),
    lambda chain: chain.convert_coordinates([("chr1", 5)]),
    lambda chain: chain.convert_coordinates([]),
], ids=["point", "batch", "empty-batch"])
def test_a_conversion_before_open_is_refused(
    tmp_path: pathlib.Path, resource_id: str,
    convert: Callable[[LiftoverChain], object],
) -> None:
    repo = build_both_formats(tmp_path, a_liftover_chain())
    chain = build_liftover_chain_from_resource(repo.get_resource(resource_id))

    assert not chain.is_open()
    with pytest.raises(ValueError, match=f"<{resource_id}> is not open"):
        convert(chain)


@pytest.mark.parametrize("resource_id", ["chain", "parquet"])
def test_a_numpy_position_converts_as_an_int_does(
    tmp_path: pathlib.Path, resource_id: str,
) -> None:
    chain = opened(build_both_formats(tmp_path, a_liftover_chain()),
                   resource_id)
    position: Any = np.int64(5)

    assert chain.convert_coordinate("chr1", position) == \
        ("chr1", 15, "+", 1000)
    assert chain.convert_coordinates([("chr1", position)]) == [
        ("chr1", 15, "+", 1000)]


def test_an_explicit_format_reads_a_table_with_another_name(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    resource_dir = tmp_path / "chain"
    (resource_dir / TABLE_FILE).rename(resource_dir / "table.bin")
    (resource_dir / "genomic_resource.yaml").write_text(
        "type: liftover_chain\nfilename: table.bin\nformat: parquet\n")

    chain = opened(build_filesystem_test_repository(tmp_path), "chain")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)


def write_a_table_named(root: pathlib.Path, filename: str) -> None:
    """Write the default chain as a block table with this ``filename``."""
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(root)
    resource_dir = root / "chain"
    table_file = resource_dir / filename
    table_file.parent.mkdir(exist_ok=True)
    (resource_dir / TABLE_FILE).rename(table_file)
    (resource_dir / "genomic_resource.yaml").write_text(
        f"type: liftover_chain\nfilename: '{filename}'\n")


def open_a_table_named(root: pathlib.Path, filename: str) -> LiftoverChain:
    """Open the default chain from a block table with this ``filename``."""
    write_a_table_named(root, filename)
    return opened(build_filesystem_test_repository(root), "chain")


@pytest.mark.parametrize("filename", [
    "start=7/x.parquet", "chrom=chr9/x.parquet"])
def test_a_directory_named_like_a_column_changes_no_lift(
    tmp_path: pathlib.Path, filename: str,
) -> None:
    chain = open_a_table_named(tmp_path, filename)

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)
    assert chain.convert_coordinates([("chr1", 5)]) == [
        ("chr1", 15, "+", 1000)]


@pytest.mark.parametrize("filename", ["x# 1.parquet", "a?b.parquet"])
def test_a_local_table_name_can_hold_url_and_glob_characters(
    tmp_path: pathlib.Path, filename: str,
) -> None:
    chain = open_a_table_named(tmp_path, filename)
    # The pattern ``a?b.parquet`` also matches this file.
    (tmp_path / "chain" / "axb.parquet").write_bytes(b"not a parquet file")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)
    assert chain.convert_coordinates([("chr1", 5)]) == [
        ("chr1", 15, "+", 1000)]


#: Table names with a glob character, and a file that each name matches
#: when it is read as a pattern.
GLOB_NAMES = {
    "a?b.parquet": "axb.parquet",
    "a*b.parquet": "axb.parquet",
    "a[0].parquet": "a0.parquet",
}


@pytest.mark.parametrize(("filename", "neighbour"), GLOB_NAMES.items())
def test_a_table_name_in_memory_can_hold_glob_characters(
    tmp_path: pathlib.Path, filename: str, neighbour: str,
) -> None:
    write_a_table_named(tmp_path, filename)
    resource_dir = tmp_path / "chain"
    repo = GenomicResourceProtocolRepo(build_inmemory_test_protocol({
        "chain": {
            "genomic_resource.yaml": (
                resource_dir / "genomic_resource.yaml").read_text(),
            filename: (resource_dir / filename).read_bytes(),
            neighbour: b"not a parquet file",
        }}))

    chain = opened(repo, "chain")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)
    assert chain.convert_coordinates([("chr1", 5)]) == [
        ("chr1", 15, "+", 1000)]


# An http URL starts its query at ``?``, so no http GRR serves that name.
@pytest.mark.parametrize("filename", ["a*b.parquet", "a[0].parquet"])
def test_the_http_filesystem_of_duckdb_finds_only_the_literal_name(
    tmp_path: pathlib.Path, filename: str,
) -> None:
    (tmp_path / GLOB_NAMES[filename]).write_bytes(b"neighbour")
    # The class is private and has no public accessor. A chain never shows
    # the paths that ``glob`` returns, so the test calls ``glob`` directly.
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()  # pylint: disable=protected-access

    with serving_http(tmp_path) as url:
        before = filesystem.glob(f"{url}/{filename}")
        (tmp_path / filename).write_bytes(b"table")
        after = filesystem.glob(f"{url}/{filename}")

    assert before == []
    assert after == [f"{url}/{filename}"]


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
def test_the_two_formats_agree_on_any_batch(
    tmp_path: pathlib.Path, queries: list[tuple[str, int]],
) -> None:
    repo = build_both_formats(
        tmp_path, a_chain_with_gaps_strands_and_renames())

    converted = assert_the_formats_agree(repo, queries)

    assert any(lifted is not None for lifted in converted)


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
def test_the_two_formats_skip_zero_size_blocks(
    tmp_path: pathlib.Path, chains: tuple[str, ...],
) -> None:
    builder = a_liftover_chain()
    for chain_text in chains:
        builder = builder.with_chain(chain_text)
    repo = build_both_formats(tmp_path, builder)

    converted = assert_the_formats_agree(
        repo, [("chr1", pos) for pos in range(1, 101)])

    assert any(lifted is not None for lifted in converted)


@pytest.fixture
def batch_cursor() -> Generator[duckdb.DuckDBPyConnection]:
    """Give a cursor of a connection that the reader would open."""
    with liftover_block_table._connect() as connection, \
            connection.cursor() as cursor:
        yield cursor


def a_table_of_three_blocks(root: pathlib.Path) -> str:
    path = root / "blocks.parquet"
    table = liftover_block_table.read_chain_blocks(GAPPED_CHR1.splitlines())
    with path.open("wb") as outfile:
        liftover_block_table.write_block_table(table, outfile)
    return str(path)


def a_batch(size: int) -> list[tuple[str, int]]:
    return [("chr1", 10 + pos) for pos in range(size)]


def plan_operators(
    cursor: duckdb.DuckDBPyConnection, url: str,
    coordinates: list[tuple[str, int]],
) -> set[str]:
    """Return the operator names in the plan of the batch query."""
    query, params = liftover_block_table._prepare_batch_query(
        cursor, url, coordinates)
    rows = cursor.execute(
        f"EXPLAIN (FORMAT json) {query}", params).fetchall()
    names: set[str] = set()
    nodes = [node for _, plan in rows for node in json.loads(plan)]
    while nodes:
        node = nodes.pop()
        names.add(node["name"].strip())
        nodes.extend(node["children"])
    return names


def test_a_large_batch_uses_the_asof_join_operator(
    tmp_path: pathlib.Path, batch_cursor: duckdb.DuckDBPyConnection,
) -> None:
    url = a_table_of_three_blocks(tmp_path)

    operators = plan_operators(batch_cursor, url, a_batch(100))

    assert "ASOF_JOIN" in operators
    assert "NESTED_LOOP_JOIN" not in operators


def test_a_small_batch_keeps_the_nested_loop_join(
    tmp_path: pathlib.Path, batch_cursor: duckdb.DuckDBPyConnection,
) -> None:
    url = a_table_of_three_blocks(tmp_path)

    operators = plan_operators(batch_cursor, url, a_batch(3))

    assert "NESTED_LOOP_JOIN" in operators
    assert "ASOF_JOIN" not in operators


@pytest.mark.parametrize(("size", "expected"), [(63, 64), (64, 0)])
def test_a_batch_of_64_positions_is_the_first_to_lower_the_join_threshold(
    batch_cursor: duckdb.DuckDBPyConnection, size: int, expected: int,
) -> None:
    liftover_block_table._prepare_batch_query(
        batch_cursor, "blocks.parquet", a_batch(size))

    threshold = batch_cursor.execute(
        "SELECT current_setting('asof_loop_join_threshold')").fetchone()

    assert threshold == (expected,)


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


@contextlib.contextmanager
def authed_chain(root: pathlib.Path) -> Generator[LiftoverChain, None, None]:
    """Serve ``root`` over http from a URL with credentials."""
    with serving_http(root) as url:
        authed = url.replace("http://", f"http://alice:{_SECRET}@")
        repo = GenomicResourceProtocolRepo(
            build_fsspec_protocol("authed-chain", authed))
        yield build_liftover_chain_from_resource(repo.get_resource("chain"))


@pytest.mark.parametrize("convert", [
    lambda chain: chain.convert_coordinate("chr1", 5),
    lambda chain: chain.convert_coordinates([("chr1", 5)]),
], ids=["point", "batch"])
def test_a_query_error_carries_no_url_credentials(
    tmp_path: pathlib.Path, convert: Callable[[LiftoverChain], object],
) -> None:
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)

    with authed_chain(tmp_path) as chain:
        chain.open()
        (tmp_path / "chain" / TABLE_FILE).write_bytes(b"not a parquet file")
        with pytest.raises(duckdb.Error) as caught:
            convert(chain)

    messages = [str(error) for error in _error_chain(caught.value)]
    assert "127.0.0.1" in " ".join(messages)
    assert not any(_SECRET in message for message in messages)


def test_an_open_error_carries_no_url_credentials(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    (tmp_path / "chain" / TABLE_FILE).unlink()

    with authed_chain(tmp_path) as chain, \
            pytest.raises(FileNotFoundError) as caught:
        chain.open()

    messages = [str(error) for error in _error_chain(caught.value)]
    assert TABLE_FILE in " ".join(messages)
    assert not any(_SECRET in message for message in messages)


def a_table_that_lacks_tchrom(path: pathlib.Path) -> None:
    pq.write_table(pq.read_table(path).drop_columns(["tchrom"]), path)


def a_table_with_a_32_bit_start(path: pathlib.Path) -> None:
    table = pq.read_table(path)
    index = table.column_names.index("start")
    pq.write_table(table.set_column(
        index, "start", table.column("start").cast(pa.int32())), path)


def a_table_with_two_start_columns(path: pathlib.Path) -> None:
    table = pq.read_table(path)
    pq.write_table(
        table.append_column("start", table.column("start")), path)


def a_table_with_a_start_column_in_another_case(path: pathlib.Path) -> None:
    table = pq.read_table(path)
    pq.write_table(table.add_column(
        0, "Start", pa.array([3] * table.num_rows, pa.int64())), path)


def a_chain_file(path: pathlib.Path) -> None:
    path.write_bytes(gzip.compress(GAPPED_CHR1.encode()))


def a_table_with_a_damaged_footer(path: pathlib.Path) -> None:
    """Overwrite the footer, and keep its length and the magic bytes.

    The extra byte changes the file size, so a manifest update of the test
    updates the checksum of the file.
    """
    data = path.read_bytes()
    length = int.from_bytes(data[-8:-4], "little")
    path.write_bytes(data[:-8 - length] + b"\xff" * (length + 1) + data[-8:])


def a_table_with_a_column_name_that_is_no_utf_8(path: pathlib.Path) -> None:
    table = pq.read_table(path)
    pq.write_table(
        table.append_column("zzzz", pa.nulls(table.num_rows, pa.int64())),
        path)
    path.write_bytes(
        path.read_bytes().replace(b"zzzz", b"\xff\xfe\xff\xfe"))


#: Edits of the data file that ``open()`` refuses, and the refusals.
BAD_TABLES: dict[str, tuple[Callable[[pathlib.Path], None], str]] = {
    "missing-column": (a_table_that_lacks_tchrom, "'tchrom'"),
    "wrong-type": (a_table_with_a_32_bit_start, r"int32 .*'start'.*int64"),
    "doubled-column": (a_table_with_two_start_columns, "2 columns 'start'"),
    "column-in-another-case": (
        a_table_with_a_start_column_in_another_case, "'Start', 'start'"),
    "chain-file": (a_chain_file, "not a readable Parquet file"),
    "damaged-footer": (
        a_table_with_a_damaged_footer, "not a readable Parquet file"),
    "column-name-no-utf-8": (
        a_table_with_a_column_name_that_is_no_utf_8,
        "not a readable Parquet file.*utf-8"),
}


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
@pytest.mark.parametrize(
    ("spoil", "message"), BAD_TABLES.values(), ids=BAD_TABLES.keys())
def test_open_refuses_a_file_that_is_no_block_table(
    tmp_path: pathlib.Path, grr_scheme: str, cached: bool,
    spoil: Callable[[pathlib.Path], None], message: str,
) -> None:
    root = tmp_path / "grr"
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(root)
    spoil(root / "chain" / TABLE_FILE)
    # A repair refuses the file, so only the manifest is updated.
    cli_manage(["repo-manifest", "-R", str(root)])

    with served_repo(root, grr_scheme) as served:
        repo = served
        if cached:
            repo = GenomicResourceCachedRepo(served, str(tmp_path / "cache"))
        chain = build_liftover_chain_from_resource(repo.get_resource("chain"))
        with pytest.raises(MalformedResourceError, match=message) as caught:
            chain.open()

    assert "<chain>" in str(caught.value)
    assert TABLE_FILE in str(caught.value)
    assert not chain.is_open()


class UnreadableFile(io.BytesIO):
    """A file of which each read fails as a redacted http read does."""

    def read(self, size: int | None = -1, /) -> bytes:
        raise OSError("connection lost")


def test_open_lets_a_read_error_through(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    data = (tmp_path / "chain" / TABLE_FILE).read_bytes()
    chain = build_liftover_chain_from_resource(repo.get_resource("chain"))
    monkeypatch.setattr(
        chain.resource, "open_raw_file",
        lambda *_args, **_kwargs: UnreadableFile(data))

    with pytest.raises(OSError, match=r"^connection lost$"):
        chain.open()

    assert not chain.is_open()


def test_open_accepts_a_table_with_an_extra_column(
    tmp_path: pathlib.Path,
) -> None:
    repo = a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    path = tmp_path / "chain" / TABLE_FILE
    table = pq.read_table(path)
    pq.write_table(table.append_column(
        "note", pa.array(["x"] * table.num_rows)), path)

    chain = opened(repo, "chain")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)


def test_open_accepts_a_table_with_a_footer_above_the_first_read(
    tmp_path: pathlib.Path,
) -> None:
    builder = a_liftover_chain().with_chain(
        a_chain_of_unit_blocks("chr1", 10_000, 1))
    repo = a_grr().with_resource("chain", builder.as_parquet()) \
        .build_repo(tmp_path)
    path = tmp_path / "chain" / TABLE_FILE
    pq.write_table(pq.read_table(path), path, row_group_size=100)
    footer_size = int.from_bytes(path.read_bytes()[-8:-4], "little")
    assert footer_size > liftover_block_table._FOOTER_READ_SIZE

    chain = opened(repo, "chain")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 5, "+", 1000)


def test_open_refuses_a_parquet_file_in_the_chain_format(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    (tmp_path / "chain" / "genomic_resource.yaml").write_text(
        f"type: liftover_chain\nfilename: {TABLE_FILE}\nformat: chain\n")
    chain = build_liftover_chain_from_resource(
        build_filesystem_test_repository(tmp_path).get_resource("chain"))

    with pytest.raises(
            MalformedResourceError, match=f"<chain>.*{TABLE_FILE}"):
        chain.open()

    assert not chain.is_open()


#: The block table that GAIn never reads, next to the chain file.
STATISTICS_TABLE = "statistics/blocks.parquet"


def add_a_statistics_table(resource_dir: pathlib.Path) -> bytes:
    """Write a table that lifts ``chr1:5`` to ``chr9:55``."""
    table = liftover_block_table.read_chain_blocks([
        "chain 9 chr1 100 + 0 100 chr9 150 + 50 150 1", "100"])
    path = resource_dir / STATISTICS_TABLE
    path.parent.mkdir(exist_ok=True)
    with path.open("wb") as outfile:
        liftover_block_table.write_block_table(table, outfile)
    return path.read_bytes()


def test_a_statistics_table_next_to_a_chain_file_is_ignored(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)
    add_a_statistics_table(tmp_path / "chain")

    chain = opened(build_filesystem_test_repository(tmp_path), "chain")

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)
    assert chain.convert_coordinates([("chr1", 5)]) == [
        ("chr1", 15, "+", 1000)]


@pytest.mark.parametrize("repair_with", REPAIRS.values(), ids=REPAIRS.keys())
def test_a_repair_writes_no_statistics_table(
    tmp_path: pathlib.Path, repair_with: Callable[[pathlib.Path], None],
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)

    repair_with(tmp_path)

    assert (tmp_path / "chain" / "index.html").is_file()
    assert not (tmp_path / "chain" / STATISTICS_TABLE).exists()


def test_a_repair_leaves_an_existing_statistics_table(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("chain", a_liftover_chain()).build_repo(tmp_path)
    before = add_a_statistics_table(tmp_path / "chain")

    repair(tmp_path)

    assert (tmp_path / "chain" / STATISTICS_TABLE).read_bytes() == before


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
def test_a_table_with_a_moved_block_gives_the_new_target(
    tmp_path: pathlib.Path, cached: bool,
) -> None:
    root, cache = tmp_path / "grr", tmp_path / "cache"
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(root)
    before = opened(chain_repo(root, cache, cached=cached), "chain") \
        .convert_coordinate("chr1", 5)

    a_liftover_chain().as_parquet().with_chain(
        "chain 1000 chr1 100 + 0 100 chr1 150 + 50 150 1\n100",
    ).realize_into(root / "chain")
    repair(root)
    after = opened(chain_repo(root, cache, cached=cached), "chain") \
        .convert_coordinate("chr1", 5)

    assert before == ("chr1", 15, "+", 1000)
    assert after == ("chr1", 55, "+", 1000)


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
    path = tmp_path / "blocks.parquet"
    blocks = liftover_block_table.read_chain_blocks([
        *a_chain_of_unit_blocks("chr2", 150_000, 1).splitlines(),
        *a_chain_of_unit_blocks("chr1", 60_000, 2).splitlines()])

    with path.open("wb") as outfile:
        liftover_block_table.write_block_table(
            liftover_block_table.sort_blocks(blocks), outfile)

    parquet = pq.ParquetFile(path)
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
def test_the_conversions_are_safe_from_several_threads(
    tmp_path: pathlib.Path, scheme: str, run_in_threads: RunInThreads,
) -> None:
    root = tmp_path / "grr"
    build_both_formats(root, a_chain_with_gaps_strands_and_renames())

    with served_repo(root, scheme) as repo:
        chain = opened(repo, "parquet")

        def lift() -> tuple[list, list]:
            return (
                chain.convert_coordinates(QUERIES),
                list(starmap(chain.convert_coordinate, QUERIES[::10])))

        results, errors = run_in_threads(lift, 8)
        expected = (
            chain.convert_coordinates(QUERIES),
            list(starmap(chain.convert_coordinate, QUERIES[::10])))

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
        raise AssertionError("a seek reached the first file")

    def read(self, *_args: object) -> bytes:
        raise AssertionError("a read reached the first file")


@pytest.fixture(params=["locked", "per-thread"])
def positioned_file(
    request: pytest.FixtureRequest,
) -> liftover_block_table._PositionedFile:
    """A file of the bytes 0 to 255, in each mode of `_PositionedFile`."""
    data = bytes(range(256))
    if request.param == "locked":
        return liftover_block_table._PositionedFile(io.BytesIO(data))
    return liftover_block_table._PositionedFile(
        UnreadFile(data), lambda: SizedFile(data))


def test_a_duckdb_file_seeks_from_its_position_and_from_the_end(
    positioned_file: liftover_block_table._PositionedFile,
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
    positioned_file: liftover_block_table._PositionedFile,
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
    positioned_file: liftover_block_table._PositionedFile,
    offset: int, whence: int,
) -> None:
    file = positioned_file
    file.seek(10)

    with pytest.raises(ValueError, match=r"whence|negative"):
        file.seek(offset, whence)

    assert file.tell() == 10


@pytest.mark.parametrize("options", [{}, {"block_size": 1_048_576}])
def test_the_http_filesystem_of_duckdb_reads_blocks_of_64_kib(
    options: dict[str, int],
) -> None:
    filesystem = HTTPFileSystem(**options)
    block_size = filesystem.block_size

    duckdb_fs = liftover_block_table._duckdb_filesystem(filesystem)

    assert duckdb_fs.block_size == 65_536
    assert filesystem.block_size == block_size


def run_threads(*targets: Callable[[], object]) -> None:
    """Run each target in a thread of its own, all at the same time.

    Each thread lives until all targets return, because a later thread
    can get the ident of a thread that ended.
    """
    all_ran = threading.Barrier(len(targets), timeout=10)

    def run(target: Callable[[], object]) -> None:
        target()
        all_ran.wait()

    threads = [
        threading.Thread(target=run, args=(target,)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)


def test_two_threads_read_one_http_duckdb_file_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = bytes(range(256))
    started: dict[int, threading.Event] = {
        0: threading.Event(), 100: threading.Event()}
    overlapped: dict[int, bool] = {}
    reads: dict[int, bytes] = {}

    class WaitingFile(SizedFile):
        """Wait in each ``read`` until the other thread reads too."""

        def read(self, size: int | None = -1) -> bytes:
            position = self.tell()
            started[position].set()
            overlapped[position] = started[100 - position].wait(5)
            return super().read(size)

    monkeypatch.setattr(
        HTTPFileSystem, "_open", lambda *_args, **_kwargs: WaitingFile(data))
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()
    file = filesystem.open("http://grr.example/blocks.parquet", "rb")

    def read_at(position: int) -> None:
        file.seek(position)
        reads[position] = file.read(4)

    run_threads(lambda: read_at(0), lambda: read_at(100))

    assert reads == {0: data[:4], 100: data[100:104]}
    assert overlapped == {0: True, 100: True}


@dataclass
class FakeHttpOpens:
    """The calls of a patched ``HTTPFileSystem._open``, and their files."""

    calls: list[tuple[tuple, dict[str, Any]]] = field(default_factory=list)
    files: list[SizedFile] = field(default_factory=list)


@pytest.fixture
def http_opens(monkeypatch: pytest.MonkeyPatch) -> FakeHttpOpens:
    """Make each http open give a fake file of the bytes 0 to 255."""
    opens = FakeHttpOpens()

    def open_a_fake(
        _filesystem: HTTPFileSystem, *args: object, **kwargs: object,
    ) -> SizedFile:
        opens.calls.append((args, kwargs))
        opens.files.append(SizedFile(bytes(range(256))))
        return opens.files[-1]

    monkeypatch.setattr(HTTPFileSystem, "_open", open_a_fake)
    return opens


def open_an_http_duckdb_file(
    **kwargs: Any,
) -> liftover_block_table._PositionedFile:
    filesystem = liftover_block_table._DuckDBHTTPFileSystem()
    file = filesystem.open(
        "http://grr.example/blocks.parquet", "rb", **kwargs)
    assert isinstance(file, liftover_block_table._PositionedFile)
    return file


def test_an_http_duckdb_file_opens_one_file_for_each_reading_thread(
    http_opens: FakeHttpOpens,
) -> None:
    file = open_an_http_duckdb_file(
        block_size=1024, cache_options={"maxblocks": 2},
        cache_type="bytes", headers={"X-Probe": "1"})
    [(first_args, first_kwargs)] = http_opens.calls
    reads: list[bytes] = []

    def read_twice(position: int) -> None:
        file.seek(position)
        reads.append(file.read(2) + file.read(2))

    file.tell()
    calls_after_tell = len(http_opens.calls)
    run_threads(lambda: read_twice(10), lambda: read_twice(200))
    file.close()

    assert calls_after_tell == 1
    assert sorted(reads) == [bytes(range(10, 14)), bytes(range(200, 204))]
    assert first_kwargs["headers"] == {"X-Probe": "1"}
    assert "size" not in first_kwargs
    assert http_opens.calls[1:] == [
        (first_args, {**first_kwargs, "size": 256})] * 2
    assert [fake.closed for fake in http_opens.files] == [True] * 3


def test_an_http_duckdb_file_closes_the_file_of_each_thread_on_exit(
    http_opens: FakeHttpOpens,
) -> None:
    with open_an_http_duckdb_file() as file:
        run_threads(file.read, file.read)

    assert [fake.closed for fake in http_opens.files] == [True] * 3


def test_a_closed_http_duckdb_file_opens_no_file_for_a_new_thread(
    http_opens: FakeHttpOpens,
) -> None:
    file = open_an_http_duckdb_file()
    file.close()

    with pytest.raises(ValueError, match="closed file"):
        file.read(4)

    assert len(http_opens.calls) == 1


def test_a_seek_and_a_readinto_each_open_the_file_of_their_thread(
    http_opens: FakeHttpOpens,
) -> None:
    file = open_an_http_duckdb_file()

    run_threads(lambda: file.seek(10), lambda: file.readinto(bytearray(4)))

    assert len(http_opens.calls) == 3


class FakeStreamFile(HTTPStreamFile):
    """A fake http file of a server without range reads."""

    # The base ``__init__`` sends a GET request, and this fake has no server.
    def __init__(self, file: io.BytesIO) -> None:  # pylint: disable=super-init-not-called
        self._data = file

    def seek(self, loc: int, whence: int = 0) -> int:
        return self._data.seek(loc, whence)

    def read(self, length: int = -1) -> bytes:
        return self._data.read(length)

    def close(self) -> None:
        self._data.close()


@pytest.mark.parametrize(("filesystem_class", "wrap"), [
    (LocalFileSystem, lambda file: file),
    (HTTPFileSystem, FakeStreamFile),
], ids=["local", "http-stream"])
def test_the_other_duckdb_files_are_one_file_under_a_lock(
    monkeypatch: pytest.MonkeyPatch,
    filesystem_class: type[AbstractFileSystem],
    wrap: Callable[[io.BytesIO], Any],
) -> None:
    data = bytes(range(256))
    opens: list[str] = []
    reading = threading.Event()
    overlaps: list[bool] = []

    class SlowFile(SizedFile):
        """Record in each ``read`` if another ``read`` runs."""

        def read(self, size: int | None = -1) -> bytes:
            overlaps.append(reading.is_set())
            reading.set()
            time.sleep(0.05)
            result = super().read(size)
            reading.clear()
            return result

    def open_a_fake(
        _filesystem: AbstractFileSystem, path: str,
        *_args: object, **_kwargs: object,
    ) -> Any:
        opens.append(path)
        return wrap(SlowFile(data))

    monkeypatch.setattr(filesystem_class, "_open", open_a_fake)
    duckdb_fs = liftover_block_table._duckdb_filesystem(filesystem_class())
    file = duckdb_fs.open("/blocks.parquet", "rb")
    reads: dict[int, bytes] = {}

    def read_at(position: int) -> None:
        file.seek(position)
        reads[position] = file.read(4)

    run_threads(lambda: read_at(0), lambda: read_at(100))

    assert reads == {0: data[:4], 100: data[100:104]}
    assert overlaps == [False, False]
    assert len(opens) == 1


class HookedFile:
    """A proxy of a file that calls ``after_seek`` after each ``seek``."""

    def __init__(self, file: Any, after_seek: Callable[[], object]) -> None:
        self._file = file
        self._after_seek = after_seek

    def seek(self, offset: int, whence: int = 0) -> int:
        position: int = self._file.seek(offset, whence)
        self._after_seek()
        return position

    def __getattr__(self, name: str) -> Any:
        return getattr(self._file, name)


@pytest.fixture
def memory_path() -> Generator[str, None, None]:
    """The path of a memory file of the bytes 0 to 255."""
    filesystem = MemoryFileSystem()
    path = "/gain-2820/blocks.parquet"
    filesystem.pipe_file(path, bytes(range(256)))
    yield path
    filesystem.rm("/gain-2820", recursive=True)


#: The two ways to open a memory file a second time.
second_filesystems = pytest.mark.parametrize("second_filesystem", [
    liftover_block_table._duckdb_filesystem(MemoryFileSystem()),
    MemoryFileSystem(),
], ids=["duckdb", "stock"])


@second_filesystems
def test_a_read_of_a_second_open_does_not_move_a_duckdb_memory_file(
    monkeypatch: pytest.MonkeyPatch,
    memory_path: str,
    second_filesystem: AbstractFileSystem,
) -> None:
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    first = duckdb_fs.open(memory_path, "rb")
    second = second_filesystem.open(memory_path, "rb")
    second_reads: list[bytes] = []

    def read_the_second_file() -> None:
        second.seek(100)
        second_reads.append(second.read(4))

    # The hook runs between the inner ``seek`` and the inner ``read``.
    monkeypatch.setattr(
        first, "_file", HookedFile(first._file, read_the_second_file))
    first.seek(10)

    data = first.read(4)

    assert second_reads == [bytes([100, 101, 102, 103])]
    assert data == bytes([10, 11, 12, 13])


@second_filesystems
def test_a_second_open_does_not_move_a_duckdb_memory_file(
    monkeypatch: pytest.MonkeyPatch,
    memory_path: str,
    second_filesystem: AbstractFileSystem,
) -> None:
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    first = duckdb_fs.open(memory_path, "rb")
    second_positions: list[int] = []

    def open_a_second_file() -> None:
        second = second_filesystem.open(memory_path, "rb")
        second_positions.append(second.tell())

    # The hook runs between the inner ``seek`` and the inner ``read``.
    monkeypatch.setattr(
        first, "_file", HookedFile(first._file, open_a_second_file))
    first.seek(10)

    data = first.read(4)

    assert second_positions == [0]
    assert data == bytes([10, 11, 12, 13])


def test_a_read_of_a_duckdb_memory_file_moves_its_position(
    memory_path: str,
) -> None:
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    file = duckdb_fs.open(memory_path, "rb")

    first = file.read(2)
    second = file.read(2)
    relative = file.seek(100, 1)
    position = file.tell()
    rest = file.read()

    assert first + second == bytes([0, 1, 2, 3])
    assert relative == position == 104
    assert rest == bytes(range(104, 256))
    assert file.tell() == 256


def test_a_duckdb_memory_file_has_the_size_and_the_read_of_a_stock_file(
    memory_path: str,
) -> None:
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    file = duckdb_fs.open(memory_path, "rb")

    assert file.size == 256
    assert file.read(None) == bytes(range(256))


def test_a_readline_of_a_duckdb_memory_file_does_not_move_a_stock_file(
    memory_path: str,
) -> None:
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    file = duckdb_fs.open(memory_path, "rb")
    stock = MemoryFileSystem().open(memory_path, "rb")
    stock.seek(100)

    line = file.readline()

    assert line == bytes(range(11))
    assert stock.tell() == 100


def test_an_open_of_a_duckdb_memory_file_does_not_copy_the_file(
    memory_path: str,
) -> None:
    # DuckDB opens the file many times in one query, and it asks for the
    # size after an open.
    file_size = 4 * 1024 * 1024
    duckdb_fs = liftover_block_table._duckdb_filesystem(MemoryFileSystem())
    duckdb_fs.pipe_file(memory_path, bytes(file_size))
    # The first ``size`` of a stored file copies the bytes of the caller.
    assert duckdb_fs.size(memory_path) == file_size

    tracemalloc.start()
    try:
        with duckdb_fs.open(memory_path, "rb") as file:
            file.seek(-4, 2)
            data = file.read(4)
            size = duckdb_fs.size(memory_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert data == bytes(4)
    assert size == file_size
    assert peak < file_size // 4


# fsspec leaves ``_rm`` and ``sign`` abstract in `LocalFileSystem` too, and
# a query that only reads needs neither of them.
class _RecordingLocalFileSystem(LocalFileSystem):  # pylint: disable=abstract-method
    """A local filesystem that records its opens and its reads.

    A record is the number of the `_PositionedFile` and the ident of the
    thread. A file for each thread repeats the arguments of the first
    open, ``number`` too, and adds the ``size`` of the first file. The
    records leave the first open out.
    """

    opens: ClassVar[list[tuple[int, int]]] = []
    reads: ClassVar[list[tuple[int, int]]] = []

    def _open(
        self, path: str, *_args: Any, number: int, size: int | None = None,
        **_kwargs: Any,
    ) -> Any:
        reads = self.reads

        class RecordingFile(SizedFile):
            def read(self, size: int | None = -1) -> bytes:
                reads.append((number, threading.get_ident()))
                return super().read(size)

        if size is not None:
            self.opens.append((number, threading.get_ident()))
        return RecordingFile(pathlib.Path(path).read_bytes())


# ``_rm`` and ``sign`` stay abstract, as in `_RecordingLocalFileSystem`.
class _PerThreadLocalFileSystem(  # pylint: disable=abstract-method
        liftover_block_table._PositionedReads,
        _RecordingLocalFileSystem):
    """A local filesystem with a file for each thread that reads.

    It gives each `_PositionedFile` a new ``number``.
    """

    protocol = "perthread"
    _file_for_each_thread = True
    numbers: ClassVar[itertools.count] = itertools.count()

    @classmethod
    def _strip_protocol(cls, path: str) -> str:
        return str(path).removeprefix("perthread://")

    def _open(self, path: str, *args: Any, **kwargs: Any) -> Any:
        return super()._open(
            path, *args, number=next(self.numbers), **kwargs)


def test_a_duckdb_query_opens_one_file_for_each_file_and_thread(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "rows.parquet"
    pq.write_table(
        pa.table({"a": list(range(200_000))}), path, row_group_size=1_000)
    opens: list[tuple[int, int]] = []
    reads: list[tuple[int, int]] = []
    monkeypatch.setattr(_RecordingLocalFileSystem, "opens", opens)
    monkeypatch.setattr(_RecordingLocalFileSystem, "reads", reads)

    with duckdb.connect(config={"threads": 4}) as connection:
        connection.register_filesystem(_PerThreadLocalFileSystem())
        total = connection.execute(
            "SELECT sum(a) FROM read_parquet($url)",
            {"url": f"perthread://{path}"}).fetchone()

    assert pq.ParquetFile(path).num_row_groups == 200
    assert total == (sum(range(200_000)),)
    # A thread that reads a file one time cannot show a second open.
    assert any(
        count > 1 and ident != threading.get_ident()
        for (_, ident), count in Counter(reads).items())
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
    """Make fsspec and DuckDB read http files in blocks of 16 KiB.

    fsspec caches a filesystem instance by its constructor arguments, so
    the fixture clears the cache: a cached instance keeps its block size.
    """
    filesystems = (HTTPFileSystem, liftover_block_table._DuckDBHTTPFileSystem)  # pylint: disable=protected-access
    monkeypatch.setattr(fsspec_http, "DEFAULT_BLOCK_SIZE", 16 * 1024)
    monkeypatch.setattr(
        liftover_block_table, "_DUCKDB_HTTP_BLOCK_SIZE", 16 * 1024)
    for filesystem in filesystems:
        filesystem.clear_instance_cache()
    yield
    for filesystem in filesystems:
        filesystem.clear_instance_cache()


@pytest.mark.grr_http
@pytest.mark.usefixtures("small_http_blocks")
def test_the_http_queries_agree_with_the_file_queries_over_many_row_groups(
    tmp_path: pathlib.Path, grr_scheme: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        liftover_block_table, "BLOCK_TABLE_ROW_GROUP_SIZE", 100)
    builder = a_liftover_chain()
    for contig in range(1, 21):
        builder = builder.with_chain(a_chain_of_many_blocks(contig, 1000))
    root = tmp_path / "grr"
    a_grr().with_resource("chain", builder.as_parquet()).build_repo(root)
    rng = random.Random(2750)  # ruff: ignore[suspicious-non-cryptographic-random-usage]
    queries = [
        (f"chr{rng.randint(1, 20)}", rng.randrange(15_000))
        for _ in range(2000)]

    with served_repo(root, "file") as local:
        expected = opened(local, "chain").convert_coordinates(queries)
    with served_repo(root, grr_scheme) as served:
        resource = served.get_resource("chain")
        proto = resource.proto
        assert isinstance(proto, FsspecReadOnlyProtocol)
        block_size = liftover_block_table._duckdb_filesystem(  # pylint: disable=protected-access
            proto.filesystem).block_size
        chain = build_liftover_chain_from_resource(resource).open()
        lifted = [chain.convert_coordinates(queries) for _ in range(3)]

    assert block_size == 16 * 1024
    assert pq.ParquetFile(
        root / "chain" / TABLE_FILE).num_row_groups == 200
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


@pytest.mark.parametrize(("chain_text", "message"), [
    (("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1 1\n"
      "chain 10 chr1 20 + 10 20 chr1 20 + 10 20 2\n10\n"),
     "chain '1' has no last block line"),
    ("10\n", "a block line comes before any chain header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1\n",
     "invalid block line"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n9\n",
     "the blocks of chain '1' do not match its header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 12 1\n10\n",
     "the blocks of chain '1' do not match its header"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 1 1\n",
     "chain '1' has no last block line"),
    ("chain 10 chr1 abc + 0 10 chr1 20 + 0 10 1\n10\n",
     re.escape("'chain 10 chr1 abc + 0 10 chr1 20 + 0 10 1'")),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\nabc 1 1\n5\n",
     "'abc 1 1'"),
    (f"chain 10 chr1 20 + 0 10 chr1 {2 ** 63} + 0 10 1\n10\n",
     re.escape(f"'chain 10 chr1 20 + 0 10 chr1 {2 ** 63} + 0 10 1'")),
    (f"chain {2 ** 63} chr1 20 + 0 10 chr1 20 + 0 10 1\n10\n",
     re.escape(f"'chain {2 ** 63} chr1 20 + 0 10 chr1 20 + 0 10 1'")),
    (f"chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n5 {2 ** 63} 1\n4\n",
     f"'5 {2 ** 63} 1'"),
    (f"chain 10 chr1 20 + 9 10 chr1 20 + 0 10 1\n{2 ** 63 - 1}\n",
     f"'{2 ** 63 - 1}'"),
    (f"chain 10 chr1 20 + 0 10 chr1 20 + 9 10 1\n{2 ** 63 - 1}\n",
     f"'{2 ** 63 - 1}'"),
    (f"chain 10 chr1 20 + 0 10 chr1 0 - {2 ** 63 - 1} 10 1\n10\n",
     "a block coordinate does not fit in 64 bits: '10'"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n1_0\n", "'1_0'"),
    (f"chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1\n{'9' * 5000}\n",
     f"a number does not fit in 64 bits: '{'9' * 5000}'"),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 10 \x1b[2K\n5 1 1\n",
     re.escape(r"chain '\x1b[2K' has no last block line")),
    ("chain 10 chr1 20 + 0 10 chr1 20 + 0 12 \x1b[2K\n10\n",
     re.escape(r"the blocks of chain '\x1b[2K' do not match its header")),
], ids=[
    "header-before-last-block", "block-before-header", "two-field-block",
    "short-source", "short-target", "file-ends-in-a-chain",
    "source-size-not-a-number", "block-size-not-a-number",
    "target-size-over-64-bits", "score-over-64-bits", "gap-over-64-bits",
    "block-end-over-64-bits", "target-block-end-over-64-bits",
    "reverse-target-block-start-under-64-bits",
    "block-size-with-an-underscore", "block-size-of-5000-digits",
    "escape-sequence-in-the-chain-id",
    "escape-sequence-in-the-id-of-a-short-chain",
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
