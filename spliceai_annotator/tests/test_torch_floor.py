# pylint: disable=C0114,C0116
"""The ``torch`` extra can load the committed ``.pt`` models (ADR 0047).

``torch.export.save`` writes the version of torch that exported a model
into the archive. An older torch may not read the newer archive format.
The floor of the ``torch`` extra, and of the conda environment that
``scripts/conda_env.py`` renders from it, must not be lower than that
version.
"""
import json
import pathlib
import re
import tomllib
import zipfile

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

PLUGIN_DIR = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = PLUGIN_DIR / "spliceai_annotator" / "models"
PT_FILES = sorted(MODELS_DIR.glob("spliceai*.pt"))


def _exporting_version(pt_file: pathlib.Path) -> Version:
    with zipfile.ZipFile(pt_file) as archive:
        model = json.loads(archive.read("archive/models/model.json"))
    return Version(Version(model["torch_version"]).base_version)


def _floor(specifier: str) -> Version:
    floors = [
        Version(spec.version)
        for spec in Requirement(specifier).specifier
        if spec.operator == ">="
    ]
    assert len(floors) == 1, specifier
    return floors[0]


def _torch_extra() -> str:
    with (PLUGIN_DIR / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]
    (torch,) = project["optional-dependencies"]["torch"]
    return str(torch)


def test_the_five_models_are_committed() -> None:
    assert len(PT_FILES) == 5


@pytest.mark.parametrize(
    "pt_file", PT_FILES, ids=[pt.name for pt in PT_FILES])
def test_the_torch_extra_floor_is_the_exporting_version(
    pt_file: pathlib.Path,
) -> None:
    assert _floor(_torch_extra()) >= _exporting_version(pt_file)


def test_the_conda_environment_carries_the_floor_of_the_extra() -> None:
    text = (PLUGIN_DIR / "spliceai-environment.yml").read_text()

    match = re.search(r"^\s*- pytorch(\S*)$", text, re.MULTILINE)
    assert match is not None
    assert _floor(f"torch{match.group(1)}") == _floor(_torch_extra())
