"""The resource config model of a liftover chain states the cerberus rules.

``LiftoverChain`` validates its resource config with a pydantic resource
config model (gain#2569).  Its cerberus schema stays as the oracle, and each
row of the table below runs through both paths.
"""
from __future__ import annotations

from typing import Any

import pytest
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused

A_RESOURCE_ID = "chains/hg19_to_hg38"

_COORDINATES = {"del_prefix": "chr", "add_prefix": "Chr"}


def _a_chain(**fields: Any) -> dict[str, Any]:
    """Return a liftover chain config with ``fields`` over the minimum."""
    return {"type": "liftover_chain", "filename": "chain.gz", **fields}


def _without(key: str) -> dict[str, Any]:
    config = _a_chain()
    del config[key]
    return config


VALID = [
    pytest.param(
        _a_chain(),
        {"type": "liftover_chain", "filename": "chain.gz"},
        id="no-chrom-prefix"),
    pytest.param(
        _a_chain(chrom_prefix=None),
        {"type": "liftover_chain", "filename": "chain.gz",
         "chrom_prefix": None},
        id="chrom-prefix-null"),
    pytest.param(
        _a_chain(chrom_prefix={"variant_coordinates": _COORDINATES}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "chrom_prefix": {"variant_coordinates": {
             "del_prefix": "chr", "add_prefix": "Chr"}}},
        id="chrom-prefix-variant-coordinates-only"),
    pytest.param(
        _a_chain(chrom_prefix={
            "variant_coordinates": {"del_prefix": "chr"},
            "target_coordinates": {"add_prefix": "chr"},
        }),
        {"type": "liftover_chain", "filename": "chain.gz",
         "chrom_prefix": {
             "variant_coordinates": {"del_prefix": "chr"},
             "target_coordinates": {"add_prefix": "chr"}}},
        id="chrom-prefix-both-sides"),
    pytest.param(
        _a_chain(meta={"labels": None}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {"labels": None}},
        id="meta-labels-null"),
    pytest.param(
        _a_chain(meta={
            "description": "A chain.",
            "labels": {"source_genome": "hg19", 2024: "release"},
        }),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {
             "description": "A chain.",
             "labels": {"source_genome": "hg19", 2024: "release"}}},
        id="meta-description-and-labels"),
    pytest.param(
        _without("type"), {"filename": "chain.gz"}, id="no-type"),
    pytest.param(
        _a_chain(),
        {"type": "liftover_chain", "filename": "chain.gz"},
        id="no-meta"),
    pytest.param(
        _a_chain(meta={"summary": "A chain.", "extra": {"x": [1]}}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {"summary": "A chain.", "extra": {"x": [1]}}},
        id="meta-unknown-key"),
    pytest.param(
        _a_chain(meta={2024: "release"}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {2024: "release"}},
        id="meta-int-key"),
    pytest.param(
        _a_chain(meta={None: "x"}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {None: "x"}},
        id="meta-null-key"),
    pytest.param(
        _a_chain(meta={1.5: "x"}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {1.5: "x"}},
        id="meta-float-key"),
    pytest.param(
        _a_chain(meta={True: "x"}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {True: "x"}},
        id="meta-bool-key"),
    pytest.param(
        _a_chain(meta={"description": "A chain.", 2024: "release"}),
        {"type": "liftover_chain", "filename": "chain.gz",
         "meta": {"description": "A chain.", 2024: "release"}},
        id="meta-description-and-int-key"),
]

REFUSED = [
    pytest.param(_a_chain(unknown=1), id="unknown-top-level-key"),
    pytest.param(_without("filename"), id="no-filename"),
    pytest.param(_a_chain(filename=5), id="filename-int"),
    # YAML ``!!binary`` gives bytes. A lax model accepts bytes for a
    # string, so these rows pin the strict models.
    pytest.param(_a_chain(filename=b"chain.gz"), id="filename-bytes"),
    pytest.param(
        _a_chain(meta={"description": b"a chain"}),
        id="meta-description-bytes"),
    pytest.param(_a_chain(filename=None), id="filename-null"),
    pytest.param(_a_chain(type=None), id="type-null"),
    pytest.param(_a_chain(chrom_prefix="chr"), id="chrom-prefix-string"),
    pytest.param(
        _a_chain(chrom_prefix={"unknown": _COORDINATES}),
        id="chrom-prefix-unknown-key"),
    pytest.param(
        _a_chain(chrom_prefix={
            "variant_coordinates": {"del_prefix": "chr", "unknown": "x"},
        }),
        id="variant-coordinates-unknown-key"),
    pytest.param(
        _a_chain(chrom_prefix={"variant_coordinates": None}),
        id="variant-coordinates-null"),
    pytest.param(
        _a_chain(chrom_prefix={"target_coordinates": {"del_prefix": True}}),
        id="del-prefix-bool"),
    pytest.param(
        _a_chain(chrom_prefix={"target_coordinates": {"add_prefix": 1}}),
        id="add-prefix-int"),
    pytest.param(_a_chain(meta=None), id="meta-null"),
    pytest.param(_a_chain(meta="a chain"), id="meta-string"),
    pytest.param(_a_chain(meta={"labels": "x"}), id="meta-labels-string"),
    pytest.param(_a_chain(meta={"labels": ["x"]}), id="meta-labels-list"),
    pytest.param(_a_chain(meta={"description": 5}), id="meta-description-int"),
]


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: "type: liftover_chain\nfilename: chain.gz\n",
        }},
    }).get_resource(A_RESOURCE_ID)


def test_the_chain_declares_a_resource_config_model() -> None:
    assert LiftoverChain.resource_config_model is not None


@pytest.mark.parametrize(("config", "expected"), VALID)
def test_the_model_normalizes_a_liftover_chain_config(
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_normalizes_to(LiftoverChain, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
def test_the_model_refuses_a_liftover_chain_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(LiftoverChain, config, a_resource)
