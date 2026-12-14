"""Find the type-checker ignore forms in a source tree.

Gain has no type-checker ignore comments (ADR 0050). The guard test of each
package calls :func:`check_ignore_lists` on its own tree. The function compares
the ignore forms that :func:`find_ignore_comments` finds with the list files
that name the files that may still have one.

The module imports only the standard library, so that the CI image of each
package can run it.
"""
import re
import tokenize
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_COMMENT_FORM = re.compile(
    r"#\s*(?:type\s*:\s*ignore\b|pyright\s*:|mypy\s*:)")

_DECORATOR_FORMS = (
    ("@", "no_type_check"),
    ("@", "typing", ".", "no_type_check"),
)

SKIPPED_DIRECTORIES = frozenset({
    ".venv", ".git", "node_modules", "__pycache__",
})

_SIGNIFICANT = (tokenize.OP, tokenize.NAME)


class IgnoreCommentScanError(Exception):
    """A file under the scanned root that ``tokenize`` cannot read."""


def _form_lines(tokens: list[tokenize.TokenInfo]) -> Iterator[int]:
    for token in tokens:
        if token.type == tokenize.COMMENT \
                and _COMMENT_FORM.search(token.string):
            yield token.start[0]
    code = [token for token in tokens if token.type in _SIGNIFICANT]
    for index, token in enumerate(code):
        for form in _DECORATOR_FORMS:
            window = code[index:index + len(form)]
            if tuple(t.string for t in window) == form:
                yield token.start[0]


def _raise_walk_error(err: OSError) -> None:
    raise IgnoreCommentScanError(
        f"{err.filename}: the scan cannot list the directory: {err}") from err


def _python_files(root: Path) -> Iterator[Path]:
    for directory, subdirectories, files in root.walk(
            on_error=_raise_walk_error):
        subdirectories[:] = [
            name for name in subdirectories if name not in SKIPPED_DIRECTORIES
        ]
        for name in files:
            if name.endswith(".py"):
                yield directory / name


def find_ignore_comments(root: Path) -> list[tuple[Path, int]]:
    """Return the file and the line of each ignore form under ``root``.

    The five ignore forms are a ``type: ignore`` comment, a ``pyright:
    ignore`` comment, a ``mypy:`` inline-config comment such as ``mypy:
    ignore-errors``, a ``pyright:`` file directive and the ``no_type_check``
    decorator. A comment form matches
    only right after a ``#``. The decorator matches only as ``@no_type_check``
    or ``@typing.no_type_check``. Text in a string never matches.

    Parameters
    ----------
    root
        The directory to scan. The scan reads each ``.py`` file under it and
        skips the directories in :data:`SKIPPED_DIRECTORIES`.

    Returns
    -------
    list[tuple[Path, int]]
        The sorted pairs of a file and a line number, each pair once. An
        empty list means that no file under ``root`` has an ignore form.

    Raises
    ------
    IgnoreCommentScanError
        When ``tokenize`` cannot read a file, or when the scan cannot list a
        directory. The message names the file or the directory.
    """
    found: set[tuple[Path, int]] = set()
    for path in _python_files(root):
        try:
            with tokenize.open(path) as source:
                tokens = list(tokenize.generate_tokens(source.readline))
        except (SyntaxError, UnicodeDecodeError, tokenize.TokenError) as err:
            raise IgnoreCommentScanError(
                f"{path}: tokenize cannot read the file: {err}") from err
        found.update((path, line) for line in _form_lines(tokens))
    return sorted(found)


ADR = "ADR 0050 (docs/adr/0050-gain-has-no-type-ignore-comments.md)"


@dataclass(frozen=True)
class IgnoreList:
    """A list file that names the files that may still have an ignore form.

    Each line of the file holds one path relative to the repo root. The list
    holds the files whose path starts with one of ``prefixes``. A list with no
    prefixes holds each file that no other list of the guard holds. A list
    file that does not exist counts as an empty list.
    """

    path: Path
    prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ListEntry:
    ignore_list: IgnoreList
    location: str


def _found_lines(
    repo_root: Path, scan_roots: Sequence[Path],
) -> dict[str, list[int]]:
    lines: dict[str, list[int]] = {}
    for scan_root in scan_roots:
        for path, line in find_ignore_comments(scan_root):
            relative = path.relative_to(repo_root).as_posix()
            lines.setdefault(relative, []).append(line)
    return lines


def _locations(relative: str, lines: list[int]) -> str:
    return ", ".join(f"{relative}:{line}" for line in lines)


def check_ignore_lists(
    repo_root: Path, scan_roots: Sequence[Path], lists: Sequence[IgnoreList],
) -> list[str]:
    """Return a failure message for each file that disagrees with ``lists``.

    A file fails when it has an ignore form and no list names it, when a list
    names it and it has no ignore form, when two lines name it, or when the
    list that names it is not the list of its path.

    Parameters
    ----------
    repo_root
        The root of the repo. The paths in the lists and in the messages are
        relative to it.
    scan_roots
        The directories that :func:`find_ignore_comments` scans.
    lists
        The list files of the guard.

    Returns
    -------
    list[str]
        One message for each failure. Each message names the file, the line
        and ADR 0050. An empty list means that the tree agrees with the lists.
    """
    found = _found_lines(repo_root, scan_roots)
    entries = _list_entries(repo_root, lists)
    failures = []
    for relative, lines in sorted(found.items()):
        failure = _listed_file_failure(
            _locations(relative, lines),
            entries.get(relative, []),
            _owning_list(relative, lists),
            repo_root)
        if failure is not None:
            failures.append(failure)
    for relative, places in sorted(entries.items()):
        if relative not in found:
            failures.extend(
                f"{place.location}: lists {relative}, but {relative} has "
                f"no ignore form. Remove the line, so that the list gets "
                f"shorter, see {ADR}."
                for place in places)
    return failures


def _listed_file_failure(
    locations: str,
    places: list[_ListEntry],
    owner: IgnoreList | None,
    repo_root: Path,
) -> str | None:
    if not places:
        return (
            f"{locations}: an ignore form in a file that no list names. "
            f"Remove the ignore form and fix the cause, see {ADR}.")
    owner_name = _list_name(repo_root, owner)
    if len(places) > 1:
        lines = ", ".join(place.location for place in places)
        return (
            f"{locations}: more than one line lists the file: {lines}. "
            f"Keep only the line in {owner_name}, see {ADR}.")
    if places[0].ignore_list != owner:
        return (
            f"{locations}: {places[0].location} lists the file, but the "
            f"file belongs in {owner_name}. Move the line, see {ADR}.")
    return None


def _owning_list(
    relative: str, lists: Sequence[IgnoreList],
) -> IgnoreList | None:
    for ignore_list in lists:
        if relative.startswith(ignore_list.prefixes):
            return ignore_list
    for ignore_list in lists:
        if not ignore_list.prefixes:
            return ignore_list
    return None


def _list_name(repo_root: Path, ignore_list: IgnoreList | None) -> str:
    if ignore_list is None:
        return "no list of this guard"
    return ignore_list.path.relative_to(repo_root).as_posix()


def _list_entries(
    repo_root: Path, lists: Sequence[IgnoreList],
) -> dict[str, list[_ListEntry]]:
    entries: dict[str, list[_ListEntry]] = {}
    for ignore_list in lists:
        if not ignore_list.path.exists():
            continue
        list_name = _list_name(repo_root, ignore_list)
        text = ignore_list.path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            if line.strip():
                entries.setdefault(line.strip(), []).append(
                    _ListEntry(ignore_list, f"{list_name}:{number}"))
    return entries
