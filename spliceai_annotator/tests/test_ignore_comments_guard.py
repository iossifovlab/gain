"""Gain has no type-checker ignore comments (ADR 0050, #2660).

The guard scans ``spliceai_annotator/``. The list next to this module names the
files that may still have an ignore form. The list can only get shorter.
"""
from pathlib import Path

from gain.testing.ignore_comments import IgnoreList, check_ignore_lists

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]

LISTS = [
    IgnoreList(Path(__file__).resolve().parent
               / "ignore_comments_spliceai_annotator.txt"),
]


def test_the_ignore_comments_agree_with_the_list() -> None:
    """The ignore forms of the tree agree with the list."""
    assert (PACKAGE_ROOT / "pyproject.toml").is_file()
    assert PACKAGE_ROOT.name == "spliceai_annotator"

    failures = check_ignore_lists(REPO_ROOT, [PACKAGE_ROOT], LISTS)

    assert not failures, "\n".join(failures)
