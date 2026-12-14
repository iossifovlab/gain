"""Check a resource kind against literal expected resource configs.

Each table of a ``test_*_resource_config_model.py`` module states a resource
config and the normalized resource config that the kind returns for it, or
states that the kind refuses the config.  :func:`assert_normalizes_to` and
:func:`assert_refused` run the config through ``validate_and_normalize_schema``,
the production seam.

Until gain#2575 removes it, the cerberus schema of the kind is the oracle of
each literal: :func:`assert_normalizes_to` also checks that the schema
normalizes the config to the literal.
"""
from __future__ import annotations

import copy
from itertools import starmap
from typing import Any, cast

import pytest
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.resource_config_comparison import (
    normalize_by_schema,
)
from gain.genomic_resources.resource_config_model import ResourceConfigModel
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.resource_implementation import (
    ResourceConfigValidationMixin,
)
from pydantic import (
    ConfigDict,
    SerializerFunctionWrapHandler,
    model_serializer,
)


def same_values_and_types(first: Any, second: Any) -> bool:
    """Return whether two documents are equal, with the same types.

    ``==`` says that ``100`` equals ``100.0`` and ``True`` equals ``1``.  A
    normalized resource config that turns an int into a float is not the
    same document, so the comparison also checks the type of each value.
    """
    if type(first) is not type(second):
        return False
    if isinstance(first, dict):
        return first.keys() == second.keys() and all(
            same_values_and_types(value, second[key])
            for key, value in first.items())
    if isinstance(first, list | tuple):
        return len(first) == len(second) and all(
            starmap(same_values_and_types, zip(first, second, strict=True)))
    return bool(first == second)


def assert_normalizes_to(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    expected: dict[str, Any],
    resource: GenomicResource,
) -> None:
    """Assert that ``implementation`` normalizes ``config`` to ``expected``.

    The normalized resource config is a plain ``dict`` that equals
    ``expected``, with the same type for each value.
    """
    oracle = normalize_by_schema(implementation, config)
    assert same_values_and_types(oracle, expected), (oracle, expected)

    normalized = implementation.validate_and_normalize_schema(
        copy.deepcopy(config), resource)

    assert type(normalized) is dict
    assert normalized == expected
    # `==` hides an int that became a float, so compare the types too.
    assert same_values_and_types(normalized, expected), (normalized, expected)


def assert_refused(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    resource: GenomicResource,
) -> None:
    """Assert that ``implementation`` refuses ``config``.

    The refusal is a ``MalformedResourceError`` with the message prefix of
    ADR 0031, decision 4.
    """
    with pytest.raises(MalformedResourceError) as refusal:
        implementation.validate_and_normalize_schema(
            copy.deepcopy(config), resource)

    assert str(refusal.value).startswith(
        f"Invalid configuration: {resource.resource_id}")
    assert normalize_by_schema(implementation, config) is None


def _floats(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _floats(item) for key, item in value.items()}
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value


class ChainConfigWithFloats(ResourceConfigModel):
    """A model that accepts a config and turns each int into a float."""

    model_config = ConfigDict(strict=True, extra="allow")

    @model_serializer(mode="wrap")
    def _ints_to_floats(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        return cast("dict[str, Any]", _floats(dumped))
