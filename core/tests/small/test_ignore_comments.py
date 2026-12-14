"""``find_ignore_comments`` finds each type-checker ignore form (#2660)."""
import os
import pathlib
import re
import stat
import textwrap

import pytest
from gain.testing.ignore_comments import (
    IgnoreCommentScanError,
    find_ignore_comments,
)


def _write(root: pathlib.Path, name: str, text: str) -> pathlib.Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def test_a_type_ignore_comment_is_found(tmp_path: pathlib.Path) -> None:
    """A plain ignore comment is found at its line."""
    path = _write(tmp_path, "a.py", "x = 1\ny = 2  # type: ignore\n")

    found = find_ignore_comments(tmp_path)

    assert found == [(path, 2)]


@pytest.mark.parametrize("line", [
    "x = 1  # type: ignore[attr-defined]",
    "x = 1  #type:ignore",
    "x = 1  #type:ignore[attr-defined]",
    "x = 1  # first  # type: ignore",
    "x = 1  # pyright: ignore",
    "x = 1  # pyright: ignore[reportGeneralTypeIssues]",
    "x = 1  #pyright:ignore",
    "x = 1  # first  # pyright: ignore",
    "# mypy: ignore-errors",
    "#mypy:ignore-errors",
    "# first  # mypy: ignore-errors",
    '# mypy: disable-error-code="attr-defined, return-value"',
    "# mypy: allow-untyped-defs",
    "#mypy:disable-error-code=attr-defined",
    "# pyright: basic",
    "#pyright:strict",
    "# first  # pyright: basic",
])
def test_each_comment_form_is_found(
    tmp_path: pathlib.Path, line: str,
) -> None:
    """Each comment form is found, also with a code or no spaces."""
    path = _write(tmp_path, "a.py", f"x = 0\n{line}\n")

    found = find_ignore_comments(tmp_path)

    assert found == [(path, 2)]


def test_the_pairs_are_sorted_and_each_pair_is_once(
    tmp_path: pathlib.Path,
) -> None:
    """The pairs come sorted, and a line with two forms gives one pair."""
    later = _write(tmp_path, "z/b.py", "x = 1\ny = 2  # type: ignore\n")
    earlier = _write(
        tmp_path, "a.py",
        "from typing import no_type_check\n"
        "@no_type_check  # type: ignore\n"
        "def f() -> None:\n"
        "    pass\n"
        "z = 3  # pyright: ignore\n")

    found = find_ignore_comments(tmp_path)

    assert found == [(earlier, 2), (earlier, 5), (later, 2)]


@pytest.mark.parametrize("decorator", [
    "@no_type_check",
    "@typing.no_type_check",
    "@ no_type_check",
])
def test_the_no_type_check_decorator_is_found(
    tmp_path: pathlib.Path, decorator: str,
) -> None:
    """The decorator is found at its line."""
    path = _write(
        tmp_path, "a.py",
        f"import typing\n{decorator}\ndef f() -> None:\n    pass\n")

    found = find_ignore_comments(tmp_path)

    assert found == [(path, 2)]


@pytest.mark.parametrize("text", [
    'x = "# type: ignore"\n',
    "x = '# pyright: ignore'\n",
    'x = """\n# mypy: ignore-errors\n"""\n',
    '"""The docstring.\n\n# type: ignore\n"""\n',
    "# No `type: ignore` here, and no pyright: basic either.\n",
    "# The mypy: ignore-errors comment is gone.\n",
    "from typing import no_type_check\n",
    "import typing\ncheck = typing.no_type_check\n",
    'x = "@no_type_check"\n',
    '"""The docstring.\n\n@no_type_check\n@typing.no_type_check\n"""\n',
    "x = 1  # type: ignored on purpose\n",
])
def test_text_that_is_not_an_ignore_form_is_not_found(
    tmp_path: pathlib.Path, text: str,
) -> None:
    """A string, a docstring, prose or an import is no match."""
    _write(tmp_path, "a.py", text)

    found = find_ignore_comments(tmp_path)

    assert found == []


@pytest.mark.parametrize("skipped", [
    ".venv", ".git", "node_modules", "__pycache__",
])
def test_a_skipped_directory_is_not_scanned(
    tmp_path: pathlib.Path, skipped: str,
) -> None:
    """A file under a skipped directory is not read."""
    _write(tmp_path, f"{skipped}/pkg/a.py", "x = 1  # type: ignore\n")

    found = find_ignore_comments(tmp_path)

    assert found == []


@pytest.mark.parametrize("content", [
    b'x = """never closed\n',
    b"x = 1\ny = '\xff\xfe'\n",
    b"# -*- coding: no-such-codec -*-\nx = 1\n",
])
def test_a_file_that_tokenize_cannot_read_raises_an_error(
    tmp_path: pathlib.Path, content: bytes,
) -> None:
    """An unreadable file raises an error that names the file."""
    path = tmp_path / "pkg" / "broken.py"
    path.parent.mkdir()
    path.write_bytes(content)

    with pytest.raises(IgnoreCommentScanError, match=re.escape(str(path))):
        find_ignore_comments(tmp_path)


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root lists a directory with mode 000")
def test_a_directory_that_the_scan_cannot_list_raises_an_error(
    tmp_path: pathlib.Path,
) -> None:
    """An unlistable directory raises an error that names the directory."""
    path = _write(tmp_path, "locked/a.py", "x = 1  # type: ignore\n")
    locked = path.parent
    locked.chmod(0)
    try:
        with pytest.raises(
                IgnoreCommentScanError, match=re.escape(str(locked))):
            find_ignore_comments(tmp_path)
    finally:
        locked.chmod(stat.S_IRWXU)
