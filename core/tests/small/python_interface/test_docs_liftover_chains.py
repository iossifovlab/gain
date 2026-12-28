"""Pin the offline claims of the "Liftover chains" page.

The tests run the code that the page describes and assert the results
that the page states. They read no ``.rst`` file. The page is
``docs/source/development/resources/liftover_chains.rst``. The examples of
the page use ``liftover/hg19_to_hg38``; mini-GRR holds no liftover chain,
so the tests build one with ``a_liftover_chain``. Its default chain takes
``chr1`` onto ``chr1`` shifted by 10, so ``chr1:5`` lifts to ``chr1:15``.
The tests pin these claims:

- Both builders give a ``LiftoverChain``, and repeated builds of a
  resource return the same object.
- A new chain is closed, ``open()`` returns the chain, and a second
  ``open()`` has no effect.
- A chain is not a context manager, and ``close()`` releases nothing.
- ``convert_coordinate`` takes a 1-based position and returns the
  chromosome, the 1-based position, the strand and the chain score.
- A position outside every aligned block gives ``None``, and a position
  that maps twice gives the first mapping.
- ``convert_coordinates`` gives one result for each pair, in the input
  order.
- A conversion on a chain that is not open raises ``ValueError``.
- The ``format`` of a chain follows the file name when the configuration
  does not set it. Both formats give the same results.
- ``open()`` refuses a file that is not gzipped in the ``chain`` format,
  for example a Parquet file, and a block table with an absent column.
- ``open()`` does not check the rows of a block table. The repair refuses
  a table with a null, an empty or inverted block, rows out of order or
  overlapping blocks.
- ``liftover_chain_to_parquet`` refuses a chain whose blocks overlap.
- ``chrom_prefix`` renames the input contig before the chain and the
  target contig after it.

The tests run on both formats, except the test of a position that maps
twice: a chain with overlapping blocks has no block table.
"""
import pathlib

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from gain import grr
from gain.genomic_resources import liftover_chain_to_parquet
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.liftover_block_table import BLOCK_TABLE_SCHEMA
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import build_filesystem_test_repository
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.liftover_chain_builder import (
    LiftoverChainBuilder,
    a_liftover_chain,
)

from tests.small.liftover_formats import CHAIN_FORMATS

_SHIFT_BY_10 = "chain 1000 chr1 100 + 0 100 chr1 110 + 10 110 1\n100\n"
_ONTO_CHR2 = "chain 500 chr1 100 + 0 100 chr2 200 + 50 150 2\n100\n"


def _a_chain(chain_format: str) -> LiftoverChainBuilder:
    builder = a_liftover_chain()
    return builder.as_parquet() if chain_format == "parquet" else builder


@pytest.fixture(name="chain_format", params=CHAIN_FORMATS)
def fixture_chain_format(request: pytest.FixtureRequest) -> str:
    """The format of the chains of ``chain_repo``."""
    chain_format: str = request.param
    return chain_format


@pytest.fixture(name="chain_repo")
def fixture_chain_repo(
    tmp_path: pathlib.Path, chain_format: str,
) -> GenomicResourceRepo:
    """A repository with two liftover chain resources in one format."""
    return a_grr() \
        .with_resource("liftover", _a_chain(chain_format)) \
        .with_resource(
            "renamed",
            _a_chain(chain_format).with_chrom_prefix(
                variant_coordinates={"add_prefix": "chr"},
                target_coordinates={"del_prefix": "chr"})) \
        .build_repo(tmp_path)


def test_repeated_builds_return_the_same_object(
    chain_repo: GenomicResourceRepo,
) -> None:
    """Both builders return the one ``LiftoverChain`` of the resource."""
    from_id = grr.build_liftover_chain_from_resource_id(
        "liftover", chain_repo)
    from_resource = grr.build_liftover_chain_from_resource(
        chain_repo.get_resource("liftover"))

    assert isinstance(from_id, LiftoverChain)
    assert from_resource is from_id


def test_open_returns_the_chain_and_a_second_open_does_nothing(
    chain_repo: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    """``open()`` chains to the builder, and reads the data file one time."""
    chain = grr.build_liftover_chain_from_resource_id("liftover", chain_repo)
    assert not chain.is_open()

    assert chain.open() is chain
    assert chain.is_open()
    (tmp_path / "liftover" / chain.config["filename"]).unlink()
    assert chain.open() is chain
    assert chain.is_open()


def test_chain_is_not_a_context_manager(
    chain_repo: GenomicResourceRepo,
) -> None:
    """A liftover chain cannot be used in a ``with`` block."""
    chain = grr.build_liftover_chain_from_resource_id("liftover", chain_repo)

    assert not hasattr(chain, "__enter__")
    assert not hasattr(chain, "__exit__")


def test_close_releases_nothing(chain_repo: GenomicResourceRepo) -> None:
    """After ``close()``, the chain still converts coordinates."""
    chain = grr.build_liftover_chain_from_resource_id(
        "liftover", chain_repo).open()

    chain.close()

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)


def test_convert_coordinate_returns_the_target_tuple(
    chain_repo: GenomicResourceRepo,
) -> None:
    """The result is the chromosome, the position, the strand and score."""
    chain = grr.build_liftover_chain_from_resource_id(
        "liftover", chain_repo).open()

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)
    assert chain.convert_coordinate("chr1", 1) == ("chr1", 11, "+", 1000)


def test_unaligned_position_gives_none(
    chain_repo: GenomicResourceRepo,
) -> None:
    """A position outside every block, or an unknown contig, gives None."""
    chain = grr.build_liftover_chain_from_resource_id(
        "liftover", chain_repo).open()

    assert chain.convert_coordinate("chr1", 1000) is None
    assert chain.convert_coordinate("chr7", 5) is None


