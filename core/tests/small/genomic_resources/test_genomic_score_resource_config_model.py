"""The resource config model of a position, a fragment and an allele score.

``PositionScore`` and ``FragmentScore`` (gain#2573) and ``AlleleScore``
(gain#2574) validate their resource config with a pydantic resource config
model.  Their cerberus schemas stay as the oracle, and each row of the table
below runs through both paths for each kind.  The keys that only an allele
score has are in ``test_allele_score_resource_config_model.py``.  Two
deviations are known, and the model refuses in both: a bool in an integer
field (ADR 0046, decision 9) and an aggregator name with a trailing newline
(ADR 0046, decision 12).
"""
from __future__ import annotations

import copy
import itertools
from typing import Any

import pytest
from gain.genomic_resources.aggregators import AGGREGATOR_CLASS_DICT
from gain.genomic_resources.genomic_scores import (
    AlleleScore,
    FragmentScore,
    PositionScore,
)
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_comparison import (
    normalize_by_schema,
)
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.resource_implementation import (
    ResourceConfigValidationMixin,
)
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import assert_normalizes_to, assert_refused

A_RESOURCE_ID = "scores/phastcons"

KINDS = [
    pytest.param(PositionScore, id="position_score"),
    pytest.param(FragmentScore, id="fragment_score"),
    pytest.param(AlleleScore, id="allele_score"),
]

#: The four keys that address a column.  At most one may be present.
COLUMN_KEYS: dict[str, Any] = {
    "index": 2,
    "name": "score",
    "column_index": 3,
    "column_name": "score",
}

#: The blocks of ``table`` that address a column.
COLUMN_BLOCKS = ("chrom", "pos_begin", "pos_end")

CHROM_MAPPING_KEYS: dict[str, Any] = {
    "filename": "mapping.txt",
    "add_prefix": "chr",
    "del_prefix": "chr",
}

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


def _a_score_config(**fields: Any) -> dict[str, Any]:
    """Return a minimal score config with ``fields`` over it."""
    return {
        "table": {"filename": "data.tsv.gz"},
        **fields,
    }


def _with_table(**table: Any) -> dict[str, Any]:
    return _a_score_config(table={"filename": "data.tsv.gz", **table})


def _with_score(**score: Any) -> dict[str, Any]:
    return _a_score_config(scores=[score])


def _with_aggregator(aggregator: Any) -> dict[str, Any]:
    return _with_score(id="s", column_name="s", aggregator=aggregator)


def _every_key() -> dict[str, Any]:
    """Return a config that uses every key of the schema."""
    return {
        "type": "position_score",
        "meta": {
            "description": "A score.",
            "labels": {"reference_genome": "hg38"},
        },
        "table": {
            "filename": "data.tsv.gz",
            "index_filename": "data.tsv.gz.tbi",
            "zero_based": True,
            "desc": "The table.",
            "format": "tabix",
            "header_mode": "list",
            "header": ["chrom", "pos_begin", "pos_end", "score"],
            "chrom": {"column_name": "chrom"},
            "pos_begin": {"index": 1},
            "pos_end": {"column_index": 2},
            "chrom_mapping": {"add_prefix": "chr"},
            "fetch_size": 1,
            "buffer_fetch_size": 1,
            "use_buffered_threshold": 0,
        },
        "scores": [
            {
                "id": "s1",
                "name": "score",
                "type": "float",
                "desc": "The score.",
                "na_values": ["NA", "."],
                "large_values_desc": "large",
                "small_values_desc": "small",
                "histogram": copy.deepcopy(FULL_HISTOGRAMS["number"]),
                "aggregator": "max",
            },
            {"id": "s2", "index": 4},
            {"id": "s3", "column_index": 5},
            {"id": "s4", "column_name": "s4"},
        ],
        "default_annotation": [{"source": "s1"}],
    }


def _column_key_pairs() -> list[Any]:
    """Return a row for each pair of the column keys in each place."""
    rows = []
    for first, second in itertools.combinations(COLUMN_KEYS, 2):
        pair = {first: COLUMN_KEYS[first], second: COLUMN_KEYS[second]}
        rows.append(pytest.param(
            _with_score(id="s", **pair), id=f"score-{first}-and-{second}"))
        rows.extend(
            pytest.param(
                _with_table(**{block: pair}),
                id=f"{block}-{first}-and-{second}")
            for block in COLUMN_BLOCKS)
    return rows


def _single_column_keys() -> list[Any]:
    """Return a valid row for each column key alone, in each place."""
    rows = []
    for key, value in COLUMN_KEYS.items():
        rows.append(pytest.param(
            _with_score(id="s", **{key: value}),
            {"table": {"filename": "data.tsv.gz"},
             "scores": [{"id": "s", key: value}]},
            id=f"score-{key}-alone"))
        rows.extend(
            pytest.param(
                _with_table(**{block: {key: value}}),
                {"table": {"filename": "data.tsv.gz", block: {key: value}}},
                id=f"{block}-{key}-alone")
            for block in COLUMN_BLOCKS)
    return rows


