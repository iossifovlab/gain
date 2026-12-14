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
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused
from .test_genomic_score_resource_config_model import (
    A_RESOURCE_ID,
    COLUMN_KEYS,
    _a_score_config,
    _assert_only_the_schema_accepts,
    _with_score,
    _with_table,
)

#: The column blocks of ``table`` that only an allele score has.
ALLELE_COLUMN_BLOCKS = ("reference", "alternative", "variant")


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


VALID = [
    pytest.param(
        _a_score_config(),
        {"table": {"filename": "data.tsv.gz"}, "merge_vcf_scores": False},
        id="minimal"),
    pytest.param(
        _every_key(),
        {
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
        },
        id="every-key"),
    pytest.param(
        _a_score_config(merge_vcf_scores=None),
        {"table": {"filename": "data.tsv.gz"}, "merge_vcf_scores": False},
        id="merge-vcf-scores-null"),
    pytest.param(
        _a_score_config(merge_vcf_scores=True),
        {"table": {"filename": "data.tsv.gz"}, "merge_vcf_scores": True},
        id="merge-vcf-scores-true"),
    pytest.param(
        _a_score_config(merge_vcf_scores=False),
        {"table": {"filename": "data.tsv.gz"}, "merge_vcf_scores": False},
        id="merge-vcf-scores-false"),
    *[
        pytest.param(
            _a_score_config(allele_score_mode=value),
            {"table": {"filename": "data.tsv.gz"},
             "allele_score_mode": value,
             "merge_vcf_scores": False},
            id=f"allele-score-mode-{value}")
        for value in ("substitutions", "alleles")
    ],
    *[
        pytest.param(
            _a_score_config(allele_multiplicity=value),
            {"table": {"filename": "data.tsv.gz"},
             "allele_multiplicity": value,
             "merge_vcf_scores": False},
            id=f"allele-multiplicity-{value}")
        for value in ("one", "many")
    ],
    *[
        pytest.param(
            _with_table(**{block: {key: value}}),
            {"table": {"filename": "data.tsv.gz", block: {key: value}},
             "merge_vcf_scores": False},
            id=f"{block}-{key}-alone")
        for block in ALLELE_COLUMN_BLOCKS
        for key, value in COLUMN_KEYS.items()
    ],
    pytest.param(
        _with_score(id="s", column_name="s", aggregator="mean"),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "column_name": "s", "aggregator": "mean"}],
         "merge_vcf_scores": False},
        id="aggregator-mean"),
]

REFUSED = [
    *[
        pytest.param(
            _a_score_config(merge_vcf_scores=value),
            id=f"merge-vcf-scores-{label}")
        for label, value in (("1", 1), ("yes", "yes"))
    ],
    *[
        pytest.param(
            _a_score_config(allele_score_mode=value),
            id=f"allele-score-mode-{label}")
        for label, value in (
            ("unknown", "variants"), ("newline", "alleles\n"),
            ("null", None))
    ],
    *[
        pytest.param(
            _a_score_config(allele_multiplicity=value),
            id=f"allele-multiplicity-{label}")
        for label, value in (
            ("upper-case", "ONE"), ("empty", ""), ("newline", "one\n"))
    ],
    *_allele_column_key_pairs(),
    pytest.param(
        _with_score(id="s", index=2, column_name="s"),
        id="score-index-and-column-name"),
    pytest.param(
        _with_table(chrom={"name": "chrom", "column_index": 0}),
        id="chrom-name-and-column-index"),
    pytest.param(
        _a_score_config(unknown=1), id="unknown-top-level-key"),
    pytest.param(_with_table(unknown=1), id="unknown-table-key"),
    pytest.param(
        _with_table(reference={"column_name": "ref", "unknown": 1}),
        id="unknown-reference-key"),
    pytest.param(_with_score(id="s", unknown=1), id="unknown-score-key"),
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
    pytest.param(_a_score_config(), id="absent"),
    pytest.param(
        _a_score_config(merge_vcf_scores=None), id="null"),
])
def test_the_model_fills_merge_vcf_scores_with_false(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    normalized = AlleleScore.validate_and_normalize_schema(
        copy.deepcopy(config), a_resource)

    assert normalized["merge_vcf_scores"] is False


@pytest.mark.parametrize(("config", "expected"), VALID)
def test_the_model_normalizes_an_allele_score_config(
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_normalizes_to(AlleleScore, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
def test_the_model_refuses_an_allele_score_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(AlleleScore, config, a_resource)


@pytest.mark.parametrize("config", BOOL_IN_A_REFERENCE_INTEGER)
def test_the_model_refuses_a_bool_in_a_reference_integer(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    _assert_only_the_schema_accepts(AlleleScore, config, a_resource)
