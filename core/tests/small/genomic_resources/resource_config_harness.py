"""Compare the cerberus path and the model path of one resource kind.

The port of epic gain#893 moves each resource kind from a cerberus schema to
a pydantic resource config model, one kind at a time.  The cerberus schema of
a ported kind stays in the code as the oracle until gain#2575, and each slice
proves its model against it on a table of configs with
:func:`assert_both_paths_agree`.
"""
from __future__ import annotations

import copy
from typing import Any, cast

import pytest
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.resource_config_comparison import (
    normalize_by_schema,
    same_document,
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


def assert_both_paths_agree(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
    resource: GenomicResource,
) -> None:
    """Assert that the two paths accept or refuse ``config`` alike.

    The cerberus path is the schema of ``implementation``, run directly.  The
    model path is ``validate_and_normalize_schema``, the production seam.  A
    config that both accept normalizes to equal documents, with the same
    type for each value.  A config that both refuse raises
    ``MalformedResourceError`` on the model path, with the
    message prefix of ADR 0031, decision 4.
    """
    expected = normalize_by_schema(implementation, config)

    if expected is None:
        with pytest.raises(MalformedResourceError) as refusal:
            implementation.validate_and_normalize_schema(
                copy.deepcopy(config), resource)
        assert str(refusal.value).startswith(
            f"Invalid configuration: {resource.resource_id}")
        return

    normalized = implementation.validate_and_normalize_schema(
        copy.deepcopy(config), resource)
    assert type(normalized) is dict
    assert normalized == expected
    # `==` hides an int that became a float, so compare the types too.
    assert same_document(normalized, expected), (normalized, expected)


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
