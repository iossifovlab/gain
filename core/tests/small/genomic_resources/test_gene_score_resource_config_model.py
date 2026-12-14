"""The resource config model of a gene score states the cerberus rules.

``GeneScore`` validates its resource config with a pydantic resource config
model (gain#2572).  Its cerberus schema stays as the oracle, and each row of
the tables below runs through both paths.  The score histogram is a union of
three models picked by ``type``: the rows under the wrong type state the
``dependencies`` rules of ``ScoreResource.histogram_schema()``.
"""
from __future__ import annotations

import copy
from typing import Any

import pytest
from gain.gene_scores.gene_scores import GeneScore
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_comparison import (
    normalize_by_schema,
)
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused

A_RESOURCE_ID = "scores/pli"

#: For each histogram type, a histogram with every key of that type.
FULL_HISTOGRAMS: dict[str, dict[str, Any]] = {
    "number": {
        "type": "number",
        "plot_function": "plot.py",
        "number_of_bins": 100,
        "view_range": {"min": 0, "max": 1.5},
        "x_log_scale": True,
        "y_log_scale": False,
        "x_min_log": 0.001,
    },
    "categorical": {
        "type": "categorical",
        "plot_function": "plot.py",
        "y_log_scale": True,
        "x_min_log": 1,
        "label_rotation": 90,
        "value_order": ["low", 2, "high"],
        "displayed_values_count": 10,
        "displayed_values_percent": 50.0,
    },
    "null": {
        "type": "null",
        "plot_function": "plot.py",
        "reason": "No histogram for this score.",
    },
}

#: A value for each key that a ``dependencies`` rule allows under only some
#: of the histogram types.
_DEPENDENT_KEYS: dict[str, Any] = {
    "number_of_bins": 10,
    "view_range": {"min": 0, "max": 1},
    "x_log_scale": True,
    "y_log_scale": True,
    "x_min_log": 0.1,
    "label_rotation": 45,
    "value_order": ["a", "b"],
    "displayed_values_count": 5,
    "displayed_values_percent": 10,
    "reason": "none",
}


def _a_gene_score(**fields: Any) -> dict[str, Any]:
    """Return a gene score config with ``fields`` over the minimum."""
    return {
        "type": "gene_score",
        "filename": "scores.csv",
        "scores": [{"id": "pli"}],
        **fields,
    }


def _with_score(**score: Any) -> dict[str, Any]:
    return _a_gene_score(scores=[score])


def _with_histogram(histogram: Any) -> dict[str, Any]:
    return _with_score(id="pli", histogram=histogram)


def _without(key: str) -> dict[str, Any]:
    config = _a_gene_score()
    del config[key]
    return config


def _under_the_wrong_type() -> list[Any]:
    """Return a row for each dependent key under each type without it."""
    rows = []
    for key, value in _DEPENDENT_KEYS.items():
        for hist_type, histogram in FULL_HISTOGRAMS.items():
            if key in histogram:
                continue
            rows.append(pytest.param(
                _with_histogram({"type": hist_type, key: value}),
                id=f"{key}-under-{hist_type}"))
    return rows


