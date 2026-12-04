"""The names that left ``repository`` import from their new modules only.

The ID validation, the manifest model and the search helpers moved to
sibling modules (gain#2266). The old path served them with a
``DeprecationWarning`` for the release ``2026.11.2`` and then lost the
alias (gain#2395). ``repository`` still imports some of the moved names
for its own code. These kept names read from it with no warning, and the
fence keeps gain code from importing them from there again.
"""
import ast
import importlib
import pathlib
import warnings

import gain
import pytest
from gain.genomic_resources import repository

IDS = "gain.genomic_resources.repository_ids"
MANIFEST = "gain.genomic_resources.repository_manifest"
SEARCH = "gain.genomic_resources.repository_search"

#: Every name that moved out of ``repository``, with its new module.
MOVED = {
    **dict.fromkeys((
        "GR_CONF_FILE_NAME",
        "GR_CONTENTS_FILE_NAME",
        "GR_ENCODING",
        "GR_GENERATED_INFO_PAGES",
        "GR_INDEX_FILE_NAME",
        "GR_INDEX_NON_LABEL_COLUMNS",
        "GR_INDEX_RESOURCE_FIELDS",
        "GR_INDEX_SCORE_FIELDS",
        "GR_LEGACY_CONTENTS_FILE_NAME",
        "GR_MANIFEST_FILE_NAME",
        "GR_SQLITE_META_FILE_NAME",
        "GR_STATISTICS_FOLDER_NAME",
        "GR_STATISTICS_INDEX_FILE_NAME",
        "INDEX_COLUMN_PATTERN",
        "INDEX_COLUMN_RE",
        "RESOURCE_ID_CHARACTER_CLASS",
        "VERSION_CONSTRAINT_RE",
        "is_generated_info_page",
        "is_gr_id_token",
        "is_safe_repo_id",
        "is_version_constraint_satisfied",
        "malformed_resource_id_reason",
        "parse_gr_id_version_token",
        "parse_resource_id_version",
        "uncontained_resource_file_name_reason",
        "uncontained_resource_id_reason",
        "validate_resource_file_name",
        "validate_resource_id",
        "version_tuple_to_string",
        "version_tuple_to_suffix",
    ), IDS),
    **dict.fromkeys((
        "Manifest",
        "ManifestEntry",
        "ManifestUpdate",
        "ResourceFileState",
        "ResourceScan",
        "Unread",
        "UnreadableResourceFilesError",
    ), MANIFEST),
    **dict.fromkeys((
        "SearchIndexUnavailableError",
        "SearchTermError",
        "drain_search",
    ), SEARCH),
}

#: The moved names that ``repository`` still imports for its own code.
KEPT = {
    "GR_CONF_FILE_NAME",
    "GR_INDEX_FILE_NAME",
    "GR_MANIFEST_FILE_NAME",
    "Manifest",
    "ManifestEntry",
    "ManifestUpdate",
    "ResourceFileState",
    "ResourceScan",
    "SearchIndexUnavailableError",
    "Unread",
    "UnreadableResourceFilesError",
    "is_generated_info_page",
    "is_version_constraint_satisfied",
    "parse_resource_id_version",
    "uncontained_resource_file_name_reason",
    "validate_resource_file_name",
    "validate_resource_id",
    "version_tuple_to_string",
    "version_tuple_to_suffix",
}


def from_import(module: str, name: str) -> None:
    """Run ``from <module> import <name>``, the statement a caller writes."""
    # exec runs the real statement: getattr raises AttributeError, not the
    # ImportError of ``from``. The module and the name are test constants.
    # pylint: disable-next=exec-used
    exec(f"from {module} import {name}", {})  # ruff: ignore[exec-builtin]


@pytest.mark.parametrize("name", sorted(set(MOVED) - KEPT))
def test_a_moved_name_does_not_import_from_the_old_module(name: str) -> None:
    with pytest.raises(ImportError):
        from_import(repository.__name__, name)


@pytest.mark.parametrize("name", sorted(KEPT))
def test_a_kept_name_reads_from_the_old_module_without_a_warning(
    name: str,
) -> None:
    moved = getattr(importlib.import_module(MOVED[name]), name)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        kept = getattr(repository, name)

    assert kept is moved


@pytest.mark.parametrize(("name", "new_module"), sorted(MOVED.items()))
def test_a_moved_name_imports_from_its_new_module(
    name: str, new_module: str,
) -> None:
    from_import(new_module, name)


def test_a_name_that_stayed_does_not_warn() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        resource_class = repository.GenomicResource

    assert resource_class.__module__ == repository.__name__


def test_an_unknown_name_raises_attribute_error() -> None:
    with pytest.raises(AttributeError):
        _ = repository.no_such_name  # type: ignore[attr-defined]


def moved_name_imports(root: pathlib.Path, package: str) -> list[str]:
    """List each import of a moved name from the old module under ``root``.

    ``package`` is the dotted name of ``root``. A relative import resolves
    against the package of its file. Each entry is ``<file>: <name>``.
    """
    offenders: list[str] = []
    for py in sorted(root.rglob("*.py")):
        rel = py.relative_to(root)
        own_package = [package, *rel.with_suffix("").parts][:-1]
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = node.module or ""
            if node.level:
                base = own_package[:len(own_package) - node.level + 1]
                module = ".".join([*base, module])
            if module != repository.__name__:
                continue
            offenders.extend(
                f"{rel.as_posix()}: {alias.name}"
                for alias in node.names if alias.name in MOVED)
    return offenders


def test_the_fence_finds_absolute_and_relative_imports(
    tmp_path: pathlib.Path,
) -> None:
    pkg = tmp_path / "gain" / "genomic_resources"
    pkg.mkdir(parents=True)
    (pkg / "absolute.py").write_text(
        "from gain.genomic_resources.repository import Manifest\n")
    (pkg / "relative.py").write_text(
        "from .repository import GR_CONF_FILE_NAME, GenomicResource\n")
    (pkg / "new_path.py").write_text(
        "from .repository_ids import GR_CONF_FILE_NAME\n")

    offenders = moved_name_imports(tmp_path / "gain", "gain")

    assert offenders == [
        "genomic_resources/absolute.py: Manifest",
        "genomic_resources/relative.py: GR_CONF_FILE_NAME",
    ]


def test_nothing_in_gain_imports_a_moved_name_from_the_old_module() -> None:
    gain_pkg = pathlib.Path(gain.__file__).parent
    assert (gain_pkg / "genomic_resources" / "repository.py").exists()

    offenders = moved_name_imports(gain_pkg, "gain")

    assert offenders == [], (
        f"import these names from their new modules: {offenders}")
