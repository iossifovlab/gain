"""The resource config model of an allele score.

``AlleleScore`` validates its resource config with a pydantic resource config
model (gain#2574).  Its cerberus schema stays as the oracle, and each row of
the table below runs through both paths.  The rows of
``test_genomic_score_resource_config_model.py`` also run for ``AlleleScore``.
The rows here cover the keys that only an allele score has.

The model fills the cerberus default ``merge_vcf_scores: False`` (ADR 0046,
decision 13).  The model refuses a bool in an integer field of the allele
column blocks, and cerberus accepts it (ADR 0046, decision 9).
"""
from __future__ import annotations

import copy
import itertools
from typing import Any

import pytest
from gain.genomic_resources.genomic_scores import AlleleScore
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_comparison import (
    normalize_by_schema,
)
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_both_paths_agree

A_RESOURCE_ID = "scores/cadd"

#: The four keys that address a column.  At most one may be present.
COLUMN_KEYS: dict[str, Any] = {
    "index": 2,
    "name": "ref",
    "column_index": 3,
    "column_name": "ref",
}

#: The column blocks of ``table`` that only an allele score has.
ALLELE_COLUMN_BLOCKS = ("reference", "alternative", "variant")


def _an_allele_score_config(**fields: Any) -> dict[str, Any]:
    """Return a minimal allele score config with ``fields`` over it."""
    return {
        "table": {"filename": "data.tsv.gz"},
        **fields,
    }


def _with_table(**table: Any) -> dict[str, Any]:
    return _an_allele_score_config(
        table={"filename": "data.tsv.gz", **table})


def _with_score(**score: Any) -> dict[str, Any]:
    return _an_allele_score_config(scores=[score])


def _every_key() -> dict[str, Any]:
    """Return a config that uses every key of the schema."""
    return {
        "type": "allele_score",
        "meta": {
            "description": "A score.",
            "labels": {"reference_genome": "hg38"},
        },
        "allele_score_mode": "substitutions",
        "allele_multiplicity": "many",
        "merge_vcf_scores": True,
        "table": {
            "filename": "data.tsv.gz",
            "index_filename": "data.tsv.gz.tbi",
            "zero_based": True,
            "desc": "The table.",
            "format": "tabix",
            "header_mode": "list",
            "header": ["chrom", "pos", "ref", "alt", "var", "score"],
            "chrom": {"column_name": "chrom"},
            "pos_begin": {"index": 1},
            "pos_end": {"column_index": 1},
            "reference": {"column_name": "ref"},
            "alternative": {"name": "alt"},
            "variant": {"index": 4},
            "chrom_mapping": {"add_prefix": "chr"},
            "fetch_size": 1,
            "buffer_fetch_size": 1,
            "use_buffered_threshold": 0,
        },
        "scores": [
            {
                "id": "s1",
                "column_index": 5,
                "type": "float",
                "desc": "The score.",
                "na_values": ["NA", "."],
                "large_values_desc": "large",
                "small_values_desc": "small",
                "histogram": {"type": "number", "number_of_bins": 10},
                "aggregator": "max",
            },
        ],
        "default_annotation": [{"source": "s1"}],
    }


def _allele_column_key_pairs() -> list[Any]:
    """Return a row for each pair of the column keys in each allele block."""
    return [
        pytest.param(
            _with_table(**{block: {
                first: COLUMN_KEYS[first], second: COLUMN_KEYS[second]}}),
            id=f"{block}-{first}-and-{second}")
        for block in ALLELE_COLUMN_BLOCKS
        for first, second in itertools.combinations(COLUMN_KEYS, 2)
    ]


CONFIGS = [
    pytest.param(_an_allele_score_config(), id="minimal"),
    pytest.param(_every_key(), id="every-key"),
    *[
        pytest.param(
            _an_allele_score_config(merge_vcf_scores=value),
            id=f"merge-vcf-scores-{label}")
        for label, value in (
            ("null", None), ("true", True), ("false", False),
            ("1", 1), ("yes", "yes"))
    ],
    *[
        pytest.param(
            _an_allele_score_config(allele_score_mode=value),
            id=f"allele-score-mode-{label}")
        for label, value in (
            ("substitutions", "substitutions"), ("alleles", "alleles"),
            ("unknown", "variants"), ("newline", "alleles\n"),
            ("null", None))
    ],
    *[
        pytest.param(
            _an_allele_score_config(allele_multiplicity=value),
            id=f"allele-multiplicity-{label}")
        for label, value in (
            ("one", "one"), ("many", "many"), ("upper-case", "ONE"),
            ("empty", ""), ("newline", "one\n"))
    ],
    *[
        pytest.param(
            _with_table(**{block: {key: value}}),
            id=f"{block}-{key}-alone")
        for block in ALLELE_COLUMN_BLOCKS
        for key, value in COLUMN_KEYS.items()
    ],
    *_allele_column_key_pairs(),
    pytest.param(
        _with_score(id="s", index=2, column_name="s"),
        id="score-index-and-column-name"),
    pytest.param(
        _with_table(chrom={"name": "chrom", "column_index": 0}),
        id="chrom-name-and-column-index"),
    pytest.param(
        _an_allele_score_config(unknown=1), id="unknown-top-level-key"),
    pytest.param(_with_table(unknown=1), id="unknown-table-key"),
    pytest.param(
        _with_table(reference={"column_name": "ref", "unknown": 1}),
        id="unknown-reference-key"),
    pytest.param(_with_score(id="s", unknown=1), id="unknown-score-key"),
    pytest.param(
        _with_score(id="s", column_name="s", aggregator="mean"),
        id="aggregator-mean"),
    pytest.param(
        _with_score(id="s", column_name="s", aggregator="maximum"),
        id="aggregator-unknown"),
]


#: The configs with a bool in an integer field of ``reference``.  Cerberus
#: accepts each, and the model refuses each (ADR 0046, decision 9).
BOOL_IN_A_REFERENCE_INTEGER = [
    pytest.param(
        _with_table(reference={key: True}), id=f"reference-{key}-true")
    for key in ("index", "column_index")
]


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: (
                "type: allele_score\ntable:\n  filename: data.tsv.gz\n"),
        }},
    }).get_resource(A_RESOURCE_ID)


def test_the_allele_score_declares_a_resource_config_model() -> None:
    assert AlleleScore.resource_config_model is not None


@pytest.mark.parametrize("config", [
    pytest.param(_an_allele_score_config(), id="absent"),
    pytest.param(
        _an_allele_score_config(merge_vcf_scores=None), id="null"),
])
def test_the_model_fills_merge_vcf_scores_with_false(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    normalized = AlleleScore.validate_and_normalize_schema(
        copy.deepcopy(config), a_resource)

    assert normalized["merge_vcf_scores"] is False


@pytest.mark.parametrize("config", CONFIGS)
def test_both_paths_agree_on_an_allele_score_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_both_paths_agree(AlleleScore, config, a_resource)


@pytest.mark.parametrize("config", BOOL_IN_A_REFERENCE_INTEGER)
def test_the_model_refuses_a_bool_in_a_reference_integer(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert normalize_by_schema(AlleleScore, config) is not None

    with pytest.raises(
            MalformedResourceError,
            match=f"Invalid configuration: {A_RESOURCE_ID}"):
        AlleleScore.validate_and_normalize_schema(
            copy.deepcopy(config), a_resource)