VALID = [
    pytest.param(
        _a_gene_score(),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}]},
        id="score-with-only-id"),
    pytest.param(
        _with_score(
            id="pli", name="pLI", column_name="pli_col", type="float",
            desc="The pLI.", large_values_desc="intolerant",
            small_values_desc="tolerant"),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{
             "id": "pli",
             "name": "pLI",
             "column_name": "pli_col",
             "type": "float",
             "desc": "The pLI.",
             "large_values_desc": "intolerant",
             "small_values_desc": "tolerant"}]},
        id="score-with-every-string"),
    pytest.param(
        _a_gene_score(separator="\t", gene_column="symbol"),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}],
         "separator": "\t", "gene_column": "symbol"},
        id="separator-and-gene-column"),
    pytest.param(
        _with_histogram(copy.deepcopy(FULL_HISTOGRAMS["number"])),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {
             "type": "number",
             "plot_function": "plot.py",
             "number_of_bins": 100,
             "view_range": {"min": 0, "max": 1.5},
             "x_log_scale": True,
             "y_log_scale": False,
             "x_min_log": 0.001}}]},
        id="number-histogram-with-every-key"),
    pytest.param(
        _with_histogram(copy.deepcopy(FULL_HISTOGRAMS["categorical"])),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {
             "type": "categorical",
             "plot_function": "plot.py",
             "y_log_scale": True,
             "x_min_log": 1,
             "label_rotation": 90,
             "value_order": ["low", 2, "high"],
             "displayed_values_count": 10,
             "displayed_values_percent": 50.0}}]},
        id="categorical-histogram-with-every-key"),
    pytest.param(
        _with_histogram(copy.deepcopy(FULL_HISTOGRAMS["null"])),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {
             "type": "null",
             "plot_function": "plot.py",
             "reason": "No histogram for this score."}}]},
        id="null-histogram-with-every-key"),
    pytest.param(
        _with_histogram({"type": "number", "number_of_bins": 100}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {
             "type": "number", "number_of_bins": 100}}]},
        id="number-of-bins-int"),
    pytest.param(
        _with_histogram({"type": "number", "number_of_bins": 100.0}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {
             "type": "number", "number_of_bins": 100.0}}]},
        id="number-of-bins-float"),
    pytest.param(
        _with_histogram({"type": "null"}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli", "histogram": {"type": "null"}}]},
        id="null-histogram-only-type"),
    pytest.param(
        _a_gene_score(default_annotation={"attributes": ["pli"]}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}],
         "default_annotation": {"attributes": ["pli"]}},
        id="default-annotation-mapping"),
    pytest.param(
        _a_gene_score(default_annotation=[{"source": "pli"}]),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}],
         "default_annotation": [{"source": "pli"}]},
        id="default-annotation-list"),
    pytest.param(
        _a_gene_score(default_annotation={"unknown": {"x": 1}, 5: None}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}],
         "default_annotation": {"unknown": {"x": 1}, 5: None}},
        id="default-annotation-unknown-key"),
    pytest.param(
        _a_gene_score(meta={"summary": "A score.", "extra": {"x": [1]}}),
        {"type": "gene_score", "filename": "scores.csv",
         "scores": [{"id": "pli"}],
         "meta": {"summary": "A score.", "extra": {"x": [1]}}},
        id="meta-unknown-key"),
    pytest.param(
        _a_gene_score(scores=[]),
        {"type": "gene_score", "filename": "scores.csv", "scores": []},
        id="scores-empty"),
    pytest.param(
        _without("type"),
        {"filename": "scores.csv", "scores": [{"id": "pli"}]},
        id="no-type"),
]