def _chrom_mapping_pairs() -> list[Any]:
    return [
        pytest.param(
            _with_table(chrom_mapping={
                first: CHROM_MAPPING_KEYS[first],
                second: CHROM_MAPPING_KEYS[second],
            }),
            id=f"chrom-mapping-{first}-and-{second}")
        for first, second in itertools.combinations(CHROM_MAPPING_KEYS, 2)
    ]


def _registered_aggregators() -> list[Any]:
    """Return a valid row for each registered aggregator."""
    rows = []
    for name, aggregator_class in AGGREGATOR_CLASS_DICT.items():
        aggregator = f"{name}(, )" if aggregator_class.parametrized else name
        rows.append(pytest.param(
            _with_aggregator(aggregator),
            {"table": {"filename": "data.tsv.gz"},
             "scores": [
                 {"id": "s", "column_name": "s", "aggregator": aggregator}]},
            id=f"aggregator-{name}"))
    return rows


def _an_aggregator_row(aggregator: str, row_id: str) -> Any:
    return pytest.param(
        _with_aggregator(aggregator),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [
             {"id": "s", "column_name": "s", "aggregator": aggregator}]},
        id=row_id)


def _without_table() -> dict[str, Any]:
    config = _a_score_config(scores=[{"id": "s"}])
    del config["table"]
    return config


#: The configs that each kind accepts, and the normalized config of each.
#: The allele score also fills ``merge_vcf_scores`` (ADR 0046, decision 13).
VALID = [
    pytest.param(
        _a_score_config(), {"table": {"filename": "data.tsv.gz"}},
        id="minimal"),
    pytest.param(
        _every_key(),
        {
            "type": "position_score",
            "meta": {
                "description": "A score.",
                "labels": {"reference_genome": "hg38"},
            },
            "table": {
                "filename": "data.tsv.gz",
                "index_filename": "data.tsv.gz.tbi",
                "zero_based": True,
                "desc": "The table.",
                "format": "tabix",
                "header_mode": "list",
                "header": ["chrom", "pos_begin", "pos_end", "score"],
                "chrom": {"column_name": "chrom"},
                "pos_begin": {"index": 1},
                "pos_end": {"column_index": 2},
                "chrom_mapping": {"add_prefix": "chr"},
                "fetch_size": 1,
                "buffer_fetch_size": 1,
                "use_buffered_threshold": 0,
            },
            "scores": [
                {
                    "id": "s1",
                    "name": "score",
                    "type": "float",
                    "desc": "The score.",
                    "na_values": ["NA", "."],
                    "large_values_desc": "large",
                    "small_values_desc": "small",
                    "histogram": {
                        "type": "number",
                        "plot_function": "plot.py",
                        "number_of_bins": 100,
                        "view_range": {"min": 0, "max": 1.5},
                        "x_log_scale": True,
                        "y_log_scale": False,
                        "x_min_log": 0.001,
                    },
                    "aggregator": "max",
                },
                {"id": "s2", "index": 4},
                {"id": "s3", "column_index": 5},
                {"id": "s4", "column_name": "s4"},
            ],
            "default_annotation": [{"source": "s1"}],
        },
        id="every-key"),
    *_single_column_keys(),
    pytest.param(
        _with_table(chrom_mapping={"filename": "mapping.txt"}),
        {"table": {
            "filename": "data.tsv.gz",
            "chrom_mapping": {"filename": "mapping.txt"}}},
        id="chrom-mapping-filename-alone"),
    pytest.param(
        _with_table(chrom_mapping={"add_prefix": "chr"}),
        {"table": {
            "filename": "data.tsv.gz",
            "chrom_mapping": {"add_prefix": "chr"}}},
        id="chrom-mapping-add_prefix-alone"),
    pytest.param(
        _with_table(chrom_mapping={"del_prefix": "chr"}),
        {"table": {
            "filename": "data.tsv.gz",
            "chrom_mapping": {"del_prefix": "chr"}}},
        id="chrom-mapping-del_prefix-alone"),
    *_registered_aggregators(),
    _an_aggregator_row("join(, )", "aggregator-join-comma"),
    _an_aggregator_row("join()", "aggregator-join-empty"),
    _an_aggregator_row("join(a)(b)", "aggregator-join-twice"),
    pytest.param(
        _with_score(id="s", na_values="-1"),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "na_values": "-1"}]},
        id="na-values-string"),
    pytest.param(
        _with_score(id="s", na_values=["-1", "NA"]),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "na_values": ["-1", "NA"]}]},
        id="na-values-list"),
    pytest.param(
        _with_table(header="chrom pos score"),
        {"table": {"filename": "data.tsv.gz", "header": "chrom pos score"}},
        id="header-string"),
    pytest.param(
        _with_table(header=["chrom", "pos", "score"]),
        {"table": {
            "filename": "data.tsv.gz",
            "header": ["chrom", "pos", "score"]}},
        id="header-list"),
    pytest.param(
        _a_score_config(default_annotation={"unknown": {"x": 1}, 5: None}),
        {"table": {"filename": "data.tsv.gz"},
         "default_annotation": {"unknown": {"x": 1}, 5: None}},
        id="default-annotation-dict-unknown-keys"),
    pytest.param(
        _a_score_config(default_annotation=[{"source": "s"}]),
        {"table": {"filename": "data.tsv.gz"},
         "default_annotation": [{"source": "s"}]},
        id="default-annotation-list"),
    pytest.param(
        _with_score(
            id="s", histogram=copy.deepcopy(FULL_HISTOGRAMS["number"])),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "histogram": {
             "type": "number",
             "plot_function": "plot.py",
             "number_of_bins": 100,
             "view_range": {"min": 0, "max": 1.5},
             "x_log_scale": True,
             "y_log_scale": False,
             "x_min_log": 0.001}}]},
        id="number-histogram"),
    pytest.param(
        _with_score(
            id="s",
            histogram=copy.deepcopy(FULL_HISTOGRAMS["categorical"])),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "histogram": {
             "type": "categorical",
             "plot_function": "plot.py",
             "y_log_scale": True,
             "x_min_log": 1,
             "label_rotation": 90,
             "value_order": ["low", 2, "high"],
             "displayed_values_count": 10,
             "displayed_values_percent": 50.0}}]},
        id="categorical-histogram"),
    pytest.param(
        _with_score(id="s", histogram=copy.deepcopy(FULL_HISTOGRAMS["null"])),
        {"table": {"filename": "data.tsv.gz"},
         "scores": [{"id": "s", "histogram": {
             "type": "null",
             "plot_function": "plot.py",
             "reason": "No histogram for this score."}}]},
        id="null-histogram"),
    pytest.param(
        _a_score_config(scores=[]),
        {"table": {"filename": "data.tsv.gz"}, "scores": []},
        id="scores-empty"),
]

