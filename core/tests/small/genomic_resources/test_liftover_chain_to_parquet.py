"""Tests of the command ``liftover_chain_to_parquet``."""
import errno
import gzip
import importlib.metadata
import locale
import os
import pathlib
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from typing import IO

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from gain.genomic_resources import liftover_chain_to_parquet
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.liftover_block_table import BLOCK_TABLE_SCHEMA
from gain.genomic_resources.liftover_chain_to_parquet import main
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)

#: Two chains, out of order on purpose. The blocks of the chain of
#: ``chr1`` have gaps, and the chain of ``chr2`` is on the ``-`` strand.
CHAIN_TEXT = """\
chain 4000 chr2 100 + 0 60 chr2 100 - 10 75 3
20 10 15
30

chain 5000 chr1 200 + 10 150 chr1 300 + 20 135 1
30 10 5
40 20 0
40
"""

#: The rows of the block table of ``CHAIN_TEXT``, worked out by hand.
CHAIN_ROWS = [
    ("chr1", 10, 40, "chr1", 20, 50, "+", 5000, "1"),
    ("chr1", 50, 90, "chr1", 55, 95, "+", 5000, "1"),
    ("chr1", 110, 150, "chr1", 95, 135, "+", 5000, "1"),
    ("chr2", 0, 20, "chr2", 70, 90, "-", 4000, "3"),
    ("chr2", 30, 60, "chr2", 25, 55, "-", 4000, "3"),
]

#: Three blocks of ``chr1`` that start inside an earlier block.
OVERLAPPING_CHAIN_TEXT = """\
chain 5000 chr1 200 + 0 100 chr1 200 + 0 100 1
100

chain 4000 chr1 200 + 10 60 chr2 200 + 10 60 2
10 10 10
10 10 10
10
"""


def write_gzip(path: pathlib.Path, text: str) -> None:
    path.write_bytes(gzip.compress(text.encode()))


