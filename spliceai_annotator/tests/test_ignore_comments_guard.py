"""Gain has no type-checker ignore comments (ADR 0050, #2660).

The guard scans ``spliceai_annotator/`` and fails on each ignore form.
"""
from pathlib import Path

from gain.testing.ignore_comments import check_ignore_comments

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_tree_has_no_ignore_comments() -> None:
    """No file of the package has an ignore form."""
    assert (PACKAGE_ROOT / "pyproject.toml").is_file()
    assert PACKAGE_ROOT.name == "spliceai_annotator"

    failures = check_ignore_comments(REPO_ROOT, [PACKAGE_ROOT])

    assert not failures, "\n".join(failures)
