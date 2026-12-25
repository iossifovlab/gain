"""A failure that passes the credential redaction leaves no garbage behind."""
import pathlib
import weakref

import pytest
from gain.genomic_resources.fsspec_protocol import build_fsspec_protocol
from gain.genomic_resources.fsspec_redaction import (
    _run_redacting_url_credentials,
)
from gain.genomic_resources.repository import ReadOnlyRepositoryProtocol
from gain.genomic_resources.testing.builders import a_basic_resource, a_grr

from .conftest import serving_http


class _Held:
    """An object that a caller of the redaction holds in a local variable."""


def _drop_a_failure(message: str) -> tuple[weakref.ref[_Held], str]:
    """Catch and drop a redacted failure while a local holds an object."""
    held = _Held()
    caught = ""

    def fail() -> None:
        raise FileNotFoundError(message)

    try:
        _run_redacting_url_credentials(fail)
    except FileNotFoundError as exc:
        caught = str(exc)
    return weakref.ref(held), caught


@pytest.mark.usefixtures("no_cyclic_gc")
@pytest.mark.parametrize("message, expected", [
    pytest.param(
        "http://user:secret@host/file", "http://host/file",
        id="redacted"),
    pytest.param(
        "http://host/file", "http://host/file",
        id="unchanged"),
])
def test_a_dropped_failure_frees_the_locals_of_the_caller(
    message: str, expected: str,
) -> None:
    """Free the locals of the caller on the redacted and unchanged paths."""
    ref, caught = _drop_a_failure(message)

    assert caught == expected
    assert ref() is None


def _drop_a_failed_open(
    proto: ReadOnlyRepositoryProtocol,
) -> tuple[weakref.ref[_Held], str]:
    """Catch and drop a failed open of a file while a local holds an object."""
    held = _Held()
    caught = ""
    try:
        proto.open_raw_file(proto.get_resource("res"), "missing.txt")
    except FileNotFoundError as exc:
        caught = str(exc)
    return weakref.ref(held), caught


@pytest.mark.usefixtures("no_cyclic_gc")
@pytest.mark.parametrize("userinfo", [
    pytest.param("user:secret@", id="redacted"),
    pytest.param("", id="unchanged"),
])
def test_a_dropped_http_failure_frees_the_locals_of_the_caller(
    userinfo: str, tmp_path: pathlib.Path,
) -> None:
    """Free the locals after an error that the ``sync`` of fsspec keeps."""
    a_grr().with_resource(
        "res", a_basic_resource().with_file("data.txt", "data"),
    ).build_repo(tmp_path)

    with serving_http(tmp_path) as base_url:
        proto = build_fsspec_protocol(
            f"i2808-missing-{bool(userinfo)}",
            base_url.replace("://", f"://{userinfo}"))
        ref, caught = _drop_a_failed_open(proto)

    assert caught == f"{base_url}/res/missing.txt"
    assert ref() is None
