"""One rule for a missing PyTorch, shared by every test that needs it.

PyTorch is an optional extra, and the CI images install it. An environment
that lost PyTorch by accident must therefore fail the tests of the ``torch``
backend, not turn them into silent skips the way `importorskip` would.

Only an environment that declares it was built without the extra, by
setting `SPLICEAI_EXPECT_NO_TORCH=1`, skips them -- and then only if the
import really fails.

Kept free of annotator imports, as `tests.tensorflow_gate` is.
"""
import importlib
import os
from collections.abc import Callable
from types import ModuleType

import pytest

# Set by a run of the spliceai CI image built with `--build-arg TORCH=0`.
EXPECT_NO_TORCH_ENV = "SPLICEAI_EXPECT_NO_TORCH"


def require_torch[T](load: Callable[[], T]) -> T:
    """Run `load`; skip on its `ImportError` only where that is expected."""
    try:
        return load()
    except ImportError as error:
        if os.environ.get(EXPECT_NO_TORCH_ENV) != "1":
            raise
        # Raised, not `pytest.skip(...)`: pylint does not read that call as
        # NoReturn and flags the function for inconsistent returns.
        raise pytest.skip.Exception(
            f"{EXPECT_NO_TORCH_ENV}=1: {error}") from error


def import_torch() -> ModuleType:
    """Import PyTorch itself, under the rule of `require_torch`."""
    return require_torch(lambda: importlib.import_module("torch"))
