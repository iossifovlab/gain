# The test names state the behavior, so the tests have no docstrings (C0116).
# pylint: disable=C0116
"""The statistics of a score with a header line and no data rows.

Such a score opens with no contigs (gain#2740), so its statistics build
scans no region.  The build still writes every file the kind declares, so
a repair never leaves an earlier build's statistics in place as current.
"""
import json
import logging
import pathlib
from typing import Any

import pytest
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.testing.table_score_builder import (
    AlleleScoreBuilder,
    FragmentScoreBuilder,
    PositionScoreBuilder,
    a_fragment_score,
    a_position_score,
    an_allele_score,
)

from .conftest import captured_warnings

KIND_STATISTICS_FILES = {"coverage.json", "fragments.json", "alleles.json"}

A_RANGED_HISTOGRAM: dict[str, Any] = {
    "type": "number", "number_of_bins": 4,
    "view_range": {"min": 0, "max": 1},
}


def repair(repo_path: pathlib.Path, region_size: int = 1_000) -> None:
    cli_manage([
        "repo-repair", "-R", str(repo_path), "-j", "1",
        "--region-size", str(region_size)])


def stored(repo_path: pathlib.Path, name: str) -> dict[str, Any]:
    content = (repo_path / "statistics" / name).read_text()
    result = json.loads(content)
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize("region_size", [0, 1_000])
@pytest.mark.parametrize("builder, header, row, statistics_file", [
    (a_position_score(), "chrom pos_begin v", "chr1 10 0.1",
     "coverage.json"),
    (a_fragment_score(), "chrom pos_begin pos_end v", "chr1 10 20 0.1",
     "fragments.json"),
    (an_allele_score(), "chrom pos_begin reference alternative v",
     "chr1 10 A G 0.1", "alleles.json"),
])
def test_a_repair_replaces_the_statistics_of_a_score_that_lost_its_rows(
    tmp_path: pathlib.Path,
    builder: PositionScoreBuilder | FragmentScoreBuilder | AlleleScoreBuilder,
    header: str,
    row: str,
    statistics_file: str,
    region_size: int,
) -> None:
    score = builder.with_score("v", "float").with_tabix()
    score.with_data(f"{header}\n{row}").build_resource(tmp_path)
    repair(tmp_path, region_size)
    assert "chr1" in stored(tmp_path, statistics_file)["chromosomes"]
    for data_file in tmp_path.glob("data.txt.gz*"):
        data_file.unlink()
    score.with_data(header).build_resource(tmp_path)

    repair(tmp_path, region_size)

    assert stored(tmp_path, statistics_file)["chromosomes"] == {}
    written = {path.name for path in (tmp_path / "statistics").iterdir()}
    assert written & KIND_STATISTICS_FILES == {statistics_file}


@pytest.mark.parametrize("region_size", [0, 1_000])
def test_a_header_only_score_with_no_view_range_stores_a_null_histogram(
    tmp_path: pathlib.Path,
    region_size: int,
) -> None:
    (
        a_position_score()
        .with_score("v", "float")
        .with_tabix()
        .with_data("chrom pos_begin v")
        .build_resource(tmp_path)
    )

    repair(tmp_path, region_size)

    config = stored(tmp_path, "histogram_v.json")["config"]
    assert config["type"] == "null"
    assert config["reason"] == "min/max for v not found"


def test_a_header_only_score_with_a_view_range_stores_a_null_histogram(
    tmp_path: pathlib.Path,
) -> None:
    (
        a_position_score()
        .with_score("v", "float")
        .with_histogram(A_RANGED_HISTOGRAM)
        .with_tabix()
        .with_data("chrom pos_begin v")
        .build_resource(tmp_path)
    )

    repair(tmp_path)

    # An empty number histogram has NaN extremes, which JSON cannot carry.
    config = stored(tmp_path, "histogram_v.json")["config"]
    assert config["type"] == "null"
    assert config["reason"] == "no values for v"


def test_a_header_only_categorical_score_stores_an_empty_histogram(
    tmp_path: pathlib.Path,
) -> None:
    (
        a_position_score()
        .with_score("v", "str")
        .with_histogram({"type": "categorical"})
        .with_tabix()
        .with_data("chrom pos_begin v")
        .build_resource(tmp_path)
    )

    repair(tmp_path)

    histogram = stored(tmp_path, "histogram_v.json")
    assert histogram["config"]["type"] == "categorical"
    assert histogram["values"] == {}


def test_the_repairs_of_a_header_only_score_report_no_missing_statistics(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (
        a_position_score()
        .with_score("v", "float")
        .with_tabix()
        .with_data("chrom pos_begin v")
        .build_resource(tmp_path)
    )

    with caplog.at_level(logging.WARNING):
        repair(tmp_path)
        repair(tmp_path)

    messages = captured_warnings(caplog)
    assert not [
        message for message in messages
        if "unable to load histogram file" in message
        or "predate the current schema" in message
    ]
