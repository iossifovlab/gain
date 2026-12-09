"""Model runtime seam for the SpliceAI annotator.

``spliceai_annotator.py`` holds all the domain logic. Each annotator resolves
its SpliceAI backend name with `spliceai_backend_name`, imports the module of
that backend with `load_spliceai_backend` and takes the models of that backend
from `spliceai_models`. It then predicts and closes through the module of its
own backend. This module is the only place that maps a backend name to a
runtime.

Four backends ship:

* ``onnx`` (default) -- the five converted ``.onnx`` artifacts under ONNX
  Runtime, a required dependency;
* ``onnx-fused`` (opt-in) -- one ONNX Runtime session of
  ``models/spliceai_fused.onnx``, which holds the same five members and
  their mean in one graph;
* ``tensorflow`` -- the five ``.h5`` files, unchanged. TensorFlow is an
  optional install (``mamba install gain-spliceai-annotator-tensorflow`` or
  ``pip install gain-spliceai-annotator[tensorflow]``). An annotator that
  chooses this backend without TensorFlow raises ``ImportError`` naming those
  installs when it opens, never a silent fallback to ONNX;
* ``torch`` -- the five ``.pt`` files under PyTorch, on the CPU. PyTorch is
  an optional install (``mamba install gain-spliceai-annotator-torch`` or
  ``pip install gain-spliceai-annotator[torch]``), with the same
  ``ImportError`` rule as ``tensorflow``.

The ``backend:`` key of the annotator config chooses the backend. When the key
is not set, the ``SPLICEAI_BACKEND`` environment variable applies, and when
neither is set, the backend is ``onnx``. ADR 0047 records these decisions.

An import of this module imports no backend module and loads no models. The
process keeps one set of models for each backend name, loaded by the first
annotator of that backend that opens. The models stay loaded for the life of
the process, so the close of one annotator never breaks another annotator that
shares them.
"""
import importlib
import logging
import os
import threading
from types import ModuleType
from typing import cast

logger = logging.getLogger(__name__)

SPLICEAI_BACKEND_ENV = "SPLICEAI_BACKEND"
DEFAULT_SPLICEAI_BACKEND = "onnx"

#: Backend name -> module implementing the model runtime interface.
SPLICEAI_BACKENDS = {
    "tensorflow": ".spliceai_backend_tensorflow",
    "onnx": ".spliceai_backend_onnx",
    "onnx-fused": ".spliceai_backend_onnx_fused",
    "torch": ".spliceai_backend_torch",
}

#: Backend name -> the models of that backend, loaded once for the process.
_LOADED_MODELS: dict[str, list] = {}
# Held across the check, the load and the store, so that annotators which
# open at the same time on different threads load one set of models.
_LOAD_LOCK = threading.Lock()


def spliceai_backend_name(configured: str | None = None) -> str:
    """Return the SpliceAI backend that an annotator runs.

    ``configured`` is the value of the ``backend:`` key of the annotator
    config. When it is ``None``, ``SPLICEAI_BACKEND`` applies, and when the
    variable is not set either, the backend is ``onnx``.

    An unknown name raises `ValueError` that names the value and the known
    backends. There is no fallback: a typo'd backend that quietly ran the
    default would make a TensorFlow CI tier pass without TensorFlow.
    """
    if configured is not None:
        source = "the backend key"
        value = str(configured)
    else:
        source = SPLICEAI_BACKEND_ENV
        value = os.environ.get(SPLICEAI_BACKEND_ENV, DEFAULT_SPLICEAI_BACKEND)
    name = value.strip().lower()
    if name not in SPLICEAI_BACKENDS:
        raise ValueError(
            f"unknown SpliceAI backend {value!r} in {source}; expected one "
            f"of {sorted(SPLICEAI_BACKENDS)}")
    return name


def load_spliceai_backend(name: str | None = None) -> ModuleType:
    """Import the module of the backend ``name``.

    ``None`` resolves the name with `spliceai_backend_name`. A backend
    without its library raises `ImportError`.
    """
    name = spliceai_backend_name(name)
    return importlib.import_module(SPLICEAI_BACKENDS[name], __package__)


def spliceai_models(name: str) -> list:
    """Return the models of the backend ``name``; load them on first use.

    Every caller with the same backend name gets the same list, also callers
    on different threads.
    """
    name = spliceai_backend_name(name)
    with _LOAD_LOCK:
        if name not in _LOADED_MODELS:
            backend = load_spliceai_backend(name)
            # Logged because it is otherwise invisible which runtime produced
            # a set of annotations: the backends agree numerically, so the
            # output cannot tell you.
            logger.info("using the %s SpliceAI model runtime backend", name)
            _LOADED_MODELS[name] = cast(
                list, backend.spliceai_load_models())
        return _LOADED_MODELS[name]
