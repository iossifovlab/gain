"""Gain has no type-checker ignore comments (ADR 0050, #2660).

The guard scans ``core/`` and the repo-root ``scripts/`` and fails on each
ignore form.
"""
from pathlib import Path

from gain.testing.ignore_comments import check_ignore_comments

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"

SCAN_ROOTS = (PACKAGE_ROOT, SCRIPTS)


def test_the_guard_scans_core_and_the_scripts_directory() -> None:
    """The guard scans ``core/`` and the repo-root ``scripts/``."""
    assert SCAN_ROOTS == (REPO_ROOT / "core", REPO_ROOT / "scripts")


def test_the_tree_has_no_ignore_comments() -> None:
    """No file of ``core/`` or ``scripts/`` has an ignore form."""
    assert (PACKAGE_ROOT / "pyproject.toml").is_file()
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert SCRIPTS.is_dir()

    failures = check_ignore_comments(REPO_ROOT, SCAN_ROOTS)

    assert not failures, "\n".join(failures)
