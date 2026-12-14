"""Gain has no type-checker ignore comments (ADR 0050, #2660).

The guard scans ``core/`` and the repo-root ``scripts/``. The lists next to
this module name the files that may still have an ignore form, one list for
each later slice of epic #2659. The lists can only get shorter.
"""
from pathlib import Path

from gain.testing.ignore_comments import IgnoreList, check_ignore_lists

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"

LISTS = [
    IgnoreList(TESTS_DIR / "ignore_comments_gain.txt",
               prefixes=("core/gain/",)),
    IgnoreList(TESTS_DIR / "ignore_comments_tests_small_annotation.txt",
               prefixes=("core/tests/small/annotation/",)),
    IgnoreList(
        TESTS_DIR / "ignore_comments_tests_small_genomic_resources.txt",
        prefixes=("core/tests/small/genomic_resources/",)),
    IgnoreList(TESTS_DIR / "ignore_comments_tests_integration.txt",
               prefixes=("core/tests/integration/",)),
    IgnoreList(TESTS_DIR / "ignore_comments_other.txt"),
]

SCAN_ROOTS = (PACKAGE_ROOT, SCRIPTS)


def test_the_guard_scans_core_and_the_scripts_directory() -> None:
    """The guard scans ``core/`` and the repo-root ``scripts/``."""
    assert SCAN_ROOTS == (REPO_ROOT / "core", REPO_ROOT / "scripts")


def test_the_ignore_comments_agree_with_the_lists() -> None:
    """The ignore forms of the tree agree with the lists."""
    assert (PACKAGE_ROOT / "pyproject.toml").is_file()
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert SCRIPTS.is_dir()

    failures = check_ignore_lists(REPO_ROOT, SCAN_ROOTS, LISTS)

    assert not failures, "\n".join(failures)
