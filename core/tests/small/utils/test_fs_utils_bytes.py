# pylint: disable=C0114,C0116
import pathlib

from gain.utils.fs_utils import read_bytes, write_bytes


def test_write_bytes_creates_the_missing_parent_directory(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / "status" / "task.result"

    write_bytes(str(target), b"payload")

    assert target.read_bytes() == b"payload"


def test_write_bytes_replaces_the_content_of_a_file(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / "task.result"
    target.write_bytes(b"old content")

    write_bytes(str(target), b"new")

    assert target.read_bytes() == b"new"


def test_read_bytes_returns_the_content_of_a_file(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / "task.result"
    target.write_bytes(b"payload")

    assert read_bytes(str(target)) == b"payload"
