# W0621: a test takes the pytest fixture `table_path` of this module as an
# argument, and pylint reads that as a redefined name.
# C0116: the name of each test states the behavior, so a docstring repeats it.
# pylint: disable=W0621,C0116
import hashlib
import json
import logging
import pathlib
import re
from collections.abc import Callable
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from gain.genomic_resources.liftover_block_table import (
    BLOCK_TABLE_SCHEMA,
    BlockTableReader,
)
from gain.genomic_resources.repository_factory import (
    build_resource_implementation,
)
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)

from .test_liftover_block_table import BAD_TABLES, TABLE_FILE, repair

#: The source interval of a block: ``chrom, start, end``.
Block = tuple[str | None, int | None, int | None]

STATS_HASH = "statistics/stats_hash"


def write_blocks(path: pathlib.Path, blocks: list[Block]) -> None:
    """Write a block table with these source intervals, in this order."""
    pq.write_table(pa.Table.from_pylist([
        {
            "chrom": chrom, "start": start, "end": end,
            "tchrom": "chr1", "tstart": 0, "tend": 10,
            "strand": "+", "score": 1000, "chain_id": "1",
        }
        for chrom, start, end in blocks
    ], schema=BLOCK_TABLE_SCHEMA), path)


@pytest.fixture
def table_path(tmp_path: pathlib.Path) -> pathlib.Path:
    """Build a GRR with a valid block table; return the path of the table."""
    a_grr().with_resource("chain", a_liftover_chain().as_parquet()) \
        .build_repo(tmp_path)
    return tmp_path / "chain" / TABLE_FILE


def refusal_of_the_repair(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> str:
    """Repair the GRR, which must fail; return the log line of the check."""
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="grr_manage"), \
            pytest.raises(SystemExit) as caught:
        repair(table_path.parent.parent)

    assert caught.value.code not in {None, 0}
    assert not (table_path.parent / STATS_HASH).exists()
    refusals = [
        record.getMessage() for record in caplog.records
        if record.name == "grr_manage"
        and table_path.name in record.getMessage()]
    assert len(refusals) == 1
    assert "<chain>" in refusals[0]
    return refusals[0]


@pytest.mark.parametrize(("blocks", "overlaps"), [
    ([("chr1", 0, 50), ("chr1", 10, 20), ("chr1", 30, 40), ("chr2", 0, 10)],
     2),
    ([("chr1", 0, 10), ("chr1", 0, 20)], 1),
], ids=["nested", "equal-start"])
def test_a_repair_refuses_overlapping_source_blocks(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    blocks: list[Block], overlaps: int,
) -> None:
    write_blocks(table_path, blocks)

    refusal = refusal_of_the_repair(table_path, caplog)

    assert f"overlapping source blocks: {overlaps}" in refusal


