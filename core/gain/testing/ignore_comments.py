"""Find the type-checker ignore forms in a source tree.

Gain has no type-checker ignore comments (ADR 0050). The guard test of each
package calls :func:`check_ignore_comments` on its own tree. The function
fails on each ignore form that :func:`find_ignore_comments` finds.

The module imports only the standard library, so that the CI image of each
package can run it.
"""
import re
import tokenize
from collections.abc import Iterator, Sequence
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


def check_ignore_comments(
    repo_root: Path, scan_roots: Sequence[Path],
) -> list[str]:
    """Return a failure message for each ignore form under ``scan_roots``.

    Parameters
    ----------
    repo_root
        The root of the repo. The paths in the messages are relative to it.
    scan_roots
        The directories that :func:`find_ignore_comments` scans.

    Returns
    -------
    list[str]
        One message for each file and line with an ignore form. Each message
        names the file, the line and ADR 0050. An empty list means that no
        file under ``scan_roots`` has an ignore form.
    """
    return [
        f"{path.relative_to(repo_root).as_posix()}:{line}: an ignore form. "
        f"Remove the ignore form and fix the cause, see {ADR}."
        for scan_root in scan_roots
        for path, line in find_ignore_comments(scan_root)
    ]
