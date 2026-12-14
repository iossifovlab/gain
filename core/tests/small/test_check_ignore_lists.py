"""``check_ignore_lists`` holds the lists of the guard tests (#2660)."""
import pathlib

from gain.testing.ignore_comments import IgnoreList, check_ignore_lists

ADR = "ADR 0050"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _two_lists(repo: pathlib.Path) -> list[IgnoreList]:
    return [
        IgnoreList(_write(repo / "pkg/tests/ignore_comments_lib.txt", ""),
                   prefixes=("pkg/lib/",)),
        IgnoreList(_write(repo / "pkg/tests/ignore_comments_other.txt", "")),
    ]


def test_a_file_in_no_list_fails(tmp_path: pathlib.Path) -> None:
    """A file with an ignore form and no list fails."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1\ny = 2  # type: ignore\n")
    lists = _two_lists(tmp_path)

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/lib/a.py:2" in failures[0]
    assert ADR in failures[0]


def test_a_tree_that_matches_its_lists_passes(
    tmp_path: pathlib.Path,
) -> None:
    """A tree that agrees with its lists gives no failure."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1  # type: ignore\n")
    _write(tmp_path / "pkg/tests/b.py", "x = 1  # type: ignore\n")
    _write(tmp_path / "pkg/lib/clean.py", "x = 1\n")
    lists = _two_lists(tmp_path)
    _write(lists[0].path, "pkg/lib/a.py\n")
    _write(lists[1].path, "pkg/tests/b.py\n")

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert not failures


def test_a_listed_file_with_no_ignore_form_fails(
    tmp_path: pathlib.Path,
) -> None:
    """A listed file with no ignore form fails at its list line."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1  # type: ignore\n")
    _write(tmp_path / "pkg/lib/fixed.py", "x = 1\n")
    lists = _two_lists(tmp_path)
    _write(lists[0].path, "pkg/lib/a.py\npkg/lib/fixed.py\n")

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/tests/ignore_comments_lib.txt:2" in failures[0]
    assert "pkg/lib/fixed.py" in failures[0]
    assert ADR in failures[0]


def test_a_file_in_the_wrong_list_fails(tmp_path: pathlib.Path) -> None:
    """A file in a list of another prefix fails."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1\ny = 2  # type: ignore\n")
    lists = _two_lists(tmp_path)
    _write(lists[1].path, "pkg/lib/a.py\n")

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/lib/a.py:2" in failures[0]
    assert "pkg/tests/ignore_comments_other.txt:1" in failures[0]
    assert "pkg/tests/ignore_comments_lib.txt" in failures[0]
    assert ADR in failures[0]


def test_a_file_outside_each_prefix_belongs_in_the_list_with_none(
    tmp_path: pathlib.Path,
) -> None:
    """A file that no prefix holds belongs in the list with none."""
    _write(tmp_path / "pkg/tests/b.py", "x = 1  # type: ignore\n")
    lists = _two_lists(tmp_path)
    _write(lists[0].path, "pkg/tests/b.py\n")

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/tests/ignore_comments_lib.txt:1" in failures[0]
    assert "pkg/tests/ignore_comments_other.txt" in failures[0]


def test_a_file_in_two_lists_fails(tmp_path: pathlib.Path) -> None:
    """A file that two lists name fails."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1\ny = 2  # type: ignore\n")
    lists = _two_lists(tmp_path)
    _write(lists[0].path, "pkg/lib/a.py\n")
    _write(lists[1].path, "pkg/lib/a.py\n")

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/lib/a.py:2" in failures[0]
    assert "pkg/tests/ignore_comments_lib.txt:1" in failures[0]
    assert "pkg/tests/ignore_comments_other.txt:1" in failures[0]
    assert ADR in failures[0]


def test_a_missing_list_file_counts_as_an_empty_list(
    tmp_path: pathlib.Path,
) -> None:
    """A list file that does not exist holds no file."""
    _write(tmp_path / "pkg/lib/clean.py", "x = 1\n")
    _write(tmp_path / "pkg/tests/b.py", "x = 1  # type: ignore\n")
    lists = [
        IgnoreList(tmp_path / "pkg/tests/ignore_comments_lib.txt",
                   prefixes=("pkg/lib/",)),
        IgnoreList(_write(tmp_path / "pkg/tests/ignore_comments_other.txt",
                          "pkg/tests/b.py\n")),
    ]

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert not failures


def test_a_file_of_a_missing_list_fails(tmp_path: pathlib.Path) -> None:
    """An ignore form in the prefix of a missing list fails."""
    _write(tmp_path / "pkg/lib/a.py", "x = 1  # type: ignore\n")
    lists = [
        IgnoreList(tmp_path / "pkg/tests/ignore_comments_lib.txt",
                   prefixes=("pkg/lib/",)),
        IgnoreList(_write(tmp_path / "pkg/tests/ignore_comments_other.txt",
                          "")),
    ]

    failures = check_ignore_lists(tmp_path, [tmp_path / "pkg"], lists)

    assert len(failures) == 1
    assert "pkg/lib/a.py:1" in failures[0]
    assert ADR in failures[0]