REFUSED = [
    pytest.param(_without("filename"), id="no-filename"),
    pytest.param(_without("scores"), id="no-scores"),
    pytest.param(_a_gene_score(scores=None), id="scores-null"),
    pytest.param(_a_gene_score(scores={"id": "pli"}), id="scores-mapping"),
    pytest.param(_a_gene_score(scores=["pli"]), id="score-string"),
    pytest.param(_with_score(column_name="pli"), id="score-without-id"),
    pytest.param(_with_score(id=5), id="score-id-int"),
    pytest.param(_with_score(id="pli", unknown=1), id="score-unknown-key"),
    pytest.param(_with_score(id="pli", desc=None), id="score-desc-null"),
    pytest.param(_with_histogram(None), id="histogram-null"),
    pytest.param(_with_histogram({}), id="histogram-without-type"),
    pytest.param(
        _with_histogram({"plot_function": "plot.py"}),
        id="histogram-only-plot-function"),
    pytest.param(_with_histogram({"type": "nubmer"}), id="type-nubmer"),
    pytest.param(_with_histogram({"type": None}), id="type-null"),
    pytest.param(_with_histogram({"type": 5}), id="type-int"),
    pytest.param(_with_histogram(["number"]), id="histogram-list"),
    pytest.param(
        _with_histogram({"type": "number", "unknown": 1}),
        id="unknown-histogram-key"),
    pytest.param(
        _with_histogram({"type": "number", "number_of_bins": True}),
        id="number-of-bins-true"),
    pytest.param(
        _with_histogram({"type": "number", "number_of_bins": "10"}),
        id="number-of-bins-string"),
    pytest.param(
        _with_histogram({"type": "number", "number_of_bins": None}),
        id="number-of-bins-null"),
    pytest.param(
        _with_histogram({"type": "number", "view_range": {"min": "5"}}),
        id="view-range-min-string"),
    pytest.param(
        _with_histogram({"type": "number", "view_range": {"max": True}}),
        id="view-range-max-true"),
    pytest.param(
        _with_histogram({"type": "number", "view_range": {"mid": 1}}),
        id="view-range-unknown-key"),
    pytest.param(
        _with_histogram({"type": "number", "view_range": None}),
        id="view-range-null"),
    pytest.param(
        _with_histogram({"type": "number", "x_log_scale": "yes"}),
        id="x-log-scale-string"),
    pytest.param(
        _with_histogram({"type": "number", "x_log_scale": 1}),
        id="x-log-scale-int"),
    pytest.param(
        _with_histogram({"type": "categorical", "label_rotation": 1.5}),
        id="label-rotation-float"),
    pytest.param(
        _with_histogram({"type": "categorical", "value_order": "a"}),
        id="value-order-string"),
    pytest.param(
        _with_histogram({"type": "categorical", "value_order": [1.5]}),
        id="value-order-float-item"),
    pytest.param(
        _with_histogram(
            {"type": "categorical", "displayed_values_percent": True}),
        id="displayed-values-percent-true"),
    pytest.param(
        _with_histogram({"type": "null", "reason": 5}), id="reason-int"),
    pytest.param(
        _with_histogram({"type": "null", "plot_function": 5}),
        id="plot-function-int"),
    pytest.param(
        _a_gene_score(default_annotation="pli"),
        id="default-annotation-string"),
    pytest.param(
        _a_gene_score(default_annotation=None),
        id="default-annotation-null"),
    pytest.param(_a_gene_score(separator=None), id="separator-null"),
    pytest.param(_a_gene_score(gene_column=5), id="gene-column-int"),
    pytest.param(_a_gene_score(unknown=1), id="unknown-top-level-key"),
    pytest.param(_a_gene_score(filename=None), id="filename-null"),
    *_under_the_wrong_type(),
]

#: The configs with a bool in an integer field.  Cerberus accepts each, and
#: the model refuses each (ADR 0046).
BOOL_IN_AN_INTEGER_FIELD = [
    pytest.param(
        _with_histogram({"type": "categorical", "label_rotation": True}),
        id="label-rotation-true"),
    pytest.param(
        _with_histogram(
            {"type": "categorical", "displayed_values_count": True}),
        id="displayed-values-count-true"),
    pytest.param(
        _with_histogram({"type": "categorical", "value_order": [True]}),
        id="value-order-true-item"),
]


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: (
                "type: gene_score\nfilename: scores.csv\n"
                "scores:\n  - id: pli\n"),
        }},
    }).get_resource(A_RESOURCE_ID)


def test_the_gene_score_declares_a_resource_config_model() -> None:
    assert GeneScore.resource_config_model is not None


@pytest.mark.parametrize(("config", "expected"), VALID)
def test_the_model_normalizes_a_gene_score_config(
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_normalizes_to(GeneScore, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
def test_the_model_refuses_a_gene_score_config(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(GeneScore, config, a_resource)


@pytest.mark.parametrize("config", BOOL_IN_AN_INTEGER_FIELD)
def test_the_model_refuses_a_bool_in_an_integer_field(
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert normalize_by_schema(GeneScore, config) is not None

    with pytest.raises(
            MalformedResourceError,
            match=f"Invalid configuration: {A_RESOURCE_ID}"):
        GeneScore.validate_and_normalize_schema(
            copy.deepcopy(config), a_resource)
