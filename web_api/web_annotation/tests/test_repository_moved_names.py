# pylint: disable=C0116
"""No ``web_api`` module imports a name that left ``repository``.

The names that moved out of ``gain.genomic_resources.repository``
(gain#2266) import from their new modules only (gain#2395). Some of them
still read from the old module, because it imports them for its own code.
This fence lives in ``web_api`` because the ``core`` CI image does not
hold the ``web_api`` tree.
"""
import ast
import importlib
import pathlib
import warnings

import pytest
from gain.genomic_resources import repository

#: The ``web_api`` project root: this file is ``web_annotation/tests/``.
WEB_API_SRC = pathlib.Path(__file__).resolve().parents[2]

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


def test_no_web_api_module_imports_a_moved_name_from_the_old_module(
) -> None:
    views = WEB_API_SRC / "web_annotation" / "resources" / "views.py"
    assert views.exists()
    offenders: list[str] = []
    for py in sorted(WEB_API_SRC.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        offenders.extend(
            f"{py.relative_to(WEB_API_SRC).as_posix()}: {alias.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == repository.__name__
            for alias in node.names
            if alias.name in MOVED)

    assert not offenders, (
        f"import these names from their new modules: {offenders}")
