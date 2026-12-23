"""``liftover_chain_to_parquet``: convert a chain file to a block table.

The input is a UCSC chain file, plain or gzipped. The output is the
Parquet block table of the module ``liftover_block_table``.
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import zlib
from typing import IO

import pyarrow as pa

from gain.genomic_resources.liftover_block_table import (
    ChainFormatError,
    count_overlapping_blocks,
    read_chain_blocks,
    sort_blocks,
    write_block_table,
)


def _build_argument_parser() -> argparse.ArgumentParser:
    """Create the command line parser of the tool."""
    parser = argparse.ArgumentParser(
        prog="liftover_chain_to_parquet",
        description="Convert a UCSC chain file to a Parquet block table")
    parser.add_argument(
        "input_chain",
        help="input UCSC chain file; a name that ends in .gz is read as "
        "gzip, and any other name as plain text",
    )
    parser.add_argument(
        "output_parquet",
        help="output Parquet file; an existing file is overwritten",
    )
    return parser


def _open_chain_file(filename: str) -> IO[str]:
    if filename.endswith(".gz"):
        return gzip.open(filename, "rt", encoding="utf-8")
    return pathlib.Path(filename).open("rt", encoding="utf-8")


#: The errors of a bad input and of an output that cannot be written.
#: Corrupt gzip data raises ``zlib.error``, which is not an ``OSError``.
_CONVERSION_ERRORS = (
    ChainFormatError, UnicodeDecodeError, EOFError, OSError, zlib.error)


def _read_block_table(filename: str) -> pa.Table:
    """Read a chain file into a sorted block table with no overlaps.

    Raises
    ------
    ChainFormatError
        If the file is malformed, has no blocks, or has source blocks
        that overlap.
    """
    with _open_chain_file(filename) as chain_file:
        table = sort_blocks(read_chain_blocks(chain_file))
    if table.num_rows == 0:
        raise ChainFormatError("the chain file has no blocks")
    overlaps = count_overlapping_blocks(table)
    if overlaps:
        raise ChainFormatError(f"overlapping source blocks: {overlaps}")
    return table


def _check_output_is_not_input(input_name: str, output_name: str) -> None:
    """Refuse an output that is the input file, also through a link."""
    output = pathlib.Path(output_name)
    if output.exists() and output.samefile(input_name):
        raise shutil.SameFileError("the output is the input file")


def _check_file_is_writable(output: pathlib.Path) -> None:
    """Raise ``OSError`` if the file exists and cannot be written.

    A rename needs no write permission on the file that it replaces, so
    without this check it replaces a write-protected file.
    """
    # A missing file is a new file. The staging directory shows if it can
    # be created.
    with contextlib.suppress(FileNotFoundError):
        # Write-only: the file does not have to be readable.
        os.close(os.open(str(output), os.O_WRONLY))


def _make_staging_directory(
    output: pathlib.Path, filename: str,
) -> tempfile.TemporaryDirectory[str]:
    """Create a temporary directory next to the output file.

    The error names ``filename``, which the user gave, and not the
    random name of the temporary directory.
    """
    try:
        return tempfile.TemporaryDirectory(
            prefix=".liftover_chain_to_parquet_", dir=output.parent)
    except OSError as error:
        raise OSError(
            error.errno,
            f"cannot create a file in the directory of the output: "
            f"{error.strerror}", filename) from error


def _copy_ownership(staged: pathlib.Path, existing: os.stat_result) -> bool:
    """Give a file the owner, the group and the mode of an existing file.

    Return False when the caller may not set the owner and the group.
    """
    status = staged.stat()
    if (status.st_uid, status.st_gid) != (existing.st_uid, existing.st_gid):
        try:
            os.chown(staged, existing.st_uid, existing.st_gid)
        except OSError:
            return False
    # After the change of the owner, which can clear bits of the mode.
    staged.chmod(stat.S_IMODE(existing.st_mode))
    return True


def _find_descriptor(output: pathlib.Path) -> int | None:
    """Return the open descriptor that a path names, or None.

    The path of a descriptor is for example ``/dev/stdout`` or
    ``/dev/fd/3``. The function follows the links one at a time, because
    ``resolve()`` gives the file behind the descriptor.
    """
    descriptors = pathlib.Path("/dev/fd").resolve()
    # ``exists()`` is false for a loop of links, so the walk ends.
    while output.exists():
        if output.parent.resolve() == descriptors and output.name.isdecimal():
            return int(output.name)
        if not output.is_symlink():
            return None
        output = output.parent / output.readlink()
    return None


def _write_output(table: pa.Table, filename: str) -> None:
    """Write the block table to a file, and replace the file on success.

    The function writes to a temporary directory next to the file, so a
    failed write leaves an existing file as it is. The new file keeps
    the owner, the group and the mode of the file that it replaces. When
    the caller may not set the owner or the group, the function copies
    the finished table into the existing file instead. A symbolic link
    stays a link, and the function replaces its target. A
    write-protected file is refused.
    """
    output = pathlib.Path(filename)
    descriptor = _find_descriptor(output)
    if descriptor is not None:
        # The descriptor can be a redirected file that another process
        # also writes to. The copy shares the position in that file, so
        # the table and the other output do not overwrite each other.
        with os.fdopen(os.dup(descriptor), "wb") as outfile:
            write_block_table(table, outfile)
        return
    if output.exists() and not output.is_file():
        # A device or a named pipe holds no earlier table, and a rename
        # must not replace it.
        with output.open("wb") as outfile:
            write_block_table(table, outfile)
        return
    _check_file_is_writable(output)
    output = output.resolve()
    with _make_staging_directory(output, filename) as staging:
        staged = pathlib.Path(staging) / output.name
        with staged.open("wb") as outfile:
            write_block_table(table, outfile)
        if output.exists() and not _copy_ownership(staged, output.stat()):
            shutil.copyfile(staged, output)
            return
        staged.replace(output)


def main(argv: list[str] | None = None) -> int:
    """Convert a UCSC chain file to a block table; return the exit code."""
    args = _build_argument_parser().parse_args(argv)
    try:
        _check_output_is_not_input(args.input_chain, args.output_parquet)
        # The output is written only after the whole input is accepted,
        # so a refused input leaves an existing output as it is.
        table = _read_block_table(args.input_chain)
        _write_output(table, args.output_parquet)
    except _CONVERSION_ERRORS as error:
        sys.stderr.write(
            f"liftover_chain_to_parquet: error: cannot convert "
            f"{args.input_chain!r}: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