#: The configs that each kind refuses.
REFUSED = [
    *_column_key_pairs(),
    *_chrom_mapping_pairs(),
    pytest.param(_with_aggregator("join"), id="aggregator-bare-join"),
    pytest.param(_with_aggregator("count()"), id="aggregator-count-empty"),
    pytest.param(
        _with_aggregator("join(a\nb)"), id="aggregator-join-newline-inside"),
    pytest.param(_with_aggregator("maximum"), id="aggregator-unknown"),
    pytest.param(_with_aggregator(None), id="aggregator-null"),
    pytest.param(_with_aggregator(5), id="aggregator-int"),
    pytest.param(
        _with_aggregator(
            {"aggregator_type": "join", "parameters": [","]}),
        id="aggregator-dict"),
    pytest.param(_without_table(), id="no-table"),
    pytest.param(
        _a_score_config(table={"format": "tsv"}), id="no-table-filename"),
    pytest.param(
        _with_score(column_name="s", type="float"), id="score-without-id"),
    pytest.param(_with_table(fetch_size=0), id="fetch-size-0"),
    pytest.param(
        _with_table(buffer_fetch_size=0), id="buffer-fetch-size-0"),
    pytest.param(
        _with_table(use_buffered_threshold=-1),
        id="use-buffered-threshold-minus-1"),
    pytest.param(_with_table(fetch_size=1.5), id="fetch-size-float"),
    pytest.param(_with_table(fetch_size="10"), id="fetch-size-string"),
    pytest.param(_with_score(id="s", na_values=-1), id="na-values-int"),
    pytest.param(_with_table(header=5), id="header-int"),
    pytest.param(_with_table(zero_based=1), id="zero-based-int"),
    pytest.param(
        _a_score_config(default_annotation="s"),
        id="default-annotation-string"),
    pytest.param(_a_score_config(unknown=1), id="unknown-top-level-key"),
    pytest.param(_with_table(unknown=1), id="unknown-table-key"),
    pytest.param(
        _with_table(chrom={"column_name": "chrom", "unknown": 1}),
        id="unknown-column-block-key"),
    pytest.param(
        _with_score(id="s", unknown=1), id="unknown-score-key"),
    pytest.param(
        _with_score(id="s", histogram={"type": "null", "number_of_bins": 5}),
        id="histogram-key-under-the-wrong-type"),
    pytest.param(_a_score_config(scores=None), id="scores-null"),
    pytest.param(_a_score_config(scores=["s"]), id="score-string"),
    pytest.param(_with_table(chrom=None), id="column-block-null"),
    pytest.param(_with_score(id="s", desc=None), id="score-desc-null"),
]

