"""The harness compares the types of the values on the two paths."""
from __future__ import annotations

import pytest
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_inmemory_test_repository

from .resource_config_harness import (
    ChainConfigWithFloats,
    assert_both_paths_agree,
)


def test_the_harness_reports_a_value_that_changed_its_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource: GenomicResource = build_inmemory_test_repository({
        "chain": {
            GR_CONF_FILE_NAME: "type: liftover_chain\nfilename: c.gz\n",
        },
    }).get_resource("chain")
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", ChainConfigWithFloats)
    config = {
        "type": "liftover_chain",
        "filename": "chain.gz",
        "meta": {"labels": {"bins": 100}},
    }

    with pytest.raises(AssertionError):
        assert_both_paths_agree(LiftoverChain, config, resource)