def test_a_repair_checks_a_table_that_only_its_format_field_names(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    renamed = table_path.rename(table_path.with_name("blocks.pq"))
    (renamed.parent / "genomic_resource.yaml").write_text(
        "type: liftover_chain\nfilename: blocks.pq\nformat: parquet\n")
    write_blocks(renamed, [("chr1", 0, 50), ("chr1", 10, 20)])

    refusal = refusal_of_the_repair(renamed, caplog)

    assert "overlapping source blocks: 1" in refusal


@pytest.mark.parametrize(("blocks", "row"), [
    ([("chr1", 0, 5), ("chr1", 20, 30), ("chr1", 10, 15), ("chr1", 5, 6)],
     "row 2 (chrom chr1, start 10)"),
    ([("chr10", 0, 5), ("chr2", 0, 5), ("chr10", 10, 15)],
     "row 2 (chrom chr10, start 10)"),
    ([("chr1", 0, 50), ("chr1", 20, 60), ("chr1", 10, 15)],
     "row 2 (chrom chr1, start 10)"),
], ids=["start", "chrom", "also-overlapping"])
def test_a_repair_refuses_rows_out_of_order(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    blocks: list[Block], row: str,
) -> None:
    write_blocks(table_path, blocks)

    refusal = refusal_of_the_repair(table_path, caplog)

    assert f"is not sorted by chrom, start: {row}" in refusal
    assert "overlapping" not in refusal


@pytest.mark.parametrize(("column", "bad_block"), [
    ("chrom", (None, 20, 30)),
    ("start", ("chr1", None, 30)),
    ("end", ("chr1", 20, None)),
])
def test_a_repair_refuses_a_null_in_a_source_column(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    column: str, bad_block: Block,
) -> None:
    write_blocks(table_path, [
        ("chr1", 0, 10), bad_block, ("chr1", 25, 40)])

    refusal = refusal_of_the_repair(table_path, caplog)

    assert f"has a null in the column '{column}'" in refusal


@pytest.mark.parametrize(
    "bad_block", [("chr1", 20, 20), ("chr1", 20, 15)],
    ids=["empty", "inverted"])
def test_a_repair_refuses_a_block_that_does_not_end_after_its_start(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    bad_block: tuple[str, int, int],
) -> None:
    write_blocks(table_path, [
        ("chr1", 0, 10), bad_block, ("chr1", 20, 30), ("chr1", 40, 40)])

    refusal = refusal_of_the_repair(table_path, caplog)

    _, start, end = bad_block
    assert (
        f"an empty or inverted block: row 1 "
        f"(chrom chr1, start {start}, end {end})") in refusal


def test_a_repair_reports_an_inverted_block_before_rows_out_of_order(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    write_blocks(table_path, [("chr1", 20, 15), ("chr1", 10, 12)])

    refusal = refusal_of_the_repair(table_path, caplog)

    assert (
        "an empty or inverted block: row 0 "
        "(chrom chr1, start 20, end 15)") in refusal


@pytest.mark.parametrize(
    ("spoil", "message"), BAD_TABLES.values(), ids=BAD_TABLES.keys())
def test_a_repair_refuses_a_file_that_is_no_block_table(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    spoil: Callable[[pathlib.Path], None], message: str,
) -> None:
    spoil(table_path)

    refusal = refusal_of_the_repair(table_path, caplog)

    assert re.search(message, refusal)


def test_a_repair_names_a_table_with_damaged_column_data(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    data = table_path.read_bytes()
    footer_start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    table_path.write_bytes(
        data[:4] + b"\xff" * (footer_start - 4) + data[footer_start:])
    assert pq.read_schema(table_path).equals(BLOCK_TABLE_SCHEMA)

    refusal = refusal_of_the_repair(table_path, caplog)

    assert refusal.startswith(
        f"could not check the block table {TABLE_FILE} of <chain>: ")
    assert "is malformed" not in refusal


@pytest.mark.parametrize("blocks", [
    [("chr10", 0, 10), ("chr10", 20, 30), ("chr2", 0, 10)],
    [],
    [("chr1", 0, 10), ("chr1", 10, 20), ("chr1", 20, 30)],
], ids=["valid", "no-rows", "touching"])
def test_a_repair_accepts_a_good_table_and_stores_its_hash(
    table_path: pathlib.Path, blocks: list[Block],
) -> None:
    write_blocks(table_path, blocks)

    repair(table_path.parent.parent)

    md5 = hashlib.md5(table_path.read_bytes(), usedforsecurity=False)
    stored = json.loads((table_path.parent / STATS_HASH).read_bytes())
    assert stored == {
        "config": {"format": "parquet"},
        "files_md5": {TABLE_FILE: md5.hexdigest()},
    }


def test_a_repair_checks_a_good_table_again_only_after_a_change(
    table_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = table_path.parent.parent
    check = mock.Mock(wraps=BlockTableReader.check_rows)
    monkeypatch.setattr(
        BlockTableReader, "check_rows", lambda self: check(self))

    repair(root)
    assert check.call_count == 1
    repair(root)
    assert check.call_count == 1
    write_blocks(table_path, [("chr1", 0, 10), ("chr1", 20, 30)])
    repair(root)
    assert check.call_count == 2


def test_a_second_repair_refuses_a_bad_table_again(
    table_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    write_blocks(table_path, [("chr1", 0, 50), ("chr1", 10, 20)])

    first = refusal_of_the_repair(table_path, caplog)
    second = refusal_of_the_repair(table_path, caplog)

    assert first == second


def test_a_chain_file_has_no_statistics_task(tmp_path: pathlib.Path) -> None:
    impl = build_resource_implementation(
        a_liftover_chain().build_resource(tmp_path))

    assert impl.create_statistics_build_tasks() == []
    assert impl.calc_statistics_hash() == b"placeholder"
