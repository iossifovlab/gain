"""``check_ignore_comments`` fails on each ignore form (#2660, #2668)."""
import pathlib

from gain.testing.ignore_comments import check_ignore_comments

ADR = "ADR 0050"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_an_ignore_form_fails_with_the_file_the_line_and_the_adr(
    tmp_path: pathlib.Path,
) -> None:
    """One ignore form gives one failure that names the place and the ADR."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1\ny = 2  # type: ignore\n")
    _write(tmp_path / "pkg/lib/clean.py", "x = 1\n")

    failures = check_ignore_comments(tmp_path, [tmp_path / "pkg"])

    assert len(failures) == 1
    assert "pkg/lib/a.py:2" in failures[0]
    assert ADR in failures[0]


def test_an_ignore_form_under_a_second_scan_root_fails(
    tmp_path: pathlib.Path,
) -> None:
    """Each scan root is scanned, and its paths are relative to the repo."""
    _write(tmp_path / "core/a.py", "x = 1  # type: ignore\n")
    _write(tmp_path / "scripts/a.py", "x = 1\ny = 2  # type: ignore\n")

    failures = check_ignore_comments(
        tmp_path, [tmp_path / "core", tmp_path / "scripts"],
    )

    assert len(failures) == 2
    assert any("core/a.py:1" in failure for failure in failures)
    assert any("scripts/a.py:2" in failure for failure in failures)
    assert all(ADR in failure for failure in failures)


def test_a_tree_with_no_ignore_form_passes(tmp_path: pathlib.Path) -> None:
    """A tree with no ignore form gives no failure."""
    _write(tmp_path / "pkg/lib/clean.py", "x = 1\n")
    _write(tmp_path / "pkg/tests/b.py", "s = '# type: ignore'\n")

    failures = check_ignore_comments(tmp_path, [tmp_path / "pkg"])

    assert not failures