#: The aggregator names with a trailing newline.  Cerberus accepts each, and
#: the model refuses each (ADR 0046, decision 12).
TRAILING_NEWLINE = [
    pytest.param(_with_aggregator("count\n"), id="count-newline"),
    pytest.param(_with_aggregator("join(x)\n"), id="join-newline"),
]


def _bool_in_an_integer_field() -> list[Any]:
    rows = [
        pytest.param(_with_table(**{key: True}), id=f"{key}-true")
        for key in (
            "fetch_size", "buffer_fetch_size", "use_buffered_threshold")
    ]
    rows.append(pytest.param(
        _with_score(
            id="s",
            histogram={"type": "categorical", "label_rotation": True}),
        id="histogram-label-rotation-true"))
    for key in ("index", "column_index"):
        rows.extend([
            pytest.param(
                _with_score(id="s", **{key: True}), id=f"score-{key}-true"),
            pytest.param(
                _with_table(pos_begin={key: True}),
                id=f"pos-begin-{key}-true"),
        ])
    return rows


#: The configs with a bool in an integer field.  Cerberus accepts each, and
#: the model refuses each (ADR 0046, decision 9).
BOOL_IN_AN_INTEGER_FIELD = _bool_in_an_integer_field()


@pytest.fixture(scope="module")
def a_resource() -> GenomicResource:
    """Return a resource with a distinctive id, for the refusal message."""
    group, name = A_RESOURCE_ID.split("/")
    return build_inmemory_test_repository({
        group: {name: {
            GR_CONF_FILE_NAME: (
                "type: position_score\ntable:\n  filename: data.tsv.gz\n"),
        }},
    }).get_resource(A_RESOURCE_ID)


@pytest.mark.parametrize("kind", KINDS)
def test_the_kind_declares_a_resource_config_model(
    kind: type[ResourceConfigValidationMixin],
) -> None:
    assert kind.resource_config_model is not None


@pytest.mark.parametrize(("config", "expected"), VALID)
@pytest.mark.parametrize("kind", KINDS)
def test_the_model_normalizes_a_score_config(
    kind: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    expected: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    if kind is AlleleScore:
        expected = {**expected, "merge_vcf_scores": False}

    assert_normalizes_to(kind, config, expected, a_resource)


@pytest.mark.parametrize("config", REFUSED)
@pytest.mark.parametrize("kind", KINDS)
def test_the_model_refuses_a_score_config(
    kind: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    assert_refused(kind, config, a_resource)


def _assert_only_the_schema_accepts(
    kind: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    resource: GenomicResource,
) -> None:
    assert normalize_by_schema(kind, config) is not None

    with pytest.raises(
            MalformedResourceError,
            match=f"Invalid configuration: {A_RESOURCE_ID}"):
        kind.validate_and_normalize_schema(copy.deepcopy(config), resource)


@pytest.mark.parametrize("config", TRAILING_NEWLINE)
@pytest.mark.parametrize("kind", KINDS)
def test_the_model_refuses_an_aggregator_name_with_a_trailing_newline(
    kind: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    _assert_only_the_schema_accepts(kind, config, a_resource)


@pytest.mark.parametrize("config", BOOL_IN_AN_INTEGER_FIELD)
@pytest.mark.parametrize("kind", KINDS)
def test_the_model_refuses_a_bool_in_an_integer_field(
    kind: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    a_resource: GenomicResource,
) -> None:
    _assert_only_the_schema_accepts(kind, config, a_resource)


def _reversed(block: dict[str, Any]) -> dict[str, Any]:
    return dict(reversed(block.items()))


@pytest.mark.parametrize("kind", KINDS)
def test_the_model_keeps_the_key_order_of_the_config(
    kind: type[ResourceConfigValidationMixin],
    a_resource: GenomicResource,
) -> None:
    """The statistics hash serializes the ``table`` block in its order.

    The ``table`` block of an allele score also holds ``reference`` and
    ``alternative``, which the model declares after the other fields.
    """
    config = _every_key()
    if kind is AlleleScore:
        # Stated, so that the model fills no key at the end.
        config["merge_vcf_scores"] = True
        config["table"] = {
            "reference": {"column_name": "ref"},
            "alternative": {"column_name": "alt"},
            **config["table"],
        }
    config = _reversed(config)
    config["table"] = _reversed(config["table"])
    config["scores"] = [_reversed(score) for score in config["scores"]]

    normalized = kind.validate_and_normalize_schema(
        copy.deepcopy(config), a_resource)

    assert list(normalized) == list(config)
    assert list(normalized["table"]) == list(config["table"])
    assert [list(score) for score in normalized["scores"]] == [
        list(score) for score in config["scores"]]
