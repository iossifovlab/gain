"""The harness compares the types of the values with the expected config."""
from __future__ import annotations

import pytest
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import (
    ChainConfigWithFloats,
    assert_normalizes_to,
    assert_refused,
)


@pytest.fixture
def a_chain_resource() -> GenomicResource:
    return build_inmemory_test_repository({
        "chain": {
            GR_CONF_FILE_NAME: "type: liftover_chain\nfilename: c.gz\n",
        },
    }).get_resource("chain")


def test_the_harness_reports_a_value_that_changed_its_type(
    monkeypatch: pytest.MonkeyPatch,
    a_chain_resource: GenomicResource,
) -> None:
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", ChainConfigWithFloats)
    config = {
        "type": "liftover_chain",
        "filename": "chain.gz",
        "meta": {"labels": {"bins": 100}},
    }

    with pytest.raises(AssertionError):
        assert_normalizes_to(LiftoverChain, config, {
            "type": "liftover_chain",
            "filename": "chain.gz",
            "meta": {"labels": {"bins": 100}},
        }, a_chain_resource)


def test_the_harness_accepts_the_expected_config(
    a_chain_resource: GenomicResource,
) -> None:
    config = {
        "type": "liftover_chain",
        "filename": "chain.gz",
        "meta": {"labels": {"bins": 100}},
    }

    assert_normalizes_to(LiftoverChain, config, {
        "type": "liftover_chain",
        "filename": "chain.gz",
        "meta": {"labels": {"bins": 100}},
    }, a_chain_resource)


def test_the_harness_reports_a_config_that_the_model_accepts(
    a_chain_resource: GenomicResource,
) -> None:
    config = {"type": "liftover_chain", "filename": "chain.gz"}

    with pytest.raises(pytest.fail.Exception):
        assert_refused(LiftoverChain, config, a_chain_resource)
