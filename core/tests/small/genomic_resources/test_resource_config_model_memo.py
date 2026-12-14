"""The memo of gain#1059 answers a liftover chain.

``LiftoverChain`` validates its resource config with a resource config model
(gain#2569).  These tests count the calls of the model validation.  A memo
hit is a deep copy, so an edit of a nested value of a hit leaves the memo
unchanged.  The
other claims of the memo are in ``test_resource_config_validator_cache.py``.
"""
from __future__ import annotations

import copy
import pathlib
from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
import pytest_mock
from gain.genomic_resources.liftover_chain import (
    LiftoverChain,
    LiftoverChainConfig,
)
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.resource_implementation import (
    CONFIG_VALIDATOR_CACHE,
)
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)


@pytest.fixture(autouse=True)
def _forget_memoized_documents() -> Generator[None, None, None]:
    """Start and end each test with an empty memo."""
    CONFIG_VALIDATOR_CACHE.clear()
    yield
    CONFIG_VALIDATOR_CACHE.clear()


@pytest.fixture
def model_validations(mocker: pytest_mock.MockerFixture) -> MagicMock:
    """Count the calls of the model validation of a liftover chain."""
    return mocker.patch.object(
        LiftoverChainConfig, "model_validate",
        wraps=LiftoverChainConfig.model_validate)


@pytest.fixture
def a_chain(tmp_path: pathlib.Path) -> GenomicResource:
    """Return a liftover chain that nothing has validated yet."""
    return (
        a_liftover_chain()
        .with_chrom_prefix(variant_coordinates={"del_prefix": "chr"})
        .with_labels(source_genome="hg19")
        .build_resource(tmp_path)
    )


def test_one_config_object_is_validated_one_time(
    model_validations: MagicMock,
    a_chain: GenomicResource,
) -> None:
    first = LiftoverChain(a_chain)
    second = LiftoverChain(a_chain)

    assert first.config == second.config
    assert model_validations.call_count == 1


def test_each_construction_gets_a_detached_copy(
    model_validations: MagicMock,
    a_chain: GenomicResource,
) -> None:
    first = LiftoverChain(a_chain)
    first.config["chrom_prefix"]["variant_coordinates"]["del_prefix"] = "x"
    first.config["meta"]["labels"]["source_genome"] = "clobbered"

    second = LiftoverChain(a_chain)

    assert model_validations.call_count == 1
    assert second.config is not first.config
    assert second.config["chrom_prefix"]["variant_coordinates"] == {
        "del_prefix": "chr"}
    assert second.config["meta"]["labels"] == {"source_genome": "hg19"}
    assert a_chain.get_config()["meta"]["labels"] == {
        "source_genome": "hg19"}


def test_an_edit_of_a_memo_hit_leaves_the_memo_unchanged(
    model_validations: MagicMock,
    a_chain: GenomicResource,
) -> None:
    LiftoverChain(a_chain)
    hit = LiftoverChain(a_chain)
    hit.config["chrom_prefix"]["variant_coordinates"]["del_prefix"] = "x"
    hit.config["meta"]["labels"]["source_genome"] = "clobbered"

    third = LiftoverChain(a_chain)

    assert model_validations.call_count == 1
    assert third.config["chrom_prefix"]["variant_coordinates"] == {
        "del_prefix": "chr"}
    assert third.config["meta"]["labels"] == {"source_genome": "hg19"}


def test_a_second_equal_config_object_is_validated_again(
    model_validations: MagicMock,
    a_chain: GenomicResource,
) -> None:
    config = a_chain.get_config()

    first = LiftoverChain.validate_and_normalize_schema(
        copy.deepcopy(config), a_chain)
    second = LiftoverChain.validate_and_normalize_schema(
        copy.deepcopy(config), a_chain)

    assert first == second
    assert model_validations.call_count == 2


def test_an_invalid_config_is_refused_on_each_offer(
    model_validations: MagicMock,
    a_chain: GenomicResource,
) -> None:
    config = {**a_chain.get_config(), "unknown": 1}

    for _ in range(2):
        with pytest.raises(
                MalformedResourceError, match="Invalid configuration"):
            LiftoverChain.validate_and_normalize_schema(config, a_chain)

    assert model_validations.call_count == 2
