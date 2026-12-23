"""The block table of a liftover chain.

The block table is a Parquet file with one row for each aligned block of
a UCSC chain file (ADR 0051). The repair writes it to
``statistics/blocks.parquet`` of the chain resource, and
`gain.genomic_resources.liftover_chain.LiftoverChain` reads it with
DuckDB. The command ``liftover_chain_to_parquet`` writes the same table
to a file that the caller names.

A row holds ``chrom, start, end, tchrom, tstart, tend, strand, score,
chain_id``. ``[start, end)`` is the 0-based half-open source interval.
``[tstart, tend)`` is the 0-based half-open target interval on the
forward strand of the target. The rows are sorted by ``chrom, start``.
"""

from __future__ import annotations

import functools
import re
import threading
from array import array
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import IO, TYPE_CHECKING, Any, Final
from urllib.parse import urlparse

import fsspec
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from fsspec.implementations.http import HTTPFileSystem, HTTPStreamFile

from gain import logging
from gain.genomic_resources.cached_repository import CachingProtocol
from gain.genomic_resources.fsspec_protocol import FsspecReadOnlyProtocol
from gain.genomic_resources.fsspec_redaction import (
    _run_redacting_url_credentials,
)
from gain.genomic_resources.repository import (
    GenomicResource,
    ReadWriteRepositoryProtocol,
)

if TYPE_CHECKING:
    # DuckDB is imported at the first lookup: a DuckDB 2 build stops with
    # SIGILL on a CPU without AVX2, and ``import gain.grr`` must not.
    import duckdb

logger = logging.getLogger(__name__)

#: The resource-relative path of the block table.
BLOCK_TABLE_FILENAME = "statistics/blocks.parquet"

#: The number of rows in each row group of the block table.
BLOCK_TABLE_ROW_GROUP_SIZE = 100_000

#: The compression of the block table.
BLOCK_TABLE_COMPRESSION: Final = "zstd"

#: The version of the table format. The statistics hash of a chain
#: carries it, so a change of the format rebuilds each table.
BLOCK_TABLE_FORMAT_VERSION = 1

_INT64_MIN = -2 ** 63
_INT64_MAX = 2 ** 63 - 1

#: A number of a chain file. ``int()`` alone also accepts other
#: spellings, for example ``1_0``.
_NUMBER = re.compile(r"-?[0-9]+")

BLOCK_TABLE_SCHEMA = pa.schema([
    ("chrom", pa.string()),
    ("start", pa.int64()),
    ("end", pa.int64()),
    ("tchrom", pa.string()),
    ("tstart", pa.int64()),
    ("tend", pa.int64()),
    ("strand", pa.string()),
    ("score", pa.int64()),
    ("chain_id", pa.string()),
])


class ChainFormatError(ValueError):
    """A chain file that the block table builder cannot read."""


@dataclass(frozen=True)
class _ChainHeader:
    score: int
    chrom: str
    start: int
    end: int
    tchrom: str
    tsize: int
    strand: str
    tstart: int
    tend: int
    chain_id: str | None


def _fit_in_64_bits(values: Sequence[int]) -> bool:
    return min(values) >= _INT64_MIN and max(values) <= _INT64_MAX


def _parse_number(field: str) -> int:
    if _NUMBER.fullmatch(field) is None:
        raise ValueError(f"not a number: {field!r}")
    return int(field)


def _parse_numbers(fields: list[str], numeric: Sequence[str]) -> list[int]:
    """Parse the ``numeric`` fields of the line that has ``fields``."""
    try:
        numbers = [_parse_number(field) for field in numeric]
    except ValueError as error:
        raise ChainFormatError(
            f"a field is not a number: {' '.join(fields)!r}") from error
    if not _fit_in_64_bits(numbers):
        raise ChainFormatError(
            f"a number does not fit in 64 bits: {' '.join(fields)!r}")
    return numbers


