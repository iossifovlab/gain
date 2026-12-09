# pylint: disable=W0621,C0114,C0116
"""The device of the ``torch`` backend: CUDA when it is there (ADR 0047).

The CI images and the dev venv carry the CPU build of PyTorch, so no test
here runs a model on CUDA. They patch `torch.cuda.is_available` to check
the choice; the operator checks a real CUDA run on a GPU host.
"""
import logging
from collections.abc import Iterator
from types import ModuleType

import numpy as np
import pytest

from spliceai_annotator import spliceai_annotator_impl as impl
from tests.torch_gate import import_torch, require_torch

# Spelled out rather than read off the backend module: the tests pin the name
# an operator types.
TORCH_DEVICE_ENV = "SPLICEAI_TORCH_DEVICE"


@pytest.fixture(scope="module")
def torch_backend() -> ModuleType:
    return require_torch(lambda: impl.load_spliceai_backend("torch"))


def a_cuda_check(
    monkeypatch: pytest.MonkeyPatch, *, available: bool,
) -> None:
    torch = import_torch()
    monkeypatch.setattr(torch.cuda, "is_available", lambda: available)


@pytest.mark.parametrize(
    ("available", "device"), [(True, "cuda"), (False, "cpu")])
def test_the_device_is_cuda_when_cuda_is_available(
    torch_backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    available: bool,
    device: str,
) -> None:
    monkeypatch.delenv(TORCH_DEVICE_ENV, raising=False)
    a_cuda_check(monkeypatch, available=available)

    assert torch_backend.spliceai_torch_device() == device


def test_the_env_override_forces_the_cpu_when_cuda_is_available(
    torch_backend: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TORCH_DEVICE_ENV, "cpu")
    a_cuda_check(monkeypatch, available=True)

    assert torch_backend.spliceai_torch_device() == "cpu"


@pytest.mark.parametrize("value", ["cuda", "gpu", "CPU", "cuda:0", ""])
def test_the_env_override_refuses_a_value_other_than_cpu(
    torch_backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv(TORCH_DEVICE_ENV, value)
    a_cuda_check(monkeypatch, available=True)

    with pytest.raises(ValueError, match=TORCH_DEVICE_ENV):
        torch_backend.spliceai_torch_device()


@pytest.fixture
def tf32_allowed() -> Iterator[ModuleType]:
    """Allow TF32 in cuDNN and in matmul, and restore the flags after.

    `monkeypatch.setattr` cannot restore the matmul flag: the flag is not an
    attribute of its module object.
    """
    torch = import_torch()
    cudnn, matmul = torch.backends.cudnn, torch.backends.cuda.matmul
    saved = (cudnn.allow_tf32, matmul.allow_tf32)
    cudnn.allow_tf32 = matmul.allow_tf32 = True
    try:
        yield torch
    finally:
        cudnn.allow_tf32, matmul.allow_tf32 = saved


@pytest.mark.parametrize(
    ("available", "allowed"), [(True, False), (False, True)])
def test_the_load_turns_off_tf32_only_on_cuda(
    torch_backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tf32_allowed: ModuleType,
    available: bool,
    allowed: bool,
) -> None:
    monkeypatch.delenv(TORCH_DEVICE_ENV, raising=False)
    a_cuda_check(monkeypatch, available=available)
    torch = tf32_allowed
    # The CPU build of PyTorch cannot move a program to CUDA: keep the
    # program where it is.
    monkeypatch.setattr(
        torch_backend, "move_to_device_pass", lambda program, _: program)

    torch_backend.spliceai_load_models()
    torch_backend.spliceai_close()

    assert torch.backends.cudnn.allow_tf32 is allowed
    assert torch.backends.cuda.matmul.allow_tf32 is allowed


def test_the_load_logs_the_device_and_predict_returns_a_host_array(
    torch_backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv(TORCH_DEVICE_ENV, raising=False)
    a_cuda_check(monkeypatch, available=False)

    with caplog.at_level(logging.INFO, logger=torch_backend.__name__):
        models = torch_backend.spliceai_load_models()
    try:
        y = torch_backend.spliceai_predict(
            models, np.zeros((1, 10001, 4), np.int8))
    finally:
        torch_backend.spliceai_close()

    assert [
        record.getMessage() for record in caplog.records
        if record.name == torch_backend.__name__
    ] == ["the torch SpliceAI backend runs its models on cpu"]
    assert isinstance(y, np.ndarray)
    assert y.shape == (1, 1, 3)
