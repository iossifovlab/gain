"""The harness compares the types of the values on the two paths."""
from __future__ import annotations

from typing import Any, cast

import pytest
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_model import ResourceConfigModel
from gain.genomic_resources.testing import build_inmemory_test_repository
from pydantic import (
    ConfigDict,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from .resource_config_harness import assert_both_paths_agree


def _floats(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _floats(item) for key, item in value.items()}
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value


class _ChainConfigWithFloats(ResourceConfigModel):
    """A model that accepts a config and turns each int into a float."""

    model_config = ConfigDict(strict=True, extra="allow")

    @model_serializer(mode="wrap")
    def _ints_to_floats(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        return cast("dict[str, Any]", _floats(dumped))


def test_the_harness_reports_a_value_that_changed_its_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource: GenomicResource = build_inmemory_test_repository({
        "chain": {
            GR_CONF_FILE_NAME: "type: liftover_chain\nfilename: c.gz\n",
        },
    }).get_resource("chain")
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", _ChainConfigWithFloats)
    config = {
        "type": "liftover_chain",
        "filename": "chain.gz",
        "meta": {"labels": {"bins": 100}},
    }

    with pytest.raises(AssertionError):
        assert_both_paths_agree(LiftoverChain, config, resource)