def _parse_header(fields: list[str]) -> _ChainHeader:
    line = " ".join(fields)
    if len(fields) not in {12, 13}:
        raise ChainFormatError(f"invalid chain header: {line!r}")
    if fields[4] != "+":
        raise ChainFormatError(
            f"the source strand of a chain must be +: {line!r}")
    if fields[9] not in {"+", "-"}:
        raise ChainFormatError(
            f"the target strand of a chain must be + or -: {line!r}")
    # The table does not hold the source size, but the line is malformed
    # when the source size is not a number.
    score, _size, start, end, tsize, tstart, tend = _parse_numbers(
        fields, [fields[i] for i in (1, 3, 5, 6, 8, 10, 11)])
    return _ChainHeader(
        score=score,
        chrom=fields[2],
        start=start,
        end=end,
        tchrom=fields[7],
        tsize=tsize,
        strand=fields[9],
        tstart=tstart,
        tend=tend,
        chain_id=fields[12] if len(fields) == 13 else None,
    )


class _BlockColumns:
    """The columns of the block table, filled one block at a time."""

    def __init__(self) -> None:
        self.chrom: list[str] = []
        self.start = array("q")
        self.end = array("q")
        self.tchrom: list[str] = []
        self.tstart = array("q")
        self.tend = array("q")
        self.strand: list[str] = []
        self.score = array("q")
        self.chain_id: list[str | None] = []

    def add(
        self, header: _ChainHeader, start: int, tstart: int, size: int,
        fields: list[str],
    ) -> None:
        """Add one block; ``tstart`` is on the strand of the chain.

        ``fields`` are the fields of the block line, for the error of a
        coordinate that does not fit in 64 bits.

        A block of size zero or less adds no row, as in ``pyliftover``,
        which lifts no position through such a block.
        """
        if header.strand == "-":
            forward_tstart = header.tsize - tstart - size
        else:
            forward_tstart = tstart
        if not _fit_in_64_bits((
                start, start + size, forward_tstart, forward_tstart + size)):
            raise ChainFormatError(
                f"a block coordinate does not fit in 64 bits: "
                f"{' '.join(fields)!r}")
        if size <= 0:
            return
        self.chrom.append(header.chrom)
        self.start.append(start)
        self.end.append(start + size)
        self.tchrom.append(header.tchrom)
        self.tstart.append(forward_tstart)
        self.tend.append(forward_tstart + size)
        self.strand.append(header.strand)
        self.score.append(header.score)
        self.chain_id.append(header.chain_id)

    def to_table(self) -> pa.Table:
        return pa.Table.from_arrays([
            pa.array(self.chrom, pa.string()),
            pa.array(np.frombuffer(self.start, dtype=np.int64)),
            pa.array(np.frombuffer(self.end, dtype=np.int64)),
            pa.array(self.tchrom, pa.string()),
            pa.array(np.frombuffer(self.tstart, dtype=np.int64)),
            pa.array(np.frombuffer(self.tend, dtype=np.int64)),
            pa.array(self.strand, pa.string()),
            pa.array(np.frombuffer(self.score, dtype=np.int64)),
            pa.array(self.chain_id, pa.string()),
        ], schema=BLOCK_TABLE_SCHEMA)


def _data_lines(lines: Iterable[str]) -> Iterator[list[str]]:
    for line in lines:
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        yield fields


def _check_chain_end(header: _ChainHeader, end: int, tend: int) -> None:
    """Refuse a chain whose last block does not end where its header says."""
    if end != header.end or tend != header.tend:
        raise ChainFormatError(
            f"the blocks of chain {header.chain_id!r} do not match "
            f"its header")


