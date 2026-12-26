"""The liftover chain examples of the page ``grr`` are valid resources.

The tests read the YAML examples of the section "Liftover chains" of
``docs/source/grr.rst``. They build the resource of each example with a
small data file and lift one position with it.
"""
import pathlib
import re
import textwrap
from typing import Any

import pytest
import yaml
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.repository import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import build_filesystem_test_repository
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)

PAGE = pathlib.Path(__file__).parents[4] / "docs" / "source" / "grr.rst"

_SECTION_RE = re.compile(
    r"^Liftover chains\n\^+\n(.*?)^[^\n]+\n\^+\n", re.DOTALL | re.MULTILINE)
_YAML_BLOCK_RE = re.compile(
    r"^\.\. code-block:: yaml\n\n((?:    [^\n]*\n|\n)+)", re.MULTILINE)


def _page_examples() -> list[str]:
    section = _SECTION_RE.search(PAGE.read_text(encoding="utf-8"))
    assert section is not None
    return [
        textwrap.dedent(block)
        for block in _YAML_BLOCK_RE.findall(section.group(1))]


def _config(example: str) -> dict[str, Any]:
    config = yaml.safe_load(example)
    assert isinstance(config, dict)
    return config


def _write_data_file(directory: pathlib.Path, filename: str) -> None:
    """Write the default chain of the builder under the name."""
    builder = a_liftover_chain()
    if filename.endswith(".parquet"):
        builder = builder.as_parquet()
    scratch = directory / "scratch"
    builder.realize_into(scratch)
    [data_file] = [
        path for path in scratch.iterdir() if path.name != GR_CONF_FILE_NAME]
    data_file.rename(directory / "grr" / "example" / filename)


def test_the_page_has_an_example_with_a_format_and_one_without() -> None:
    configs = [_config(example) for example in _page_examples()]

    assert {config["type"] for config in configs} == {"liftover_chain"}
    assert {config.get("format") for config in configs} == {None, "parquet"}


@pytest.mark.parametrize(
    "index", range(len(_page_examples()) if PAGE.exists() else 1))
def test_a_page_example_builds_a_chain_that_lifts(
    tmp_path: pathlib.Path, index: int,
) -> None:
    """Each example builds with a data file of its name, and it lifts."""
    example = _page_examples()[index]
    config = _config(example)
    resource_dir = tmp_path / "grr" / "example"
    resource_dir.mkdir(parents=True)
    (resource_dir / GR_CONF_FILE_NAME).write_text(example)
    _write_data_file(tmp_path, config["filename"])
    repo = build_filesystem_test_repository(tmp_path / "grr")

    chain = build_liftover_chain_from_resource(
        repo.get_resource("example")).open()

    assert chain.format == (
        "parquet" if config["filename"].endswith(".parquet") else "chain")
    target_chrom = "1" if "chrom_prefix" in config else "chr1"
    assert chain.convert_coordinate("chr1", 5) == (target_chrom, 15, "+", 1000)
