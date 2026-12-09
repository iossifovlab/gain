"""PyTorch model runtime for the SpliceAI annotator.

Runs the five committed ``models/spliceai{1..5}.pt`` files on the CPU. Each
file is a ``torch.export`` program, derived offline from its ``.h5`` source
of truth by ``scripts/convert_models_to_torch.py`` and pinned to it by
``tests/test_torch_equivalence.py``. Not the default: ONNX Runtime is (ADR
0047). An annotator runs it with ``backend: torch`` in its config, or with
``SPLICEAI_BACKEND=torch`` when the config has no ``backend:`` key -- see
``spliceai_annotator_impl``.

PyTorch is an optional dependency. Importing this module without it raises
`ImportError` naming the two installs that provide it. The annotator imports
this module when it opens.
"""
import gc
from importlib.resources import as_file, files
from typing import cast

import numpy as np

#: What an `ImportError` of this module says when PyTorch is missing.
TORCH_MISSING_MESSAGE = (
    "the torch SpliceAI backend needs PyTorch, an optional dependency of "
    "gain-spliceai-annotator. Install it with "
    "`mamba install gain-spliceai-annotator-torch` in a conda environment, "
    "or with `pip install gain-spliceai-annotator[torch]`. Or choose "
    "another backend with the `backend:` key of the annotator config or "
    "with SPLICEAI_BACKEND.")

try:
    import torch
except ImportError as error:
    raise ImportError(TORCH_MISSING_MESSAGE) from error

#: Maximum number of sequence positions (rows x window width) in one call
#: of a model. A call holds the activations of its whole batch, so the
#: peak memory grows with the positions of the call. The value is the
#: `ONNX_POSITION_BUDGET` of the ONNX backend, for the same memory bound.
TORCH_POSITION_BUDGET = 65536


def spliceai_load_models() -> list:
    """Load the five SpliceAI models as PyTorch modules on the CPU."""
    package = files(__package__)
    models = []
    for i in range(1, 6):
        with as_file(package / "models" / f"spliceai{i}.pt") as model_path, \
                model_path.open("rb") as model_file:
            models.append(torch.export.load(model_file).module())
    return models


def spliceai_close() -> None:
    gc.collect()


def spliceai_predict(
    models: list,
    x: np.ndarray,
) -> np.ndarray:
    """Average the ensemble's predictions for the one-hot window ``x``.

    The batch axis is split into calls of at most `TORCH_POSITION_BUDGET`
    positions, and at least one row. Rows are independent, so the split
    changes no result. Each chunk is cast to float32 on its own, so the
    widened copy is bounded too.
    """
    rows_per_run = max(1, TORCH_POSITION_BUDGET // x.shape[1])
    predictions = []
    with torch.inference_mode():
        for start in range(0, len(x), rows_per_run):
            chunk = torch.from_numpy(
                x[start:start + rows_per_run].astype(np.float32))
            predictions.append(torch.stack([
                model(chunk) for model in models]).mean(dim=0).numpy())
    return cast(np.ndarray, np.concatenate(predictions, axis=0))