def read_chain_blocks(lines: Iterable[str]) -> pa.Table:
    """Read the blocks of a UCSC chain file into an unsorted block table.

    Parameters
    ----------
    lines : iterable of str
        The lines of the chain file.

    Returns
    -------
    pyarrow.Table
        One row for each aligned block, in file order, with the schema
        `BLOCK_TABLE_SCHEMA`.

    Raises
    ------
    ChainFormatError
        If a line of the file does not fit the chain format, a number
        or a block coordinate does not fit in 64 bits, or the blocks of
        a chain do not end where its header says.
    """
    columns = _BlockColumns()
    header: _ChainHeader | None = None
    start = tstart = 0
    for fields in _data_lines(lines):
        if fields[0] == "chain":
            if header is not None:
                raise ChainFormatError(
                    f"chain {header.chain_id!r} has no last block line")
            header = _parse_header(fields)
            start, tstart = header.start, header.tstart
            continue
        if header is None:
            raise ChainFormatError(
                f"a block line comes before any chain header: {fields}")
        if len(fields) not in {1, 3}:
            raise ChainFormatError(f"invalid block line: {fields}")
        size, *gaps = _parse_numbers(fields, fields)
        columns.add(header, start, tstart, size, fields)
        if gaps:
            start += size + gaps[0]
            tstart += size + gaps[1]
            continue
        _check_chain_end(header, start + size, tstart + size)
        header = None
    if header is not None:
        raise ChainFormatError(
            f"chain {header.chain_id!r} has no last block line")
    return columns.to_table()


def sort_blocks(table: pa.Table) -> pa.Table:
    """Sort a block table by ``chrom, start``."""
    return table.sort_by([("chrom", "ascending"), ("start", "ascending")])


def count_overlapping_blocks(table: pa.Table) -> int:
    """Count the blocks whose source interval overlaps an earlier block.

    Parameters
    ----------
    table : pyarrow.Table
        A block table sorted by ``chrom, start``.

    Returns
    -------
    int
        The number of blocks that start before the end of a block that
        sorts before them on the same contig. Zero means that no two
        source blocks overlap.
    """
    if table.num_rows < 2:
        return 0
    chrom = table.column("chrom").combine_chunks()
    start = table.column("start").to_numpy()
    end = table.column("end").to_numpy()
    same_chrom = pc.equal(chrom[1:], chrom[:-1]).to_numpy(
        zero_copy_only=False)
    # The end of the furthest reaching block so far on the same contig.
    reach = end.copy()
    boundaries = np.flatnonzero(~same_chrom) + 1
    for segment in np.split(np.arange(len(end)), boundaries):
        reach[segment] = np.maximum.accumulate(end[segment])
    return int(np.count_nonzero(same_chrom & (start[1:] < reach[:-1])))


def write_block_table(table: pa.Table, outfile: IO) -> None:
    """Write a sorted block table to ``outfile`` as Parquet."""
    pq.write_table(
        table, outfile,
        compression=BLOCK_TABLE_COMPRESSION,
        row_group_size=BLOCK_TABLE_ROW_GROUP_SIZE)


def build_block_table(resource: GenomicResource, chain_filename: str) -> bool:
    """Build the block table of a liftover chain resource.

    The function reads the chain file of the resource and writes the
    table to `BLOCK_TABLE_FILENAME`. When the source blocks of the chain
    overlap, the function writes no table, deletes a table that an older
    build left, and logs a warning.

    Parameters
    ----------
    resource : GenomicResource
        A ``liftover_chain`` resource in a writable repository.
    chain_filename : str
        The name of the chain file of the resource.

    Returns
    -------
    bool
        True when the function wrote the table, False when the chain has
        overlapping blocks.
    """
    with resource.open_raw_file(
            chain_filename, "rt", compression=True) as chain_file:
        table = sort_blocks(read_chain_blocks(chain_file))

    overlaps = count_overlapping_blocks(table)
    if overlaps:
        logger.warning(
            "liftover chain <%s> has %d source blocks that overlap other "
            "blocks; no block table is built for it",
            resource.resource_id, overlaps)
        proto = resource.proto
        if resource.file_exists(BLOCK_TABLE_FILENAME):
            assert isinstance(proto, ReadWriteRepositoryProtocol)
            proto.delete_resource_file(resource, BLOCK_TABLE_FILENAME)
        return False

    with resource.proto.open_raw_file(
            resource, BLOCK_TABLE_FILENAME, "wb") as outfile:
        write_block_table(table, outfile)
    return True


