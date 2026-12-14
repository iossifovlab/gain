"""The resource config model of a reference genome states the cerberus rules.

``ReferenceGenome`` validates its resource config with a pydantic resource
config model (gain#2570).  Its cerberus schema stays as the oracle, and each
row of the table below runs through both paths.
"""
from __future__ import annotations

from typing import Any

import pytest
from gain.genomic_resources.reference_genome import ReferenceGenome
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused

A_RESOURCE_ID = "genomes/hg38"

_X = ["chrX:10001-2781479", "chrX:155701383-156030895"]
_Y = ["chrY:10001-2781479", "chrY:56887903-57217415"]


def _a_genome(**fields: Any) -> dict[str, Any]:
    """Return a reference genome config with ``fields`` over the minimum."""
    return {"type": "genome", "filename": "genome.fa", **fields}


def _without(key: str) -> dict[str, Any]:
    config = _a_genome()
    del config[key]
    return config


VALID = [
    pytest.param(
        _a_genome(),
        {"type": "genome", "filename": "genome.fa"},
        id="only-filename"),
    pytest.param(
        _a_genome(index_file="genome.fa.idx"),
        {"type": "genome", "filename": "genome.fa",
         "index_file": "genome.fa.idx"},
        id="index-file"),
    pytest.param(
        _a_genome(chrom_prefix="chr"),
        {"type": "genome", "filename": "genome.fa", "chrom_prefix": "chr"},
        id="chrom-prefix-chr"),
    pytest.param(
        _a_genome(chrom_prefix=None),
        {"type": "genome", "filename": "genome.fa", "chrom_prefix": None},
        id="chrom-prefix-null"),
    pytest.param(
        _a_genome(PARS={"X": _X, "Y": _Y}),
        {"type": "genome", "filename": "genome.fa",
         "PARS": {
             "X": ["chrX:10001-2781479", "chrX:155701383-156030895"],
             "Y": ["chrY:10001-2781479", "chrY:56887903-57217415"]}},
        id="pars-x-and-y"),
    pytest.param(
        _a_genome(PARS={"X": _X, "Y": None}),
        {"type": "genome", "filename": "genome.fa",
         "PARS": {
             "X": ["chrX:10001-2781479", "chrX:155701383-156030895"],
             "Y": None}},
        id="pars-y-null"),
    pytest.param(
        _a_genome(PARS={"X": [], "Y": []}),
        {"type": "genome", "filename": "genome.fa",
         "PARS": {"X": [], "Y": []}},
        id="pars-empty-lists"),
    pytest.param(
        _a_genome(meta={"summary": "A genome.", "extra": {"x": [1]}}),
        {"type": "genome", "filename": "genome.fa",
         "meta": {"summary": "A genome.", "extra": {"x": [1]}}},
        id="meta-unknown-key"),
    pytest.param(
        _a_genome(meta={"labels": {"assembly": "hg38", 2024: "release"}}),
        {"type": "genome", "filename": "genome.fa",
         "meta": {"labels": {"assembly": "hg38", 2024: "release"}}},
        id="meta-labels"),
    pytest.param(_without("type"), {"filename": "genome.fa"}, id="no-type"),
]

REFUSED = [
    pytest.param(_without("filename"), id="no-filename"),
    pytest.param(_a_genome(filename=5), id="filename-int"),
    pytest.param(_a_genome(filename=None), id="filename-null"),
    pytest.param(_a_genome(filename=b"genome.fa"), id="filename-bytes"),
    pytest.param(_a_genome(index_file=None), id="index-file-null"),
    pytest.param(_a_genome(index_file=5), id="index-file-int"),
    pytest.param(_a_genome(unknown=1), id="unknown-top-level-key"),
    pytest.param(_a_genome(PARS=None), id="pars-null"),
    pytest.param(_a_genome(PARS=_X), id="pars-list"),
    pytest.param(_a_genome(PARS={"Y": _Y}), id="pars-without-x"),
    pytest.param(_a_genome(PARS={"X": _X}), id="pars-without-y"),
    pytest.param(_a_genome(PARS={"X": None, "Y": _Y}), id="pars-x-null"),
    pytest.param(
        _a_genome(PARS={"X": _X, "Y": _Y, "Z": []}), id="pars-unknown-key"),
    pytest.param(
        _a_genome(PARS={"X": "chrX:1-2", "Y": _Y}), id="pars-x-string"),
    pytest.param(
        _a_genome(PARS={"X": ["chrX:1-2", 5], "Y": _Y}),
        id="pars-x-int-item"),
    pytest.param(
        _a_genome(PARS={"X": _X, "Y": "chrY:1-2"}), id="pars-y-string"),
    pytest.param(_a_genome(chrom_prefix=5), id="chrom-prefix-int"),
    pytest.param(_a_genome(type=None), id="type-null"),
    pytest.param(_a_genome(meta=None), id="meta-null"),
]


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: "type: genome\nfilename: genome.fa\n",
        }},
    }).get_resource(A_RESOURCE_ID)


def test_the_genome_declares_a_resource_config_model() -> None:
    assert ReferenceGenome.resource_config_model is not None


@pytest.mark.parametrize(("config", "expected"), VALID)
def test_the_model_normalizes_a_reference_genome_config(
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_normalizes_to(ReferenceGenome, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
def test_the_model_refuses_a_reference_genome_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(ReferenceGenome, config, a_resource)
