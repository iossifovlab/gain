# pylint: disable=W0621,C0114,C0116
"""Equivalence tests for the committed SpliceAI PyTorch artifacts.

The five ``models/spliceai{1..5}.h5`` files are the source of truth; the
``models/spliceai{1..5}.pt`` files are ``torch.export`` programs that
``scripts/convert_models_to_torch.py`` derives from them. These tests pin
what the conversion must keep, with the inputs and the bounds of
``test_onnx_equivalence.py``:

* each ``.pt`` reproduces its ``.h5`` to at least two decimal places, at
  ``distance`` 0, 50 and 5000, on random windows and on a real donor site;
* each ``.pt`` derives from *its own* ``.h5``: its output is nearest to the
  output of that ``.h5``, by a factor of 10 over every other member; and
* each ``.pt`` loads with PyTorch alone and keeps a dynamic row axis.

A missing ``tensorflow`` fails the ``.h5`` checks unless
``SPLICEAI_EXPECT_NO_TENSORFLOW=1`` declares it expected, and a missing
``torch`` fails them unless ``SPLICEAI_EXPECT_NO_TORCH=1`` does.
"""
import pathlib
from typing import Any

import numpy as np
import pytest

from tests.tensorflow_gate import import_tensorflow
from tests.test_onnx_equivalence import (
    _motif_one_hot,
    _random_one_hot,
    _width,
)
from tests.torch_gate import import_torch

MODELS_DIR = (
    pathlib.Path(__file__).parent.parent
    / "spliceai_annotator" / "models"
)
MODEL_INDICES = range(1, 6)
MOTIF_CASES = ("motif_d50", "motif_d5000")
ALL_CASES = ("random_d0", "random_d50", *MOTIF_CASES)


def _pt_path(index: int) -> pathlib.Path:
    return MODELS_DIR / f"spliceai{index}.pt"


@pytest.fixture(scope="module")
def shared_inputs() -> dict[str, np.ndarray]:
    """The input window of each case, the same for every model."""
    return {
        "random_d0": _random_one_hot(_width(0), seed=_width(0)),
        "random_d50": _random_one_hot(_width(50), seed=_width(50)),
        "motif_d50": _motif_one_hot(_width(50)),
        "motif_d5000": _motif_one_hot(_width(5000)),
    }


@pytest.fixture(scope="module")
def torch() -> Any:
    return import_torch()


@pytest.fixture(scope="module")
def h5_outputs(
    shared_inputs: dict[str, np.ndarray],
) -> dict[tuple[int, str], np.ndarray]:
    """``.h5`` predictions keyed by ``(model_index, case)``."""
    keras = import_tensorflow().keras
    outputs: dict[tuple[int, str], np.ndarray] = {}
    for index in MODEL_INDICES:
        model = keras.models.load_model(
            str(MODELS_DIR / f"spliceai{index}.h5"), compile=False)
        for case, x in shared_inputs.items():
            outputs[index, case] = np.asarray(model.predict(x, verbose=0))
    return outputs


@pytest.fixture(scope="module")
def pt_modules(torch: Any) -> dict[int, Any]:
    modules = {}
    for index in MODEL_INDICES:
        with _pt_path(index).open("rb") as model_file:
            modules[index] = torch.export.load(model_file).module()
    return modules


@pytest.fixture(scope="module")
def pt_outputs(
    torch: Any,
    pt_modules: dict[int, Any],
    shared_inputs: dict[str, np.ndarray],
) -> dict[tuple[int, str], np.ndarray]:
    """``.pt`` predictions keyed by ``(model_index, case)``."""
    outputs: dict[tuple[int, str], np.ndarray] = {}
    with torch.inference_mode():
        for index, module in pt_modules.items():
            for case, x in shared_inputs.items():
                outputs[index, case] = module(torch.from_numpy(x)).numpy()
    return outputs


@pytest.mark.parametrize("index", MODEL_INDICES)
def test_pt_keeps_a_dynamic_row_axis(
    index: int, torch: Any, pt_modules: dict[int, Any],
) -> None:
    x = np.stack([
        _random_one_hot(_width(50), seed=seed)[0] for seed in range(3)])

    with torch.inference_mode():
        batched = pt_modules[index](torch.from_numpy(x)).numpy()
        single = pt_modules[index](torch.from_numpy(x[1:2])).numpy()

    assert batched.shape == (3, 101, 3)
    np.testing.assert_allclose(batched[1:2], single, atol=1e-6)


@pytest.mark.parametrize("case", ALL_CASES)
@pytest.mark.parametrize("index", MODEL_INDICES)
def test_pt_reproduces_h5(
    index: int,
    case: str,
    h5_outputs: dict[tuple[int, str], np.ndarray],
    pt_outputs: dict[tuple[int, str], np.ndarray],
) -> None:
    keras_out = h5_outputs[index, case]
    pt_out = pt_outputs[index, case]

    assert pt_out.shape == keras_out.shape, (
        f"spliceai{index} @ {case}: shape {pt_out.shape} vs "
        f"{keras_out.shape}")
    # At least two decimal places of agreement, as for the .onnx files.
    np.testing.assert_allclose(
        pt_out, keras_out, atol=1e-2,
        err_msg=f"spliceai{index} @ {case}: pt != h5 to 2dp")


@pytest.mark.parametrize("case", MOTIF_CASES)
@pytest.mark.parametrize("index", MODEL_INDICES)
def test_pt_matches_its_own_h5_not_another_member(
    index: int,
    case: str,
    h5_outputs: dict[tuple[int, str], np.ndarray],
    pt_outputs: dict[tuple[int, str], np.ndarray],
) -> None:
    """Pin *which* ``.h5`` each ``.pt`` was converted from.

    The five members agree with each other to 2dp on one input, so the
    check above stays green for a ``.pt`` converted from the wrong ``.h5``.
    The motif cases separate the members by far more than the conversion
    error, as ``test_onnx_equivalence.py`` explains.
    """
    pt_out = pt_outputs[index, case]
    diff_to = {
        j: float(np.max(np.abs(pt_out - h5_outputs[j, case])))
        for j in MODEL_INDICES
    }

    nearest = min(diff_to, key=diff_to.__getitem__)
    assert nearest == index, (
        f"spliceai{index}.pt @ {case}: nearest .h5 is spliceai{nearest} "
        f"(max-abs diffs {diff_to})")
    closest_other = min(d for j, d in diff_to.items() if j != index)
    assert diff_to[index] < closest_other / 10, (
        f"spliceai{index}.pt @ {case}: own-.h5 diff {diff_to[index]:.2e} "
        f"is not a clear winner over {closest_other:.2e}")


@pytest.mark.parametrize("index", MODEL_INDICES)
def test_the_package_ships_the_pt_file(index: int) -> None:
    """The ``torch`` backend loads the file from the installed package."""
    # pylint: disable=import-outside-toplevel
    from importlib.resources import files

    model = files("spliceai_annotator") / "models" / f"spliceai{index}.pt"

    assert model.is_file(), f"{model} is not in the installed package"
