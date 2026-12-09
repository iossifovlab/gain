# pylint: disable=W0621,C0114,C0116
"""The shared rule for a missing PyTorch in the test suite.

An environment that lost PyTorch by accident must fail the tests that need
it. Only an environment that sets ``SPLICEAI_EXPECT_NO_TORCH=1`` skips them.
"""
import sys
from collections.abc import Callable

import pytest

from tests.test_spliceai_backends import load_torch_backend
from tests.torch_gate import EXPECT_NO_TORCH_ENV, import_torch, require_torch


@pytest.fixture
def torch_unimportable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every import of PyTorch fail, as in a build without the extra.

    The backend module can sit in `sys.modules` already. Remove it too, or a
    later import returns the cached module and never fails.
    """
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.delitem(
        sys.modules, "spliceai_annotator.spliceai_backend_torch",
        raising=False)


def _raised_by(call: Callable[[], object]) -> BaseException:
    """What `call` raises, a skip included.

    `pytest.raises(ImportError)` lets a skip escape, and the test then shows
    as skipped rather than failed. Catch everything and assert the type.
    """
    with pytest.raises(BaseException) as info:
        call()
    return info.value


@pytest.mark.parametrize("flag", [None, "0", ""])
def test_missing_torch_fails_without_the_flag(
    torch_unimportable: None,
    monkeypatch: pytest.MonkeyPatch,
    flag: str | None,
) -> None:
    # Only the exact value "1" skips: "0" and "" must fail like an unset flag.
    if flag is None:
        monkeypatch.delenv(EXPECT_NO_TORCH_ENV, raising=False)
    else:
        monkeypatch.setenv(EXPECT_NO_TORCH_ENV, flag)

    error = _raised_by(import_torch)

    assert isinstance(error, ImportError), repr(error)
    assert "torch" in str(error)


def test_missing_torch_skips_with_the_flag(
    torch_unimportable: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(EXPECT_NO_TORCH_ENV, "1")

    error = _raised_by(import_torch)

    assert isinstance(error, pytest.skip.Exception), repr(error)
    assert EXPECT_NO_TORCH_ENV in str(error)


def test_flag_does_not_skip_an_import_that_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(EXPECT_NO_TORCH_ENV, "1")
    loaded = object()

    assert require_torch(lambda: loaded) is loaded


def test_missing_torch_backend_fails_without_the_flag(
    torch_unimportable: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(EXPECT_NO_TORCH_ENV, raising=False)

    error = _raised_by(load_torch_backend)

    assert isinstance(error, ImportError), repr(error)
    assert "PyTorch" in str(error)


def test_missing_torch_backend_skips_with_the_flag(
    torch_unimportable: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(EXPECT_NO_TORCH_ENV, "1")

    error = _raised_by(load_torch_backend)

    assert isinstance(error, pytest.skip.Exception), repr(error)
    assert EXPECT_NO_TORCH_ENV in str(error)
