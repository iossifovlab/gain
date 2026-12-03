# pylint: disable=W0621,C0116
"""``scripts/compare_resource_config_validation.py`` compares the two paths.

The script validates each resource config of a ported kind with its cerberus
schema and with its resource config model, prints each difference and a
count, and exits 0 only when the count is 0 (gain#2569).
"""
import importlib.util
import io
import pathlib
import re
import sys
from types import ModuleType
from typing import Any

import pytest
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.resource_config_comparison import (
    compare_resource_config,
)
from gain.genomic_resources.resource_config_model import ResourceConfigModel
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)
from pydantic import (
    ConfigDict,
    SerializerFunctionWrapHandler,
    model_serializer,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "compare_resource_config_validation.py"


@pytest.fixture(scope="module")
def compare_script() -> ModuleType:
    if not SCRIPT.exists():
        pytest.fail(f"{SCRIPT} is missing")
    spec = importlib.util.spec_from_file_location(
        "compare_resource_config_validation", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def a_grr_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """Return a GRR with one valid chain and one invalid chain."""
    grr_dir = tmp_path / "grr"
    a_grr() \
        .with_resource("valid_chain", a_liftover_chain()) \
        .with_resource(
            "invalid_chain", a_liftover_chain().with_raw_labels("x")) \
        .build_repo(grr_dir)
    return grr_dir


def _count(output: str) -> int:
    match = re.search(r"^differences: (\d+)$", output, re.MULTILINE)
    assert match is not None, output
    return int(match.group(1))


def test_the_script_counts_no_difference_when_the_paths_agree(
    compare_script: ModuleType,
    a_grr_dir: pathlib.Path,
) -> None:
    out = io.StringIO()

    exit_code = compare_script.main([str(a_grr_dir)], out=out)

    assert _count(out.getvalue()) == 0
    assert "compared 2 resource configs" in out.getvalue()
    assert exit_code == 0


class _LaxChainConfig(ResourceConfigModel):
    """A model that accepts any config, as a broken port would."""

    model_config = ConfigDict(strict=False, extra="allow")


def test_the_script_counts_a_difference_and_fails(
    compare_script: ModuleType,
    a_grr_dir: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", _LaxChainConfig)
    out = io.StringIO()

    exit_code = compare_script.main([str(a_grr_dir)], out=out)

    assert _count(out.getvalue()) >= 1
    assert "invalid_chain" in out.getvalue()
    assert exit_code != 0


class _StrictChainConfig(ResourceConfigModel):
    """A model that refuses each config, as a too strict port would."""

    never: str


class _ChainConfigWithoutMeta(ResourceConfigModel):
    """A model that accepts a config and drops its ``meta``."""

    model_config = ConfigDict(strict=True, extra="allow")

    @model_serializer(mode="wrap")
    def _drop_meta(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        dumped.pop("meta", None)
        return dumped


_A_CHAIN_CONFIG = {
    "type": "liftover_chain",
    "filename": "chain.gz",
    "meta": {"labels": {"source_genome": "hg19"}},
}


def test_a_model_that_refuses_a_valid_config_is_a_difference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", _StrictChainConfig)

    difference = compare_resource_config(LiftoverChain, _A_CHAIN_CONFIG)

    assert difference == (
        "the schema accepts the config and the model refuses it")


def test_a_model_that_changes_the_normalized_config_is_a_difference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        LiftoverChain, "resource_config_model", _ChainConfigWithoutMeta)

    difference = compare_resource_config(LiftoverChain, _A_CHAIN_CONFIG)

    assert difference is not None
    assert difference.startswith("the normalized configs differ")
