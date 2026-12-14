"""A class that declares a resource config model needs no ``get_schema()``.

The gpf enrichment backgrounds have the shape of ``ModelOnlyBackground``
below once they drop their cerberus schemas (iossifovlab/gpf#1632).  mypy
checks the construction of the class, so the mixin must not declare
``get_schema()`` abstract (gain#2657).
"""
from __future__ import annotations

import abc
from typing import ClassVar

import pytest
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_model import (
    BaseResourceConfig,
    RequiredFilename,
)
from gain.genomic_resources.resource_implementation import (
    CONFIG_VALIDATOR_CACHE,
    ResourceConfigValidationMixin,
)
from gain.genomic_resources.testing import build_inmemory_test_repository
from pydantic import BaseModel


class _BackgroundConfig(BaseResourceConfig, RequiredFilename):
    """The resource config model of the background below."""


class _BaseBackground(abc.ABC):
    """An abstract base with one abstract method, as the gpf backgrounds."""

    @abc.abstractmethod
    def name(self) -> str:
        """Return the name of the background."""


class ModelOnlyBackground(_BaseBackground, ResourceConfigValidationMixin):
    """A model and no ``get_schema()``."""

    resource_config_model: ClassVar[type[BaseModel] | None] = (
        _BackgroundConfig)

    def __init__(self, resource: GenomicResource) -> None:
        self.config = self.validate_and_normalize_schema(
            resource.get_config(), resource)

    def name(self) -> str:
        return "model-only"


class NoModelNoSchema(ResourceConfigValidationMixin):
    """Neither a model nor a ``get_schema()``."""


@pytest.fixture(autouse=True)
def _forget_memoized_documents() -> None:
    CONFIG_VALIDATOR_CACHE.clear()


def _a_resource() -> GenomicResource:
    return build_inmemory_test_repository({
        "background": {
            GR_CONF_FILE_NAME: "type: x\nfilename: a.txt\n",
            "a.txt": "",
        },
    }).get_resource("background")


def test_a_class_with_a_model_and_no_get_schema_validates() -> None:
    resource = _a_resource()

    background = ModelOnlyBackground(resource)

    assert background.config == {"type": "x", "filename": "a.txt"}


def test_a_class_with_no_model_and_no_get_schema_refuses() -> None:
    resource = _a_resource()

    with pytest.raises(TypeError, match="resource_config_model"):
        NoModelNoSchema.validate_and_normalize_schema(
            resource.get_config(), resource)
