"""``liftover_chain_to_parquet``: convert a chain file to a block table.

The input is a UCSC chain file, plain or gzipped. The output is the
Parquet block table of the module ``liftover_block_table``.
"""
from __future__ import annotations

import argparse
import gzip
import pathlib
import sys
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


def main(argv: list[str] | None = None) -> int:
    """Convert a UCSC chain file to a block table; return the exit code."""
    args = _build_argument_parser().parse_args(argv)
    try:
        # The output file is opened only after the whole input is
        # accepted, so a refused input leaves an existing output as it is.
        table = _read_block_table(args.input_chain)
        with pathlib.Path(args.output_parquet).open("wb") as outfile:
            write_block_table(table, outfile)
    except _CONVERSION_ERRORS as error:
        sys.stderr.write(
            f"liftover_chain_to_parquet: error: cannot convert "
            f"{args.input_chain!r}: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
