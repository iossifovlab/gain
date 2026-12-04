"""The resource config models that gene scores and genomic scores share.

The ``histogram`` block of a score definition is a union of three models,
picked by its ``type``: :class:`NumberScoreHistogramConfig`,
:class:`CategoricalScoreHistogramConfig` and
:class:`NullScoreHistogramConfig`.  Each model holds only the keys of its
type, so a key under a type that does not have it is refused.  The models
state the rules of ``ScoreResource.histogram_schema()`` (ADR 0046).

Two number types apply in the models:

- An integer field is ``StrictInt``, which refuses a bool.
- A number field is :data:`ConfigNumber`, an int or a float.  It refuses a
  bool and keeps the type of the value.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StrictFloat, StrictInt

from gain.genomic_resources.resource_config_model import (
    ResourceConfigModel,
    omittable,
)

#: A number field of a resource config: an int or a float, never a bool.
ConfigNumber = StrictInt | StrictFloat


class ViewRange(ResourceConfigModel):
    """The ``view_range`` block of a number histogram."""

    min: ConfigNumber = omittable()
    max: ConfigNumber = omittable()


class _ScoreHistogramConfig(ResourceConfigModel):
    """The key that each type of score histogram has."""

    plot_function: str = omittable()


class NumberScoreHistogramConfig(_ScoreHistogramConfig):
    """The ``histogram`` block of a score, with ``type: number``."""

    type: Literal["number"]
    number_of_bins: ConfigNumber = omittable()
    view_range: ViewRange = omittable()
    x_log_scale: bool = omittable()
    y_log_scale: bool = omittable()
    x_min_log: ConfigNumber = omittable()


class CategoricalScoreHistogramConfig(_ScoreHistogramConfig):
    """The ``histogram`` block of a score, with ``type: categorical``."""

    type: Literal["categorical"]
    y_log_scale: bool = omittable()
    x_min_log: ConfigNumber = omittable()
    label_rotation: StrictInt = omittable()
    value_order: list[str | StrictInt] = omittable()
    displayed_values_count: StrictInt = omittable()
    displayed_values_percent: ConfigNumber = omittable()


class NullScoreHistogramConfig(_ScoreHistogramConfig):
    """The ``histogram`` block of a score, with ``type: null``."""

    type: Literal["null"]
    reason: str = omittable()


#: The ``histogram`` block of a score definition, picked by its ``type``.
ScoreHistogramConfig = Annotated[
    NumberScoreHistogramConfig
    | CategoricalScoreHistogramConfig
    | NullScoreHistogramConfig,
    Field(discriminator="type"),
]
