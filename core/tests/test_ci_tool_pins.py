"""The two core CI Dockerfiles pin the same CI tools (gain#2391).

``core/Dockerfile`` and ``core/Dockerfile.conda`` both install crapper
and mutator. Each file pins the two tools with the defaults of
``ARG CRAPPER_REV`` and ``ARG MUTATOR_REV``. The guard below fails when
the defaults of the two files differ, so a bump of one file fails CI
until the other file follows.
"""
import pathlib
import re

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
DOCKERFILES = [CORE / "Dockerfile", CORE / "Dockerfile.conda"]
PINNED_ARGS = ["CRAPPER_REV", "MUTATOR_REV"]


def arg_defaults(dockerfile: str, name: str) -> list[str]:
    """Return the default values of each ``ARG <name>=`` line."""
    pattern = re.compile(
        rf"^\s*ARG\s+{re.escape(name)}=(\S+)\s*$", re.MULTILINE)
    return pattern.findall(dockerfile)


def test_arg_defaults_reads_the_default_value() -> None:
    dockerfile = "FROM x\nARG CRAPPER_REV=abc123\nRUN true\n"

    assert arg_defaults(dockerfile, "CRAPPER_REV") == ["abc123"]


@pytest.mark.parametrize("name", PINNED_ARGS)
def test_the_core_dockerfiles_pin_the_same_revision(name: str) -> None:
    """Each core Dockerfile has one default for ``name``, the same one."""
    defaults = {
        path.name: arg_defaults(path.read_text(encoding="utf-8"), name)
        for path in DOCKERFILES
    }

    assert all(len(found) == 1 for found in defaults.values()), defaults
    assert len({found[0] for found in defaults.values()}) == 1, defaults