class MissingBlockTableError(Exception):
    """A block table lookup on a liftover chain that has no block table."""

    def __init__(self, resource_id: str):
        super().__init__(
            f"liftover chain <{resource_id}> has no block table "
            f"({BLOCK_TABLE_FILENAME}); repair the resource to build it")
        self.resource_id = resource_id


class _PositionedFile:
    """A file that keeps a read position for each thread.

    DuckDB 2 reads several row groups at the same time, and its threads
    share one file object. Each of its reads is a ``seek`` and then a
    ``read``, and an fsspec file keeps one position for all threads, so
    a ``seek`` of another thread can come between the two calls
    (#2750). Here ``seek``, ``read`` and ``tell`` work on the position
    of the calling thread. The other attributes are the attributes of
    the first file, ``file``.

    Without ``open_file``, a ``read`` seeks ``file`` and reads it under
    one lock, so the reads of all threads run one at a time. With
    ``open_file``, each thread reads a file of its own, which
    ``open_file`` opens at the first ``read``, ``readinto`` or ``seek``
    of the thread. The reads of different threads then run at the same
    time, and no thread evicts the block cache of another (#2754).
    """

    def __init__(
        self, file: IO[bytes],
        open_file: Callable[[], IO[bytes]] | None = None,
    ) -> None:
        self._file = file
        self._open_file = open_file
        self._read_lock = threading.Lock()
        self._local = threading.local()
        self._files_lock = threading.Lock()
        # Keyed by thread ident, not in ``self._local``: a DuckDB worker
        # thread gets a new Python thread state at each call into the
        # filesystem, and that empties its ``threading.local`` data.
        self._files: dict[int, IO[bytes]] = {}

    def _position(self) -> int:
        position: int = getattr(self._local, "position", 0)
        return position

    def _thread_file(self) -> tuple[IO[bytes], AbstractContextManager]:
        """Return the file that the calling thread reads, and its lock."""
        if self._open_file is None:
            return self._file, self._read_lock
        ident = threading.get_ident()
        with self._files_lock:
            file = self._files.get(ident)
        if file is None:
            if self._file.closed:
                raise ValueError("I/O operation on closed file.")
            file = self._open_file()
            with self._files_lock:
                self._files[ident] = file
        return file, nullcontext()

    def seek(self, offset: int, whence: int = 0) -> int:
        """Move the position of the calling thread only."""
        if whence not in {0, 1, 2}:
            raise ValueError(f"invalid whence: {whence}")
        file, lock = self._thread_file()
        if whence == 0:
            position = offset
        elif whence == 1:
            position = self._position() + offset
        else:
            with lock:
                position = file.seek(offset, 2)
        if position < 0:
            raise ValueError(f"negative seek position: {position}")
        self._local.position = position
        return position

    def tell(self) -> int:
        """Return the position of the calling thread."""
        return self._position()

    def read(self, size: int = -1) -> bytes:
        """Read at the position of the calling thread, then move it."""
        position = self._position()
        file, lock = self._thread_file()
        with lock:
            file.seek(position)
            data = file.read(size)
        self._local.position = position + len(data)
        return data

    def readinto(self, buffer: Any) -> int:
        """Read into ``buffer`` at the position of the calling thread."""
        view = memoryview(buffer).cast("B")
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)

    def close(self) -> None:
        """Close the first file and each file that a thread opened."""
        with self._files_lock:
            files = [self._file, *self._files.values()]
        for file in files:
            file.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._file, name)

    def __enter__(self) -> _PositionedFile:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class _PositionedReads(fsspec.AbstractFileSystem):  # pylint: disable=abstract-method
    """Open each file for binary reads as a `_PositionedFile`.

    The mixin goes first in the bases of a filesystem class, and the
    filesystem serves only the DuckDB registration: the GRR keeps its
    own filesystem, and its files keep the stock fsspec behavior.

    A class with ``_file_for_each_thread`` set gives each reading thread
    a file of its own. The other classes read one file under a lock:
    the ``_open`` of the memory filesystem returns the one stored file
    for each open, so a second open gives no second file.
    """

    _file_for_each_thread = False

    def _open(
        self, path: str, mode: str = "rb", block_size: int | None = None,
        autocommit: bool = True,  # ruff: ignore[boolean-type-hint-positional-argument, boolean-default-value-positional-argument]
        cache_options: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        open_file = functools.partial(
            super()._open, path, mode, block_size=block_size,
            autocommit=autocommit, cache_options=cache_options, **kwargs)
        file = open_file()
        if mode != "rb":
            return file
        # A server without range reads gives a stream file, and an open
        # with a known size would give a ranged file that fails.
        if not self._file_for_each_thread or \
                isinstance(file, HTTPStreamFile):
            return _PositionedFile(file)
        # The size of the first file spares each open a HEAD request.
        return _PositionedFile(
            file, functools.partial(open_file, size=file.size))


class _DuckDBHTTPFileSystem(_PositionedReads, HTTPFileSystem):  # pylint: disable=abstract-method
    """The fsspec HTTP filesystem, with the ``modified`` that DuckDB calls.

    ``HTTPFileSystem`` inherits the abstract ``modified``, which raises
    ``NotImplementedError``. The class serves only the DuckDB
    registration: the GRR keeps its own filesystem.

    Each DuckDB thread reads a file of its own, with its own block cache,
    so the reads of the threads run at the same time (#2754).
    """

    _file_for_each_thread = True

    def modified(self, path: str) -> datetime:
        """Return the ``Last-Modified`` time of a file, or the epoch."""
        stamp: str | None = self.info(path).get("Last-Modified")
        if not stamp:
            return datetime.fromtimestamp(0, tz=UTC)
        return parsedate_to_datetime(stamp)


#: The target position of a 0-based source position ``q.pos`` in a block
#: ``b``, 0-based on the forward strand of the target. The point query
#: and the batch query share it.
_TARGET_POSITION_SQL = """
    CASE WHEN b.strand = '-'
        THEN b.tend - 1 - (q.pos - b.start)
        ELSE b.tstart + (q.pos - b.start)
    END
"""

# ruff: ignore[hardcoded-sql-expression] -- the expression is a constant
_POINT_QUERY = f"""
    SELECT
        b.tchrom, {_TARGET_POSITION_SQL}, b.strand, b.score
    FROM read_parquet($url) AS b, (SELECT $pos::BIGINT AS pos) AS q
    WHERE b.chrom = $chrom AND b.start <= q.pos AND q.pos < b."end"
    ORDER BY b.start
    LIMIT 1
"""

_BATCH_QUERY = """
    WITH b AS (
        SELECT chrom, start, "end", tchrom, tstart, tend, strand, score
        FROM read_parquet($url)
        WHERE chrom IN ({chroms})
            AND start <= $max_pos AND "end" > $min_pos
    )
    SELECT q.idx, b.tchrom, {target}, b.strand, b.score
    FROM _liftover_queries AS q
    ASOF JOIN b ON q.chrom = b.chrom AND q.pos >= b.start
    WHERE q.pos < b."end"
"""

#: The smallest batch that must use the ``ASOF_JOIN`` operator. It is the
#: default of the DuckDB setting ``asof_loop_join_threshold``.
_ASOF_JOIN_MIN_BATCH_SIZE = 64

_QUERY_SCHEMA = pa.schema([
    ("idx", pa.int64()),
    ("chrom", pa.string()),
    ("pos", pa.int64()),
])

#: The I/O threads of a DuckDB 2 connection. Each thread maps a stack of
#: 8 MiB, and the default of 128 threads adds about 1 GiB to ``VmData``
#: (#2724). The reader reads one Parquet file through fsspec, so it needs
#: few I/O threads.
_DUCKDB_THREAD_CONFIG: dict[str, str | bool | int | float | list[str]] = {
    "async_threads": 4,
}

_DUCKDB_CONFIG = {
    # The table is read through fsspec; DuckDB fetches no extension.
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    # A repair rewrites the table in place; a cached copy would go stale.
    "enable_external_file_cache": False,
    **_DUCKDB_THREAD_CONFIG,
}


def _known_settings() -> set[str]:
    """Return the names of the settings of the running DuckDB.

    The probe connection gets the thread limit too, so it maps no more
    memory than the real connection. A DuckDB that refuses the limit
    has no such threads, and the probe connects without it.
    """
    import duckdb  # pylint: disable=import-outside-toplevel

    try:
        probe = duckdb.connect(config=_DUCKDB_THREAD_CONFIG)
    except duckdb.InvalidInputException:
        probe = duckdb.connect()
    with probe:
        return set(probe.execute(
            "SELECT name FROM duckdb_settings()").fetchnumpy()["name"])


def _connect() -> duckdb.DuckDBPyConnection:
    import duckdb  # pylint: disable=import-outside-toplevel

    known = _known_settings()
    return duckdb.connect(config={
        name: value for name, value in _DUCKDB_CONFIG.items()
        if name in known})


#: The block size of the http files that DuckDB reads. fsspec reads one
#: block ahead of each read, and DuckDB jumps between row groups, so a
#: jump discards the rest of the block. The 5 MiB default of fsspec
#: reads several times the size of the table (#2754).
_DUCKDB_HTTP_BLOCK_SIZE = 64 * 1024

#: The DuckDB class of each GRR filesystem class. fsspec caches the
#: instances of each class, so the module makes one class for each.
_POSITIONED_CLASSES: dict[type, type[fsspec.AbstractFileSystem]] = {}


def _positioned_class(
    cls: type[fsspec.AbstractFileSystem],
) -> type[fsspec.AbstractFileSystem]:
    if issubclass(cls, HTTPFileSystem):
        return _DuckDBHTTPFileSystem
    positioned = _POSITIONED_CLASSES.get(cls)
    if positioned is None:
        positioned = _POSITIONED_CLASSES.setdefault(
            cls, type(f"_DuckDB{cls.__name__}", (_PositionedReads, cls), {}))
    return positioned


def _duckdb_filesystem(
    filesystem: fsspec.AbstractFileSystem,
) -> fsspec.AbstractFileSystem:
    """Return a filesystem for DuckDB, like ``filesystem``.

    The new filesystem has the class and the constructor arguments of
    ``filesystem``, and it opens files with a read position for each
    thread. An http filesystem reads in blocks of
    `_DUCKDB_HTTP_BLOCK_SIZE`, also when ``filesystem`` carries another
    block size. ``filesystem`` itself does not change.
    """
    cls = _positioned_class(type(filesystem))
    options = dict(filesystem.storage_options)
    if issubclass(cls, HTTPFileSystem):
        options["block_size"] = _DUCKDB_HTTP_BLOCK_SIZE
    return cls(*filesystem.storage_args, **options)


def _prepare_batch_query(
    cursor: duckdb.DuckDBPyConnection, url: str,
    coordinates: Sequence[tuple[str, int]],
) -> tuple[str, dict[str, Any]]:
    """Prepare ``cursor`` for the batch query of ``coordinates``.

    The function sets the join threshold of a large batch on the cursor,
    and registers the batch there as ``_liftover_queries``. It
    returns the rendered `_BATCH_QUERY` and its parameters.
    """
    if len(coordinates) >= _ASOF_JOIN_MIN_BATCH_SIZE:
        # DuckDB 1.5 estimates about 1 row for the registered batch, so
        # it runs the join of each batch as a slow nested loop (#2775).
        # A smaller batch keeps the default, because the ASOF join
        # operator needs much more memory over a wide range. The value
        # stays on this cursor.
        cursor.execute("SET asof_loop_join_threshold = 0")
    chroms = sorted({chrom for chrom, _ in coordinates})
    positions = [pos for _, pos in coordinates]
    params: dict[str, Any] = {
        "url": url,
        "min_pos": min(positions),
        "max_pos": max(positions),
    }
    params.update({f"chrom_{i}": chrom for i, chrom in enumerate(chroms)})
    query = _BATCH_QUERY.format(
        chroms=", ".join(f"$chrom_{i}" for i in range(len(chroms))),
        target=_TARGET_POSITION_SQL)
    cursor.register("_liftover_queries", pa.Table.from_arrays([
        pa.array(range(len(coordinates)), pa.int64()),
        pa.array([chrom for chrom, _ in coordinates], pa.string()),
        pa.array(positions, pa.int64()),
    ], schema=_QUERY_SCHEMA))
    return query, params


Hit = tuple[str, int, str, int]


class BlockTableReader:
    """Look positions up in the block table of a liftover chain.

    The reader opens one DuckDB connection, at the first lookup, and each
    lookup runs on a cursor of its own, so the lookups are safe to call
    from several threads. DuckDB reads the table through a copy of the
    fsspec filesystem of the GRR, whose files keep a read position for
    each thread. A cached GRR reads the cached local copy.

    The positions are 0-based, and so are the target positions of a hit.
    """

    def __init__(self, resource: GenomicResource):
        self.resource = resource
        self._lock = threading.Lock()
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._registered = False

    def _table_url(self) -> str:
        """Resolve the URL of the table at each lookup.

        A repair can delete the table, and a cached GRR refreshes its
        local copy in ``get_resource_file_url``, so only the filesystem
        registration is done once.
        """
        resource = self.resource
        if not resource.file_exists(BLOCK_TABLE_FILENAME):
            raise MissingBlockTableError(resource.resource_id)
        proto = resource.proto
        url = proto.get_resource_file_url(resource, BLOCK_TABLE_FILENAME)
        parsed = urlparse(url)
        if parsed.scheme in {"", "file"}:
            return parsed.path
        if isinstance(proto, CachingProtocol) or \
                not isinstance(proto, FsspecReadOnlyProtocol):
            raise TypeError(
                f"liftover chain <{resource.resource_id}>: the block table "
                f"is not readable from a {type(proto).__name__}")
        with self._lock:
            if not self._registered:
                self._connection_locked().register_filesystem(
                    _duckdb_filesystem(proto.filesystem))
                self._registered = True
        return url

    def _connection_locked(self) -> duckdb.DuckDBPyConnection:
        if self._connection is None:
            self._connection = _connect()
        return self._connection

    def _cursor(self) -> duckdb.DuckDBPyConnection:
        with self._lock:
            return self._connection_locked().cursor()

    def lookup_one(self, chrom: str, pos: int) -> Hit | None:
        """Look up one 0-based position with a point query.

        Returns
        -------
        tuple of (str, int, str, int) or None
            The target contig, the 0-based target position, the strand of
            the target and the chain score, or ``None`` for a miss.

        Raises
        ------
        MissingBlockTableError
            If the chain has no block table.
        """
        url = self._table_url()
        cursor = self._cursor()
        try:
            row = _run_redacting_url_credentials(
                lambda: cursor.execute(
                    _POINT_QUERY, {"url": url, "chrom": chrom, "pos": pos},
                ).fetchone())
        finally:
            cursor.close()
        if row is None:
            return None
        return (row[0], int(row[1]), row[2], int(row[3]))

    def lookup(
        self, coordinates: Sequence[tuple[str, int]],
    ) -> list[Hit | None]:
        """Look up a batch of 0-based positions with one ``ASOF JOIN``.

        The query reads only the contigs and the position range of the
        batch from the table.

        Returns
        -------
        list
            One result for each coordinate, in the input order: the hit
            as `lookup_one` gives it, or ``None`` for a miss.

        Raises
        ------
        MissingBlockTableError
            If the chain has no block table.
        """
        url = self._table_url()
        result: list[Hit | None] = [None] * len(coordinates)
        if not coordinates:
            return result

        cursor = self._cursor()
        try:
            query, params = _prepare_batch_query(cursor, url, coordinates)
            rows = _run_redacting_url_credentials(
                lambda: cursor.execute(query, params).fetchall())
        finally:
            cursor.close()
        for idx, tchrom, tpos, strand, score in rows:
            result[idx] = (tchrom, int(tpos), strand, int(score))
        return result
