"""The resource config models of the table-backed genomic scores.

A position score and a fragment score share one resource config model,
:class:`GenomicScoreConfig`.  It states the rules of
``build_genomic_score_schema()`` and of ``AGGREGATOR_SCHEMA`` (ADR 0046).
An allele score adds its own keys to the same parts, in
:class:`AlleleScoreConfig`.

The parts are these:

- :class:`ColumnAddress` holds the four keys that address a column.  At most
  one of them may be present.  A column block of ``table`` and an entry of
  ``scores`` both use the rule.
- :class:`GenomicScoreDefConfig` is an entry of ``scores``.
- :class:`GenomicScoreTableConfig` is the ``table`` block.
- :data:`AggregatorName` is the ``aggregator`` of a score entry.  It accepts
  the name of each aggregator of ``AGGREGATOR_CLASS_DICT``, and
  ``name(...)`` for a parametrized one.  The name must match exactly, so a
  trailing newline is refused.
- :class:`AlleleScoreTableConfig` is the ``table`` block of an allele score.
  It adds the column blocks ``reference``, ``alternative`` and ``variant``.
- :class:`AlleleScoreConfig` adds ``allele_score_mode``,
  ``allele_multiplicity`` and ``merge_vcf_scores``.  ``merge_vcf_scores`` is
  ``False`` when the config leaves it out or gives ``null``.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    StrictInt,
    model_serializer,
    model_validator,
)

from gain.genomic_resources.aggregators import AGGREGATOR_CLASS_DICT
from gain.genomic_resources.chrom_mapping_config import ChromMapping
from gain.genomic_resources.resource_config_model import (
    BaseResourceConfig,
    RequiredFilename,
    ResourceConfigModel,
    filled_default,
    omittable,
)
from gain.genomic_resources.score_config_model import ScoreHistogramConfig

#: The keys that address a column.  They exclude each other.
_COLUMN_KEYS = ("index", "name", "column_index", "column_name")


def _aggregator_patterns() -> list[re.Pattern[str]]:
    """Return a pattern for each registered aggregator."""
    return [
        re.compile(
            rf"{re.escape(name)}\(.*\)"
            if aggregator_class.parametrized
            else re.escape(name))
        for name, aggregator_class in AGGREGATOR_CLASS_DICT.items()
    ]


#: Built once at import, as ``AGGREGATOR_SCHEMA`` is.
_AGGREGATOR_PATTERNS = _aggregator_patterns()


def _check_aggregator_name(value: str) -> str:
    """Refuse a name that matches no registered aggregator exactly."""
    if not any(
            pattern.fullmatch(value) for pattern in _AGGREGATOR_PATTERNS):
        raise ValueError(f"{value!r} names no registered aggregator")
    return value


#: The ``aggregator`` of a score entry: a registered name, or
#: ``name(...)`` for a parametrized aggregator.
AggregatorName = Annotated[str, AfterValidator(_check_aggregator_name)]


class KeyOrderedConfig(ResourceConfigModel):
    """A block that dumps its keys in the order of the config.

    The statistics hash of a genomic score serializes the normalized
    ``table`` block with ``json.dumps``, so the order of its keys is part of
    the hash.  The model dumps the keys in the order that the config wrote
    them, as cerberus does.
    """

    _key_order: list[str] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def _remember_the_key_order(
        cls, data: Any, handler: ModelWrapValidatorHandler[KeyOrderedConfig],
    ) -> KeyOrderedConfig:
        block = handler(data)
        if isinstance(data, dict):
            block._key_order = list(data)  # ruff: ignore[private-member-access]
        return block

    @model_serializer(mode="wrap")
    def _dump_in_the_key_order(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        ordered = {
            key: dumped[key] for key in self._key_order if key in dumped}
        ordered.update(dumped)
        return ordered


class ColumnAddress(KeyOrderedConfig):
    """The keys that address a column, by index or by name.

    ``index`` and ``name`` are the deprecated spellings of
    ``column_index`` and ``column_name``.
    """

    index: StrictInt = omittable()
    name: str = omittable()
    column_index: StrictInt = omittable()
    column_name: str = omittable()

    @model_validator(mode="before")
    @classmethod
    def _refuse_two_column_keys(cls, data: Any) -> Any:
        """Refuse an input that holds two or more of the column keys.

        The rule counts the keys that are present, not their values.
        """
        if not isinstance(data, dict):
            return data
        present = [key for key in _COLUMN_KEYS if key in data]
        if len(present) > 1:
            raise ValueError(
                f"the keys {', '.join(present)} exclude each other")
        return data


class GenomicScoreDefConfig(ColumnAddress):
    """An entry of the ``scores`` block of a genomic score config."""

    id: str
    type: str = omittable()
    desc: str = omittable()
    na_values: str | list[Any] = omittable()
    large_values_desc: str = omittable()
    small_values_desc: str = omittable()
    histogram: ScoreHistogramConfig = omittable()
    aggregator: AggregatorName = omittable()


class GenomicScoreTableConfig(KeyOrderedConfig, RequiredFilename):
    """The ``table`` block of a genomic score config."""

    index_filename: str = omittable()
    zero_based: bool = omittable()
    desc: str = omittable()
    format: str = omittable()
    header_mode: str = omittable()
    header: str | list[Any] = omittable()
    chrom: ColumnAddress = omittable()
    pos_begin: ColumnAddress = omittable()
    pos_end: ColumnAddress = omittable()
    chrom_mapping: ChromMapping = omittable()
    fetch_size: Annotated[StrictInt, Field(ge=1)] = omittable()
    buffer_fetch_size: Annotated[StrictInt, Field(ge=1)] = omittable()
    use_buffered_threshold: Annotated[StrictInt, Field(ge=0)] = omittable()


class GenomicScoreConfig(KeyOrderedConfig, BaseResourceConfig):
    """The resource config model of a position score and a fragment score."""

    table: GenomicScoreTableConfig
    scores: list[GenomicScoreDefConfig] = omittable()
    # A mapping accepts any key, as the annotation pipeline reads it.
    default_annotation: dict[Any, Any] | list[Any] = omittable()


class AlleleScoreTableConfig(GenomicScoreTableConfig):
    """The ``table`` block of an allele score config.

    It adds the column blocks ``reference``, ``alternative`` and
    ``variant`` to the ``table`` block of a genomic score.
    """

    reference: ColumnAddress = omittable()
    alternative: ColumnAddress = omittable()
    variant: ColumnAddress = omittable()


class AlleleScoreConfig(GenomicScoreConfig):
    """The resource config model of an allele score."""

    table: AlleleScoreTableConfig
    allele_score_mode: Literal["substitutions", "alleles"] = omittable()
    # The refusal names each valid value.  The values are the values of
    # `AlleleScore.Multiplicity`, which imports this module.
    allele_multiplicity: Literal["one", "many"] = omittable()
    merge_vcf_scores: bool = filled_default(default=False)