def write_plain(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def rows_of(table: pa.Table) -> list[tuple]:
    return [tuple(row.values()) for row in table.to_pylist()]


@pytest.mark.parametrize(("filename", "write"), [
    ("mm39ToHg38.over.chain.gz", write_gzip),
    ("mm39ToHg38.over.chain", write_plain),
], ids=["gzip", "plain"])
def test_the_command_writes_the_block_table_of_a_chain_file(
    tmp_path: pathlib.Path, filename: str,
    write: Callable[[pathlib.Path, str], None],
) -> None:
    chain = tmp_path / filename
    write(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"

    status = main([str(chain), str(output)])

    assert status == 0
    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow.equals(BLOCK_TABLE_SCHEMA)
    assert rows_of(parquet.read()) == CHAIN_ROWS
    group = parquet.metadata.row_group(0)
    assert {
        group.column(i).compression for i in range(group.num_columns)
    } == {"ZSTD"}


def test_the_project_declares_the_command() -> None:
    pyproject = tomllib.loads(
        (pathlib.Path(__file__).parents[3] / "pyproject.toml").read_text())

    target = pyproject["project"]["scripts"]["liftover_chain_to_parquet"]

    entry_point = importlib.metadata.EntryPoint(
        "liftover_chain_to_parquet", target, "console_scripts")
    assert entry_point.load() is main


def test_the_command_writes_the_rows_that_the_repair_writes(
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource(
        "chain", a_liftover_chain().with_chain(CHAIN_TEXT),
    ).build_repo(tmp_path)
    cli_manage(["repo-repair", "-R", str(tmp_path), "-j", "1"])
    output = tmp_path / "blocks.parquet"

    status = main([
        str(tmp_path / "chain" / "liftover.chain.gz"), str(output)])

    assert status == 0
    repaired = pq.read_table(
        tmp_path / "chain" / "statistics" / "blocks.parquet")
    assert repaired.num_rows == len(CHAIN_ROWS)
    assert rows_of(pq.read_table(output)) == rows_of(repaired)


def test_the_command_refuses_a_chain_with_overlapping_source_blocks(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
) -> None:
    chain = tmp_path / "overlaps.chain"
    write_plain(chain, OVERLAPPING_CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"

    status = main([str(chain), str(output)])

    assert status != 0
    assert "overlapping source blocks: 3" in capsys.readouterr().err
    assert not output.exists()


def a_chain(
    *, header: str = "chain 10 chr1 20 + 0 10 chr1 20 + 0 10 1",
    blocks: str = "4 1 1\n5",
) -> bytes:
    """Return the bytes of a chain file with one chain, valid by default."""
    return f"{header}\n{blocks}\n".encode()


#: The fixed 10 bytes of a gzip header.
GZIP_HEADER = gzip.compress(b"")[:10]

#: The name and the bytes of each malformed input, and a text that the
#: error holds. For a bad number the text is the bad line.
MALFORMED_INPUTS = {
    "short-header": (
        "in.chain", a_chain(header="chain 10 chr1 20 + 0 10"),
        "invalid chain header"),
    "header-field-not-a-number": (
        "in.chain",
        a_chain(header="chain 10 chr1 20 + abc 10 chr1 20 + 0 10 1"),
        "'chain 10 chr1 20 + abc 10 chr1 20 + 0 10 1'"),
    "block-field-not-a-number": (
        "in.chain", a_chain(blocks="4 abc 1\n5"), "'4 abc 1'"),
    "block-size-over-64-bits": (
        "in.chain", a_chain(blocks=f"{2 ** 63}"), f"'{2 ** 63}'"),
    "no-last-block-line": (
        "in.chain", a_chain(blocks="4 1 1"), "has no last block line"),
    "truncated-gzip": (
        "in.chain.gz", gzip.compress(a_chain())[:-10], "ended before"),
    "no-gzip-content": (
        "in.chain.gz", a_chain(), "Not a gzipped file"),
    "corrupt-gzip-data": (
        "in.chain.gz", GZIP_HEADER + b"\xff" * 32, "decompressing data"),
    "not-utf-8": (
        "in.chain", b"#\xff\n" + a_chain(), "utf-8"),
    "no-chains": ("in.chain", b"#comment\n", "no blocks"),
    "only-zero-size-blocks": (
        "in.chain", a_chain(blocks="0 10 10\n0"), "no blocks"),
    "missing-file": ("in.chain", None, "No such file"),
}


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    MALFORMED_INPUTS.values(), ids=MALFORMED_INPUTS.keys())
def test_the_command_refuses_a_malformed_input_with_a_one_line_error(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
    filename: str, content: bytes | None, message: str,
) -> None:
    chain = tmp_path / filename
    if content is not None:
        chain.write_bytes(content)
    output = tmp_path / "blocks.parquet"

    status = main([str(chain), str(output)])

    error = capsys.readouterr().err
    assert status != 0
    assert error.startswith("liftover_chain_to_parquet: error: ")
    assert error.count("\n") == 1
    assert message in error
    assert not output.exists()


@pytest.fixture
def _c_locale() -> Iterator[None]:
    """Set the C locale, whose encoding is ASCII."""
    earlier = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    yield
    locale.setlocale(locale.LC_CTYPE, earlier)


@pytest.mark.usefixtures("_c_locale")
@pytest.mark.parametrize(("filename", "write"), [
    ("in.chain.gz", write_gzip), ("in.chain", write_plain),
], ids=["gzip", "plain"])
def test_the_command_reads_utf_8_in_each_locale(
    tmp_path: pathlib.Path, filename: str,
    write: Callable[[pathlib.Path, str], None],
) -> None:
    chain = tmp_path / filename
    write(chain, CHAIN_TEXT.replace("chr2", "chr\u00e9"))
    output = tmp_path / "blocks.parquet"

    status = main([str(chain), str(output)])

    assert status == 0
    assert set(pq.read_table(output)["chrom"].to_pylist()) == {
        "chr1", "chr\u00e9"}


def test_a_refused_conversion_keeps_an_existing_output_file(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "overlaps.chain"
    write_plain(chain, OVERLAPPING_CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"the table of an earlier run")

    status = main([str(chain), str(output)])

    assert status != 0
    assert output.read_bytes() == b"the table of an earlier run"


def test_a_conversion_overwrites_an_existing_output_file(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"x" * 100_000)

    status = main([str(chain), str(output)])

    assert status == 0
    assert rows_of(pq.read_table(output)) == CHAIN_ROWS


def test_a_failed_write_keeps_an_existing_output_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def write_a_part_then_fail(_table: pa.Table, outfile: IO[bytes]) -> None:
        outfile.write(b"PAR1 and a part of the table")
        outfile.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"the table of an earlier run")
    monkeypatch.setattr(
        liftover_chain_to_parquet, "write_block_table",
        write_a_part_then_fail)

    status = main([str(chain), str(output)])

    assert status != 0
    assert output.read_bytes() == b"the table of an earlier run"
    assert sorted(tmp_path.iterdir()) == [output, chain]


def test_the_command_refuses_an_output_that_is_the_input(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.symlink_to(chain)

    status = main([str(chain), str(output)])

    error = capsys.readouterr().err
    assert status != 0
    assert "the output is the input file" in error
    assert error.count("\n") == 1
    assert chain.read_text() == CHAIN_TEXT


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root writes to a file with mode 0444")
@pytest.mark.parametrize("output_name", ["table.parquet", "link.parquet"])
def test_the_command_refuses_a_write_protected_output_file(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
    output_name: str,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    table = tmp_path / "table.parquet"
    table.write_bytes(b"the table of an earlier run")
    table.chmod(0o444)
    (tmp_path / "link.parquet").symlink_to(table)
    output = tmp_path / output_name

    status = main([str(chain), str(output)])

    error = capsys.readouterr().err
    assert status != 0
    assert f"Permission denied: {str(output)!r}" in error
    assert error.count("\n") == 1
    assert table.read_bytes() == b"the table of an earlier run"


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads a file with mode 0200")
def test_a_conversion_overwrites_a_write_only_output_file(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"the table of an earlier run")
    output.chmod(0o200)

    status = main([str(chain), str(output)])

    assert status == 0
    assert stat.S_IMODE(output.stat().st_mode) == 0o200
    output.chmod(0o600)
    assert rows_of(pq.read_table(output)) == CHAIN_ROWS


def test_an_output_that_cannot_be_written_gives_a_one_line_error(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)

    output = tmp_path / "missing" / "blocks.parquet"

    status = main([str(chain), str(output)])

    error = capsys.readouterr().err
    assert status != 0
    assert f"No such file or directory: {str(output)!r}" in error
    assert error.count("\n") == 1


def test_an_output_that_is_a_symlink_loop_gives_a_one_line_error(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "loop.parquet"
    output.symlink_to(output)

    status = main([str(chain), str(output)])

    error = capsys.readouterr().err
    assert status != 0
    assert "symbolic links" in error
    assert error.count("\n") == 1


def test_a_conversion_onto_a_symlink_replaces_the_target_and_keeps_its_mode(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    target = tmp_path / "table.parquet"
    target.write_bytes(b"the table of an earlier run")
    target.chmod(0o640)
    output = tmp_path / "link.parquet"
    output.symlink_to(target)

    status = main([str(chain), str(output)])

    assert status == 0
    assert output.is_symlink()
    assert rows_of(pq.read_table(target)) == CHAIN_ROWS
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def give_to_another_owner(path: pathlib.Path) -> tuple[int, int]:
    """Change the owner of a file; return its new user and group.

    Only root can change the user. Another user can change the group to
    one of its supplementary groups.
    """
    if os.geteuid() == 0:
        os.chown(path, 1, 1)
    else:
        groups = [gid for gid in os.getgroups() if gid != os.getegid()]
        if not groups:
            pytest.skip("the user has no supplementary group")
        os.chown(path, -1, groups[0])
    status = path.stat()
    return status.st_uid, status.st_gid


def test_a_conversion_keeps_the_owner_and_the_mode_of_an_existing_output(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"the table of an earlier run")
    owner = give_to_another_owner(output)
    output.chmod(0o640)

    status = main([str(chain), str(output)])

    assert status == 0
    assert rows_of(pq.read_table(output)) == CHAIN_ROWS
    written = output.stat()
    assert (written.st_uid, written.st_gid) == owner
    assert stat.S_IMODE(written.st_mode) == 0o640


def test_a_conversion_that_cannot_change_the_owner_keeps_the_owner(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "blocks.parquet"
    output.write_bytes(b"x" * 100_000)
    owner = give_to_another_owner(output)
    output.chmod(0o640)
    monkeypatch.setattr(os, "chown", refuse)

    status = main([str(chain), str(output)])

    assert status == 0
    assert rows_of(pq.read_table(output)) == CHAIN_ROWS
    written = output.stat()
    assert (written.st_uid, written.st_gid) == owner
    assert stat.S_IMODE(written.st_mode) == 0o640
    assert sorted(tmp_path.iterdir()) == [output, chain]


def test_a_conversion_onto_a_pipe_writes_the_table_to_the_pipe(
    tmp_path: pathlib.Path,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    output = tmp_path / "pipe"
    os.mkfifo(output)
    # The open read end lets the command open the pipe without a wait.
    # The table is smaller than the buffer of a pipe.
    reader = os.open(output, os.O_RDONLY | os.O_NONBLOCK)
    try:
        status = main([str(chain), str(output)])
        content = os.read(reader, 65536)
    finally:
        os.close(reader)

    assert status == 0
    assert output.is_fifo()
    assert rows_of(pq.read_table(pa.BufferReader(content))) == CHAIN_ROWS


@pytest.mark.parametrize("output", ["/dev/stdout", "/dev/fd/1"])
def test_a_conversion_onto_a_redirected_stdout_keeps_the_later_output(
    tmp_path: pathlib.Path, output: str,
) -> None:
    chain = tmp_path / "in.chain"
    write_plain(chain, CHAIN_TEXT)
    redirected = tmp_path / "out"

    with redirected.open("w+b") as stdout:
        subprocess.run(
            [sys.executable, "-m", liftover_chain_to_parquet.__name__,
             str(chain), output],
            stdout=stdout, check=True)
        # A shell writes the output of its next command in this way.
        os.write(stdout.fileno(), b"tail")

    content = redirected.read_bytes()
    assert content.endswith(b"PAR1tail")
    table = pq.read_table(pa.BufferReader(content.removesuffix(b"tail")))
    assert rows_of(table) == CHAIN_ROWS


#: A copy of the arguments of the example of the docs page
#: ``docs/source/cli/liftover_chain_to_parquet.rst``.
DOCS_EXAMPLE = ["mm39ToHg38.over.chain.gz", "mm39ToHg38.parquet"]


def test_the_example_of_the_docs_page_runs(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    write_gzip(tmp_path / "mm39ToHg38.over.chain.gz", CHAIN_TEXT)

    status = main(DOCS_EXAMPLE)

    assert status == 0
    assert rows_of(pq.read_table("mm39ToHg38.parquet")) == CHAIN_ROWS
