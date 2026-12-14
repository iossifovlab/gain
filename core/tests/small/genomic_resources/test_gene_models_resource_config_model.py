"""The resource config model of gene models states the cerberus rules.

``GeneModels`` validates its resource config with a pydantic resource config
model (gain#2571).  Its cerberus schema stays as the oracle, and each row of
the table below runs through both paths.
"""
from __future__ import annotations

from typing import Any

import pytest
from gain.genomic_resources.gene_models.gene_models import GeneModels
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused

A_RESOURCE_ID = "gene_models/refGene"


def _gene_models(**fields: Any) -> dict[str, Any]:
    """Return a gene models config with ``fields`` over the minimum."""
    return {"type": "gene_models", "filename": "genes.txt", **fields}


def _without(key: str) -> dict[str, Any]:
    config = _gene_models()
    del config[key]
    return config


VALID = [
    pytest.param(
        _gene_models(),
        {"type": "gene_models", "filename": "genes.txt"},
        id="only-filename"),
    pytest.param(
        _gene_models(format="refflat", gene_mapping="mapping.txt"),
        {"type": "gene_models", "filename": "genes.txt",
         "format": "refflat", "gene_mapping": "mapping.txt"},
        id="format-and-gene-mapping"),
    pytest.param(
        _gene_models(chrom_mapping={"filename": "chroms.txt"}),
        {"type": "gene_models", "filename": "genes.txt",
         "chrom_mapping": {"filename": "chroms.txt"}},
        id="chrom-mapping-filename"),
    pytest.param(
        _gene_models(chrom_mapping={"add_prefix": "chr"}),
        {"type": "gene_models", "filename": "genes.txt",
         "chrom_mapping": {"add_prefix": "chr"}},
        id="chrom-mapping-add-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={"del_prefix": "chr"}),
        {"type": "gene_models", "filename": "genes.txt",
         "chrom_mapping": {"del_prefix": "chr"}},
        id="chrom-mapping-del-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={"add_prefix": ""}),
        {"type": "gene_models", "filename": "genes.txt",
         "chrom_mapping": {"add_prefix": ""}},
        id="chrom-mapping-empty-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={}),
        {"type": "gene_models", "filename": "genes.txt",
         "chrom_mapping": {}},
        id="chrom-mapping-empty"),
    pytest.param(
        _gene_models(meta={"summary": "Genes.", "extra": {"x": [1]}}),
        {"type": "gene_models", "filename": "genes.txt",
         "meta": {"summary": "Genes.", "extra": {"x": [1]}}},
        id="meta-unknown-key"),
    pytest.param(_without("type"), {"filename": "genes.txt"}, id="no-type"),
]

REFUSED = [
    pytest.param(_without("filename"), id="no-filename"),
    pytest.param(_gene_models(filename=None), id="filename-null"),
    pytest.param(_gene_models(format=5), id="format-int"),
    pytest.param(_gene_models(format=None), id="format-null"),
    pytest.param(_gene_models(gene_mapping=5), id="gene-mapping-int"),
    pytest.param(_gene_models(unknown=1), id="unknown-top-level-key"),
    pytest.param(_gene_models(chrom_mapping=None), id="chrom-mapping-null"),
    pytest.param(_gene_models(chrom_mapping="chr"), id="chrom-mapping-str"),
    pytest.param(
        _gene_models(chrom_mapping={"unknown": "x"}),
        id="chrom-mapping-unknown-key"),
    pytest.param(
        _gene_models(chrom_mapping={
            "filename": "chroms.txt", "add_prefix": "chr"}),
        id="chrom-mapping-filename-and-add-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={
            "filename": "chroms.txt", "del_prefix": "chr"}),
        id="chrom-mapping-filename-and-del-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={
            "add_prefix": "chr", "del_prefix": "chr"}),
        id="chrom-mapping-add-and-del-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={
            "filename": "chroms.txt",
            "add_prefix": "chr",
            "del_prefix": "chr"}),
        id="chrom-mapping-all-three-keys"),
    pytest.param(
        _gene_models(chrom_mapping={
            "filename": "chroms.txt", "add_prefix": ""}),
        id="chrom-mapping-filename-and-empty-prefix"),
    pytest.param(
        _gene_models(chrom_mapping={"add_prefix": 5}),
        id="chrom-mapping-add-prefix-int"),
    pytest.param(
        _gene_models(chrom_mapping={"del_prefix": None}),
        id="chrom-mapping-del-prefix-null"),
    pytest.param(_gene_models(type=None), id="type-null"),
    pytest.param(_gene_models(meta=None), id="meta-null"),
]


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: "type: gene_models\nfilename: genes.txt\n",
        }},
    }).get_resource(A_RESOURCE_ID)


def test_the_gene_models_declare_a_resource_config_model() -> None:
    assert GeneModels.resource_config_model is not None


@pytest.mark.parametrize(("config", "expected"), VALID)
def test_the_model_normalizes_a_gene_models_config(
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_normalizes_to(GeneModels, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
def test_the_model_refuses_a_gene_models_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(GeneModels, config, a_resource)
