# pylint: disable=C0116
"""A failure that passes the credential redaction leaves no garbage behind."""
import gc
import weakref
from collections.abc import Iterator

import pytest
from gain.genomic_resources.fsspec_redaction import (
    _run_redacting_url_credentials,
)


class _Held:
    """An object that a caller of the redaction holds in a local variable."""


@pytest.fixture
def no_cyclic_gc() -> Iterator[None]:
    """Collect the garbage of earlier tests, then turn the collector off."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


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
    ref, caught = _drop_a_failure(message)

    assert caught == expected
    assert ref() is None