def test_position_that_maps_twice_gives_the_first_mapping(
    tmp_path: pathlib.Path,
) -> None:
    """Two chains cover ``chr1:5``, and the first one answers."""
    repo = a_grr().with_resource(
        "two_mappings",
        a_liftover_chain().with_chain(_SHIFT_BY_10).with_chain(_ONTO_CHR2),
    ).build_repo(tmp_path)
    chain = grr.build_liftover_chain_from_resource_id(
        "two_mappings", repo).open()

    assert chain.convert_coordinate("chr1", 5) == ("chr1", 15, "+", 1000)


def test_convert_coordinates_gives_one_result_for_each_pair(
    chain_repo: GenomicResourceRepo,
) -> None:
    """The results are in the input order, with None for an unaligned pair."""
    chain = grr.build_liftover_chain_from_resource_id(
        "liftover", chain_repo).open()

    result = chain.convert_coordinates(
        [("chr1", 5), ("chr1", 1000), ("chr1", 1), ("chr1", 5)])

    assert result == [
        ("chr1", 15, "+", 1000), None,
        ("chr1", 11, "+", 1000), ("chr1", 15, "+", 1000)]


def test_a_conversion_before_open_raises(
    chain_repo: GenomicResourceRepo,
) -> None:
    """Both conversion methods need an open chain."""
    chain = grr.build_liftover_chain_from_resource_id("liftover", chain_repo)

    with pytest.raises(ValueError, match="is not open"):
        chain.convert_coordinate("chr1", 5)
    with pytest.raises(ValueError, match="is not open"):
        chain.convert_coordinates([("chr1", 5)])


def test_the_format_follows_the_file_name(
    chain_repo: GenomicResourceRepo, chain_format: str,
) -> None:
    """The configuration sets no ``format``."""
    chain = grr.build_liftover_chain_from_resource_id("liftover", chain_repo)

    assert "format" not in chain.config
    assert chain.format == chain_format


def test_open_refuses_the_wrong_kind_of_file(tmp_path: pathlib.Path) -> None:
    """A ``chain`` resource cannot name a Parquet file."""
    resource_dir = tmp_path / "liftover"
    a_liftover_chain().as_parquet().realize_into(resource_dir)
    config_file = resource_dir / "genomic_resource.yaml"
    config_file.write_text(config_file.read_text() + "\nformat: chain\n")
    repo = build_filesystem_test_repository(tmp_path)
    chain = grr.build_liftover_chain_from_resource_id("liftover", repo)
    assert chain.format == "chain"

    with pytest.raises(MalformedResourceError):
        chain.open()


def test_open_refuses_a_block_table_with_an_absent_column(
    tmp_path: pathlib.Path,
) -> None:
    """``open()`` checks the columns of the block table."""
    repo = a_grr().with_resource(
        "liftover", a_liftover_chain().as_parquet()).build_repo(tmp_path)
    block_table = tmp_path / "liftover" / "liftover.parquet"
    table = pq.read_table(block_table)
    pq.write_table(table.drop_columns([table.column_names[0]]), block_table)
    chain = grr.build_liftover_chain_from_resource_id("liftover", repo)

    with pytest.raises(MalformedResourceError):
        chain.open()


@pytest.mark.parametrize("blocks", [
    [("chr1", 0, 10), ("chr1", 20, None)],
    [("chr1", 0, 10), ("chr1", 20, 20)],
    [("chr1", 0, 10), ("chr1", 20, 15)],
    [("chr1", 20, 30), ("chr1", 0, 10)],
    [("chr1", 0, 10), ("chr1", 5, 20)],
], ids=["null", "empty", "inverted", "out-of-order", "overlap"])
def test_the_repair_refuses_a_bad_block_table_that_open_accepts(
    tmp_path: pathlib.Path, blocks: list[tuple[str, int, int | None]],
) -> None:
    """The repair checks the rows, and ``open()`` does not."""
    repo = a_grr().with_resource(
        "liftover", a_liftover_chain().as_parquet()).build_repo(tmp_path)
    pq.write_table(pa.Table.from_pylist([
        {
            "chrom": chrom, "start": start, "end": end,
            "tchrom": "chr1", "tstart": 0, "tend": 10,
            "strand": "+", "score": 1000, "chain_id": "1",
        }
        for chrom, start, end in blocks
    ], schema=BLOCK_TABLE_SCHEMA), tmp_path / "liftover" / "liftover.parquet")
    chain = grr.build_liftover_chain_from_resource_id("liftover", repo)

    assert chain.open().is_open()
    with pytest.raises(SystemExit) as caught:
        cli_manage(["repo-repair", "-R", str(tmp_path), "-j", "1"])

    assert caught.value.code not in {None, 0}


def test_the_convert_command_refuses_overlapping_blocks(
    tmp_path: pathlib.Path,
) -> None:
    """A chain with overlapping blocks stays a chain file."""
    chain_file = tmp_path / "overlap.chain"
    chain_file.write_text(f"{_SHIFT_BY_10}\n{_ONTO_CHR2}")
    output = tmp_path / "overlap.parquet"

    status = liftover_chain_to_parquet.main([str(chain_file), str(output)])

    assert status != 0
    assert not output.exists()


def test_chrom_prefix_renames_input_and_target(
    chain_repo: GenomicResourceRepo,
) -> None:
    """``1`` becomes ``chr1`` for the chain, and ``chr1`` comes back ``1``."""
    chain = grr.build_liftover_chain_from_resource_id(
        "renamed", chain_repo).open()

    assert chain.convert_coordinate("1", 5) == ("1", 15, "+", 1000)
