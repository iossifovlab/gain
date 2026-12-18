# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""Backend selection and ONNX Runtime backend behaviour (issue #297)."""
import os
import pathlib
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType, SimpleNamespace
from typing import cast

import numpy as np
import pytest
from gain.annotation.annotatable import VCFAllele
from gain.annotation.annotation_config import AnnotationConfigurationError
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.genomic_resources.repository import GenomicResourceRepo
from spliceai_annotator.utils import one_hot_encode

from spliceai_annotator import spliceai_annotator_impl as impl
from spliceai_annotator.spliceai_annotator import SpliceAIAnnotator
from tests.tensorflow_gate import require_tensorflow
from tests.torch_gate import require_torch

# The narrowest window the CNN accepts: it crops 10000 positions, so
# `distance=0` gives 10000 + 2*0 + 1 in and a single position out.
MIN_WIDTH = 10001
# `_batch_width` at the maximum distance with the *default* insertion
# length: 10000 + 2*5000 + 1 + DEFAULT_MAX_INSERTION_LENGTH. Not an absolute
# ceiling -- `max_insertion_length` is configurable up to 2000, which would
# make it 22001 -- but it is the widest window a default deployment builds.
MAX_WIDTH = 20201

# Spelled out rather than read off the backend module: the tests pin the name
# an operator types.
ONNX_INTRA_OP_THREADS_ENV = "SPLICEAI_ONNX_INTRA_OP_THREADS"

# The two ONNX Runtime paths: five sessions and a mean in numpy, or one
# session of the fused graph with the mean inside it (#300).
ONNX_BACKENDS = ["onnx", "onnx-fused"]


def load_tensorflow_backend() -> ModuleType:
    """Load the TensorFlow backend; skip only where its absence is expected.

    Not `importorskip`: the cross-backend assertions in this file are the
    guard on the ONNX backend. `require_tensorflow` holds the rule.
    """
    return require_tensorflow(
        lambda: impl.load_spliceai_backend("tensorflow"))


def load_torch_backend() -> ModuleType:
    """Load the PyTorch backend; skip only where its absence is expected."""
    return require_torch(lambda: impl.load_spliceai_backend("torch"))


@pytest.fixture(scope="module")
def onnx_backend() -> ModuleType:
    return impl.load_spliceai_backend("onnx")


@pytest.fixture(scope="module")
def onnx_models(onnx_backend: ModuleType) -> Iterator[list]:
    yield onnx_backend.spliceai_load_models()
    onnx_backend.spliceai_close()


def _load_single_thread_models(backend: ModuleType) -> list:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(ONNX_INTRA_OP_THREADS_ENV, "1")
        models: list = backend.spliceai_load_models()
        return models


@pytest.fixture(scope="module", params=ONNX_BACKENDS)
def any_onnx_backend(request: pytest.FixtureRequest) -> ModuleType:
    """Each ONNX Runtime path in turn: five sessions, then the fused graph.

    Both paths take `ONNX_POSITION_BUDGET` and the session options from
    `spliceai_backend_onnx`, so a test patches that module (`onnx_backend`)
    to drive either path.
    """
    return impl.load_spliceai_backend(request.param)


@pytest.fixture(scope="module")
def any_onnx_models(any_onnx_backend: ModuleType) -> Iterator[list]:
    yield any_onnx_backend.spliceai_load_models()
    any_onnx_backend.spliceai_close()


@pytest.fixture(scope="module")
def any_single_thread_onnx_models(
    any_onnx_backend: ModuleType,
) -> Iterator[list]:
    """The sessions of one ONNX path, each with 1 intra-op thread.

    The fixture sets `SPLICEAI_ONNX_INTRA_OP_THREADS`, the knob of the
    integration job, only for the load. `spliceai_load_models` keeps no
    cache, so these sessions are separate from those of `any_onnx_models`.
    """
    # The load returns before the yield, so the tests see the env restored.
    yield _load_single_thread_models(any_onnx_backend)
    any_onnx_backend.spliceai_close()


@pytest.fixture(scope="module")
def tensorflow_backend() -> ModuleType:
    # Loaded by name rather than through an annotator, which runs whichever
    # backend its config or SPLICEAI_BACKEND selects -- these tests compare
    # the two and must not collapse to one when the process runs ONNX.
    return load_tensorflow_backend()


@pytest.fixture(scope="module")
def tensorflow_models(tensorflow_backend: ModuleType) -> Iterator[list]:
    yield tensorflow_backend.spliceai_load_models()
    tensorflow_backend.spliceai_close()


@pytest.fixture(scope="module")
def torch_backend() -> ModuleType:
    return load_torch_backend()


@pytest.fixture(scope="module")
def torch_models(torch_backend: ModuleType) -> Iterator[list]:
    yield torch_backend.spliceai_load_models()
    torch_backend.spliceai_close()


def a_one_hot_window(width: int, *, batch: int = 1) -> np.ndarray:
    """A one-hot window built the way the annotator builds it."""
    rng = np.random.default_rng(seed=width)
    windows = [
        one_hot_encode("".join(rng.choice(list("ACGT"), size=width)))[None, :]
        for _ in range(batch)
    ]
    return np.concatenate(windows, axis=0)


def test_default_backend_is_onnx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(impl.SPLICEAI_BACKEND_ENV, raising=False)
    assert impl.spliceai_backend_name() == "onnx"


def _fresh_process(code: str, **env: str) -> str:
    """Run ``code`` in a new interpreter with SPLICEAI_BACKEND unset.

    The process keeps the models of each backend once loaded, and Python
    keeps each imported module, so what an open imports can only be seen in
    a new process.
    """
    environment = {
        key: value for key, value in os.environ.items()
        if key != impl.SPLICEAI_BACKEND_ENV
    }
    environment.update(env)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        env=environment, capture_output=True, text=True, check=True)
    return completed.stdout.strip()


FIXTURES = pathlib.Path(__file__).parent.resolve() / "fixtures"


def test_an_import_of_the_seam_imports_no_backend() -> None:
    imported = _fresh_process(
        "import sys;"
        "from spliceai_annotator import spliceai_annotator_impl;"
        "print(sorted(m for m in sys.modules"
        " if m.startswith('spliceai_annotator.spliceai_backend')"
        " or m in ('tensorflow', 'onnxruntime', 'torch')))")

    assert imported == "[]"


@pytest.mark.parametrize("name", ONNX_BACKENDS)
def test_an_open_onnx_annotator_imports_neither_tensorflow_nor_torch(
    name: str, tmp_path: pathlib.Path,
) -> None:
    imported = _fresh_process(
        "import pathlib, sys;"
        "from gain.annotation.annotation_factory import"
        " load_pipeline_from_yaml;"
        "from gain.genomic_resources.testing import"
        " build_filesystem_test_repository;"
        "grr = build_filesystem_test_repository("
        f"pathlib.Path({str(FIXTURES)!r}));"
        "pipeline = load_pipeline_from_yaml("
        f"{a_spliceai_pipeline_yaml(name)!r}, grr,"
        f" work_dir=pathlib.Path({str(tmp_path)!r}));"
        "opened = pipeline.open();"
        "print(opened.annotators[0].backend, 'tensorflow' in sys.modules,"
        " 'torch' in sys.modules)")

    assert imported == f"{name} False False"


def test_opening_a_tensorflow_annotator_without_tensorflow_names_the_installs(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "tensorflow", None)
    monkeypatch.delitem(
        sys.modules, "spliceai_annotator.spliceai_backend_tensorflow",
        raising=False)
    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, "tensorflow")
    (annotator,) = spliceai_annotators(pipeline)

    with pytest.raises(ImportError) as raised:
        annotator.open()

    assert "mamba install gain-spliceai-annotator-tensorflow" in str(
        raised.value)
    assert "pip install gain-spliceai-annotator[tensorflow]" in str(
        raised.value)


def test_opening_a_torch_annotator_without_torch_names_the_installs(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.delitem(
        sys.modules, "spliceai_annotator.spliceai_backend_torch",
        raising=False)
    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, "torch")
    (annotator,) = spliceai_annotators(pipeline)

    with pytest.raises(ImportError) as raised:
        annotator.open()

    assert "mamba install gain-spliceai-annotator-torch" in str(raised.value)
    assert "pip install gain-spliceai-annotator[torch]" in str(raised.value)


@pytest.mark.parametrize("value", ["onnx", "ONNX", " onnx "])
def test_env_selects_the_onnx_backend(
    monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, value)
    assert impl.spliceai_backend_name() == "onnx"


def test_unknown_backend_is_rejected_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "theano")
    with pytest.raises(ValueError, match="theano"):
        impl.spliceai_backend_name()


@pytest.mark.parametrize("name", ["tensorflow", "torch", *ONNX_BACKENDS])
def test_backend_provides_the_model_runtime_interface(name: str) -> None:
    loaders = {
        "tensorflow": load_tensorflow_backend, "torch": load_torch_backend}
    backend = loaders.get(
        name, lambda: impl.load_spliceai_backend(name))()
    assert callable(backend.spliceai_load_models)
    assert callable(backend.spliceai_predict)
    assert callable(backend.spliceai_close)


def test_onnx_predicts_from_the_annotators_int8_one_hot(
    any_onnx_backend: ModuleType, any_onnx_models: list,
) -> None:
    """ONNX Runtime rejects int8 outright where TensorFlow casts silently.

    `one_hot_encode` returns int8 deliberately (the memory-cheap choice for a
    20,201 x 4 array), so the backend -- not the encoder -- owns the cast.
    """
    x = a_one_hot_window(MIN_WIDTH)
    assert x.dtype == np.int8, "premise: the annotator feeds an int8 one-hot"

    y = any_onnx_backend.spliceai_predict(any_onnx_models, x)

    # (batch, width - 10000, 3): P(neither) / P(acceptor) / P(donor).
    # Deliberately no "probabilities sum to 1" assertion: the graph ends in a
    # softmax and a mean of softmax outputs is still a simplex point, so it
    # holds for any correctly-shaped output -- including a broken ensemble.
    # What this test pins is that int8 in does not raise, at the right shape
    # and dtype; equivalence is pinned below.
    assert y.shape == (1, MIN_WIDTH - 10000, 3)
    assert y.dtype == np.float32


def test_onnx_sessions_carry_the_measured_performance_settings(
    any_onnx_models: list,
) -> None:
    """These three are load-bearing, not tuning -- see #297.

    Without them ONNX Runtime takes roughly 1.4x as long on this ensemble
    (measured; see `spliceai_session_options`). Each one looks like premature
    micro-optimisation to a reader who has not measured it, so pin them: a
    silent revert would be a performance regression no output assertion can
    see.
    """
    ort = pytest.importorskip("onnxruntime")

    for session in any_onnx_models:
        options = session.get_session_options()
        assert options.get_session_config_entry(
            "session.intra_op.allow_spinning") == "0"
        assert options.graph_optimization_level == (
            ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED)
        assert options.intra_op_num_threads == 4


def test_onnx_intra_op_threads_honour_the_env_override(
    any_onnx_backend: ModuleType, any_single_thread_onnx_models: list,
) -> None:
    """`SPLICEAI_ONNX_INTRA_OP_THREADS` sizes every session's intra-op pool.

    A single-threaded session is what makes ONNX Runtime's answers
    reproducible under load, so the override has to reach the sessions that
    `spliceai_load_models` opens, not merely a module constant. The
    fixture loads them with the variable set to 1.
    """
    assert any_single_thread_onnx_models, (
        f"{any_onnx_backend.__name__} opened no session")
    for session in any_single_thread_onnx_models:
        assert session.get_session_options().intra_op_num_threads == 1


def test_onnx_intra_op_threads_default_without_the_override(
    onnx_backend: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ONNX_INTRA_OP_THREADS_ENV, raising=False)
    assert onnx_backend.spliceai_session_options().intra_op_num_threads == (
        onnx_backend.DEFAULT_ONNX_INTRA_OP_THREADS)


@pytest.mark.parametrize("value", ["0", "-2", "four", "1.5", ""])
def test_onnx_intra_op_threads_refuse_a_non_positive_override(
    any_onnx_backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv(ONNX_INTRA_OP_THREADS_ENV, value)
    with pytest.raises(ValueError, match=ONNX_INTRA_OP_THREADS_ENV):
        any_onnx_backend.spliceai_load_models()


@pytest.mark.parametrize(
    ("width", "batch"),
    [
        # distance=0, the narrowest window.
        (MIN_WIDTH, 1),
        # distance=5000 + max_insertion_length: the widest window the
        # annotator builds, and the one the ONNX study never measured.
        (MAX_WIDTH, 1),
        # The batch path concatenates windows into a >1 batch axis; the
        # converted graph keeps that axis dynamic too.
        (MAX_WIDTH, 3),
    ],
    ids=["distance-0", "distance-5000-plus-insertion", "batched"],
)
def test_onnx_matches_tensorflow_on_the_annotators_windows(
    width: int,
    batch: int,
    onnx_backend: ModuleType,
    onnx_models: list,
    tensorflow_backend: ModuleType,
    tensorflow_models: list,
) -> None:
    """The two backends must agree far tighter than the output's resolution.

    Measured max-abs disagreement is ~2.4e-7 at every window the annotator
    actually builds (1.2e-7 at 10101, 2.4e-7 at 10301 -- the default
    distance=50 -- and at 20201), against a `delta_score` reported at two
    decimals. 1e-5 keeps a real bound (it is the differential harness's own
    DS_* tier) without pinning float noise.

    MIN_WIDTH is the exception in both directions, and not because it is
    narrow: `distance=0` yields a *single* output position, which on a random
    sequence saturates to P(neither) ~ 1. Agreement there reads 3.4e-13, but
    so does the entire signal -- the whole 4-of-5 ensemble difference is
    below this tolerance, so at that width this assertion proves little.
    `test_onnx_ensemble_is_the_full_five_models` covers that gap.
    """
    x = a_one_hot_window(width, batch=batch)

    y_onnx = onnx_backend.spliceai_predict(onnx_models, x)
    y_tensorflow = tensorflow_backend.spliceai_predict(tensorflow_models, x)

    assert y_onnx.shape == (batch, width - 10000, 3)
    assert y_onnx.shape == y_tensorflow.shape
    np.testing.assert_allclose(y_onnx, y_tensorflow, atol=1e-5)


class _RecordingSession:
    """Stand-in for an `ort.InferenceSession` that records what it is fed.

    Returns a per-row constant taken from the input, so a chunking bug that
    reorders, drops or duplicates rows shows up in the output.
    """

    def __init__(self, batch_sizes: list[int], scale: float) -> None:
        self.batch_sizes = batch_sizes
        self.scale = scale

    def get_inputs(self) -> list:
        return [SimpleNamespace(name="input")]

    def run(self, _outputs: object, feed: dict) -> list[np.ndarray]:
        x = feed["input"]
        self.batch_sizes.append(x.shape[0])
        row_id = x[:, 0, 0].astype(np.float32)
        out = np.zeros((x.shape[0], x.shape[1] - 10000, 3), np.float32)
        out[:, :, 0] = (row_id * self.scale)[:, None]
        return [out]


def test_onnx_never_hands_ort_an_unbounded_batch(
    onnx_backend: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Peak memory must not scale with the caller's batch size.

    `session.run` evaluates the whole batch axis in one graph invocation,
    where `keras.Model.predict` chunks internally. Unchunked, an ONNX pass
    costs ~55 MB per window at the default distance and ~109 MB at the widest
    -- and the annotator predicts the windows of up to
    `SpliceAIAnnotator.MAX_ALLELES_PER_PREDICTION` (500) alleles at once.
    """
    monkeypatch.setattr(
        onnx_backend, "ONNX_POSITION_BUDGET", 4 * (MIN_WIDTH + 1))
    batch_sizes: list[int] = []
    models = [_RecordingSession(batch_sizes, scale) for scale in range(1, 6)]
    x = np.zeros((10, MIN_WIDTH, 4), np.int8)
    x[:, 0, 0] = np.arange(10, dtype=np.int8)

    y = onnx_backend.spliceai_predict(models, x)

    assert max(batch_sizes) <= 4, (
        f"ORT was handed a batch of {max(batch_sizes)} rows at width "
        f"{MIN_WIDTH}; the budget allows 4")
    # Rows must survive chunking in order, unduplicated: each row's value is
    # its own index times the mean of the five models' scales.
    np.testing.assert_allclose(
        y[:, 0, 0], np.arange(10) * np.mean(range(1, 6)))


def test_onnx_fused_never_hands_ort_an_unbounded_batch(
    onnx_backend: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fused path chunks its one session as the five-session path does.

    The budget is patched on `spliceai_backend_onnx`, the one module that
    owns it: the fused path reads it from there on every call.
    """
    fused_backend = impl.load_spliceai_backend("onnx-fused")
    monkeypatch.setattr(
        onnx_backend, "ONNX_POSITION_BUDGET", 4 * (MIN_WIDTH + 1))
    batch_sizes: list[int] = []
    x = np.zeros((10, MIN_WIDTH, 4), np.int8)
    x[:, 0, 0] = np.arange(10, dtype=np.int8)

    y = fused_backend.spliceai_predict(
        [_RecordingSession(batch_sizes, 1.0)], x)

    assert max(batch_sizes) <= 4, (
        f"ORT was handed a batch of {max(batch_sizes)} rows at width "
        f"{MIN_WIDTH}; the budget allows 4")
    # Rows must survive chunking in order, unduplicated: the one session
    # returns each row's own index.
    np.testing.assert_allclose(y[:, 0, 0], np.arange(10))


def test_onnx_chunking_does_not_change_results(
    onnx_backend: ModuleType,
    any_onnx_backend: ModuleType,
    any_single_thread_onnx_models: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chunking is a memory device, not a numerical one.

    Rows of the batch axis are independent, so splitting them across `run`
    calls must reproduce the single-invocation result exactly -- including
    when the batch is not a multiple of the chunk size (5 rows, 2 per run).

    The sessions have 1 intra-op thread: a pool of more than one thread is
    not bitwise reproducible under CPU contention (see
    `spliceai_session_options`), and exact equality needs a reproducible
    session. A tolerance instead would hide a real chunking defect.
    """
    models = any_single_thread_onnx_models
    for session in models:
        assert session.get_session_options().intra_op_num_threads == 1
    x = a_one_hot_window(MIN_WIDTH, batch=5)

    monkeypatch.setattr(
        onnx_backend, "ONNX_POSITION_BUDGET", 1024 * MIN_WIDTH)
    unchunked = any_onnx_backend.spliceai_predict(models, x)
    monkeypatch.setattr(
        onnx_backend, "ONNX_POSITION_BUDGET", 2 * MIN_WIDTH)
    chunked = any_onnx_backend.spliceai_predict(models, x)

    assert chunked.shape == unchunked.shape == (5, 1, 3)
    np.testing.assert_array_equal(chunked, unchunked)


def test_onnx_ensemble_is_the_full_five_models(
    onnx_backend: ModuleType,
    onnx_models: list,
    tensorflow_backend: ModuleType,
    tensorflow_models: list,
) -> None:
    """Pin that the ONNX backend averages all five models, not a subset.

    The equivalence bound above is not enough on its own: at a *narrow*
    window a random one-hot sequence saturates every ensemble member to
    ~P(neither)=1, the members then agree with each other well inside 1e-5,
    and a backend that silently ran four models -- or one -- stays green.
    (The sibling `test_onnx_equivalence.py` documents the same trap for the
    .h5 -> .onnx conversion and defends against it the same way.)

    Run at MAX_WIDTH deliberately. At MIN_WIDTH the whole 4-of-5 signal is
    5.96e-08 -- exactly half a float32 ulp at 1.0, one representable step --
    so asserting a margin over it would demand the two backends agree to
    *zero* ulps and would fail on a correct ensemble the first time a
    different CPU or ORT build moved the last bit. Here the ensemble is not
    saturated: dropping a member moves the output by ~2.2e-02 against a
    backend disagreement of ~2.4e-07, a margin of ~9e4x. 100x is asserted,
    floored at 2 ulp so the check cannot degenerate into bit-exactness.
    """
    x = a_one_hot_window(MAX_WIDTH)
    reference = tensorflow_backend.spliceai_predict(tensorflow_models, x)
    own = max(
        float(np.max(np.abs(
            onnx_backend.spliceai_predict(onnx_models, x) - reference))),
        2 * float(np.spacing(np.float32(1.0))),
    )

    for dropped in range(len(onnx_models)):
        subset = [m for i, m in enumerate(onnx_models) if i != dropped]
        degraded = np.max(np.abs(
            onnx_backend.spliceai_predict(subset, x) - reference))
        assert own < degraded / 100, (
            f"dropping model {dropped} moves the output by only {degraded:.2e} "
            f"against the full ensemble's {own:.2e} -- the equivalence check "
            f"cannot tell a degraded ensemble from the real one")


# A single ORT invocation costs a steady ~5.4 KB per sequence position, so
# this ceiling is what "the shipped budget bounds memory" means in practice:
# ~0.6 GB, the plateau the TensorFlow backend reaches at any batch size.
MAX_POSITIONS_PER_RUN = 100_000


@pytest.mark.parametrize("width", [MIN_WIDTH, MAX_WIDTH])
@pytest.mark.parametrize("name", ONNX_BACKENDS)
def test_shipped_budget_bounds_what_ort_is_asked_to_do(
    onnx_backend: ModuleType, name: str, width: int,
) -> None:
    """Exercise `ONNX_POSITION_BUDGET` itself, not a patched stand-in.

    The tests around this one patch the budget to drive the chunking
    mechanism. That leaves the shipped *value* -- the entire substance of the
    memory fix -- unasserted: raising it back to something unbounded restores
    the original defect with the whole suite still green. This test reads the
    module constant.
    """
    assert onnx_backend.ONNX_POSITION_BUDGET // width >= 1, (
        f"budget {onnx_backend.ONNX_POSITION_BUDGET} cannot fit even one "
        f"window of width {width}")
    batch_sizes: list[int] = []
    sessions = 5 if name == "onnx" else 1
    models = [
        _RecordingSession(batch_sizes, scale)
        for scale in range(1, sessions + 1)]
    # Sized off the ceiling, not off the budget: a batch that would breach
    # MAX_POSITIONS_PER_RUN in one run if the backend did not chunk -- while
    # staying small enough that an unbounded budget fails the assertion
    # rather than exhausting the machine.
    rows = MAX_POSITIONS_PER_RUN // width + 2
    x = np.zeros((rows, width, 4), np.int8)

    impl.load_spliceai_backend(name).spliceai_predict(models, x)

    assert max(batch_sizes) * width <= MAX_POSITIONS_PER_RUN, (
        f"one ORT run covered {max(batch_sizes) * width} positions at width "
        f"{width}; the shipped budget must keep it under "
        f"{MAX_POSITIONS_PER_RUN}")


class _RecordingModel:
    """Stand-in for a Keras model that records the chunk size it is told to.

    The asymmetry with `_RecordingSession` is the point. The ONNX backend
    chunks the batch axis itself, so there the recorded number is the batch
    ORT actually saw. Keras chunks *internally*, so all the TensorFlow
    backend owns -- and all this can observe -- is the `batch_size` argument
    it passes.
    """

    def __init__(self, batch_sizes: list, scale: float) -> None:
        self.batch_sizes = batch_sizes
        self.scale = scale

    def predict(
        self,
        x: np.ndarray,
        batch_size: int | None = None,
        verbose: int | str = 0,
    ) -> np.ndarray:
        self.batch_sizes.append(batch_size)
        row_id = x[:, 0, 0].astype(np.float32)
        out = np.zeros((x.shape[0], x.shape[1] - 10000, 3), np.float32)
        out[:, :, 0] = (row_id * self.scale)[:, None]
        return out


def test_tensorflow_predict_is_given_an_explicit_batch_size(
    tensorflow_backend: ModuleType,
) -> None:
    """Leaving `batch_size` unset is the defect #427 fixes.

    An unset `batch_size` is not a neutral default -- it is the instruction
    that makes Keras chunk at 32, which the sweep in
    `scripts/measure_tf_batch_size.py` measured at ~2.1x the cost of the
    plateau at both the default window and the widest.

    This pins only that the argument is passed; a backend hardcoding 32
    would still satisfy it. What the value has to be is
    `test_tensorflow_chunk_follows_the_window_width`, below.
    """
    batch_sizes: list = []
    models = [_RecordingModel(batch_sizes, scale) for scale in range(1, 6)]
    x = np.zeros((8, MIN_WIDTH, 4), np.int8)

    tensorflow_backend.spliceai_predict(models, x)

    assert len(batch_sizes) == 5, (
        f"expected one predict per ensemble member, got {len(batch_sizes)}")
    assert None not in batch_sizes, (
        "the backend left batch_size unset, which is exactly how Keras is "
        "told to fall back to its own default of 32")


@pytest.mark.parametrize(("width", "expected_rows"), [
    # 65536 // 10001 and 65536 // 20201. Spelled as literals rather than
    # recomputed from the constant: an expression mirroring the source would
    # follow the backend wherever it went, including off the plateau.
    (MIN_WIDTH, 6),
    (MAX_WIDTH, 3),
])
def test_tensorflow_chunk_follows_the_window_width(
    tensorflow_backend: ModuleType, width: int, expected_rows: int,
) -> None:
    """The chunk is a position budget, so its row count halves as width does.

    This is what a plain row count cannot do. The sweep behind
    `TENSORFLOW_POSITION_BUDGET` found the cost curve identical at both
    widths when indexed by positions and a factor of two apart when indexed
    by rows, so a constant that did not track the width would be right at one
    end and wrong at the other.
    """
    batch_sizes: list = []
    models = [_RecordingModel(batch_sizes, scale) for scale in range(1, 6)]
    x = np.zeros((8, width, 4), np.int8)

    tensorflow_backend.spliceai_predict(models, x)

    assert set(batch_sizes) == {expected_rows}, (
        f"at width {width} the backend asked Keras for {set(batch_sizes)} "
        f"rows per chunk; the shipped budget "
        f"({tensorflow_backend.TENSORFLOW_POSITION_BUDGET}) allows "
        f"{expected_rows}")


# The widest window the annotator can construct, as opposed to the widest a
# *default* deployment builds (MAX_WIDTH): `distance` clamps at 5000 and
# `max_insertion_length` at 2000, so `_batch_width` tops out here.
WIDEST_BUILDABLE_WINDOW = 22001

# The sweep behind `TENSORFLOW_POSITION_BUDGET` measured a plateau flat to
# ~2% from ~40k positions to ~81k, and a knee past ~162k. Below ~40k it
# measured nothing at all, so a width that fell under this would be running
# on an extrapolation rather than on the evidence.
PLATEAU_FLOOR_POSITIONS = 40_000


def test_shipped_budget_keeps_every_buildable_window_on_the_plateau(
    tensorflow_backend: ModuleType,
) -> None:
    """Exercise the shipped constant across the whole reachable width range.

    The tests around this one check two widths and patch the budget to drive
    the mechanism. Neither says the *value* suits every window in between --
    and the quantity that matters, ``rows x width``, moves non-monotonically
    with width because the row count is an integer division: it collapses at
    each divisor boundary. The worst case is a width just under one, which is
    not a width anyone would think to parametrize.
    """
    budget: int = tensorflow_backend.TENSORFLOW_POSITION_BUDGET

    def positions(width: int) -> int:
        return max(1, budget // width) * width

    worst_width = min(
        range(MIN_WIDTH, WIDEST_BUILDABLE_WINDOW + 1), key=positions)
    worst_positions = positions(worst_width)

    assert worst_positions >= PLATEAU_FLOOR_POSITIONS, (
        f"a window of width {worst_width} gets "
        f"{max(1, budget // worst_width)} rows per chunk, i.e. "
        f"{worst_positions} positions -- below the {PLATEAU_FLOOR_POSITIONS} "
        f"the sweep behind the budget actually measured")
    assert worst_positions <= budget, (
        f"width {worst_width} exceeds the budget it is derived from")


def test_tensorflow_chunk_never_falls_to_zero(
    tensorflow_backend: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A window wider than the whole budget still asks for one row.

    The budget is patched below one window because no *width* can reach this
    branch: the widest the annotator builds is 22001 and 65536 // 22001 is 2.
    What the floor guards is a future change to the constant -- drop it below
    a window and the backend would ask Keras for `batch_size=0`, which it
    rejects outright rather than reading as "no chunking".
    """
    monkeypatch.setattr(
        tensorflow_backend, "TENSORFLOW_POSITION_BUDGET", MIN_WIDTH - 1)
    batch_sizes: list = []
    models = [_RecordingModel(batch_sizes, scale) for scale in range(1, 6)]
    x = np.zeros((2, MIN_WIDTH, 4), np.int8)

    tensorflow_backend.spliceai_predict(models, x)

    assert set(batch_sizes) == {1}, (
        f"a budget below one window gave batch_size {set(batch_sizes)}; "
        f"0 is what Keras refuses")


def test_tensorflow_chunking_does_not_change_results(
    tensorflow_backend: ModuleType,
    tensorflow_models: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chunking is a throughput device, not a numerical one.

    Deliberately `allclose` and not `array_equal`, unlike the ONNX sibling.
    TensorFlow's batched path is not bitwise reproducible -- #1275 measured
    ~4e-11 between repeat calls and *between batch positions*, so re-chunking
    moves the last bits by construction. Checked rather than assumed: at
    `atol=0` this test fails, and the two arms here differ by up to 9.3e-10
    (at a value of 8.4e-03, 9 of 15 elements).

    1e-7 is therefore ~100x above the observed drift, so it will not flake,
    and ~100x below the corpus's own `FLOAT_TOL` of 1e-5. It stays tight
    enough to catch a real chunking bug by orders of magnitude: a dropped,
    duplicated or reordered row moves a score by O(0.1), not O(1e-9).
    """
    x = a_one_hot_window(MIN_WIDTH, batch=5)

    monkeypatch.setattr(
        tensorflow_backend, "TENSORFLOW_POSITION_BUDGET", 1024 * MIN_WIDTH)
    unchunked = tensorflow_backend.spliceai_predict(tensorflow_models, x)
    monkeypatch.setattr(
        tensorflow_backend, "TENSORFLOW_POSITION_BUDGET", 2 * MIN_WIDTH)
    chunked = tensorflow_backend.spliceai_predict(tensorflow_models, x)

    assert chunked.shape == unchunked.shape == (5, 1, 3)
    np.testing.assert_allclose(chunked, unchunked, atol=1e-7)


# The `backend:` key of the annotator config (#2608).


@pytest.mark.parametrize(
    ("width", "batch"),
    [(MIN_WIDTH, 1), (MAX_WIDTH, 1), (MAX_WIDTH, 3)],
    ids=["distance-0", "distance-5000-plus-insertion", "batched"],
)
def test_torch_matches_onnx_on_the_annotators_windows(
    width: int,
    batch: int,
    onnx_backend: ModuleType,
    onnx_models: list,
    torch_backend: ModuleType,
    torch_models: list,
) -> None:
    """The ``torch`` backend agrees with ``onnx`` to the DS_* tolerance.

    Both derive from the ``.h5`` files. The measured disagreement is at most
    about 3e-7 at these windows. The bound is the 1e-5 of
    `test_onnx_matches_tensorflow_on_the_annotators_windows`.
    """
    x = a_one_hot_window(width, batch=batch)

    y_torch = torch_backend.spliceai_predict(torch_models, x)
    y_onnx = onnx_backend.spliceai_predict(onnx_models, x)

    assert y_torch.shape == (batch, width - 10000, 3)
    assert y_torch.dtype == np.float32
    np.testing.assert_allclose(y_torch, y_onnx, atol=1e-5)


class _RecordingModule:
    """Stand-in for a loaded ``.pt`` module that records what it is fed.

    Returns a per-row constant taken from the input, so a chunking bug that
    reorders, drops or duplicates rows shows up in the output.
    """

    def __init__(self, batch_sizes: list[int], scale: float) -> None:
        self.batch_sizes = batch_sizes
        self.scale = scale

    def parameters(self) -> Iterator[object]:
        """One CPU tensor: `spliceai_predict` reads the device off it."""
        import torch  # pylint: disable=import-outside-toplevel

        yield torch.zeros(1)

    def __call__(self, x: object) -> object:
        import torch  # pylint: disable=import-outside-toplevel

        assert isinstance(x, torch.Tensor)
        assert x.dtype == torch.float32
        self.batch_sizes.append(x.shape[0])
        out = torch.zeros((x.shape[0], x.shape[1] - 10000, 3))
        out[:, :, 0] = (x[:, 0, 0] * self.scale)[:, None]
        return out


def test_torch_never_hands_a_model_an_unbounded_batch(
    torch_backend: ModuleType,
) -> None:
    """Each call of a model gets at most `TORCH_POSITION_BUDGET` positions."""
    width = 10301
    batch_sizes: list[int] = []
    models = [_RecordingModule(batch_sizes, scale) for scale in range(1, 6)]
    x = np.zeros((13, width, 4), np.int8)
    x[:, 0, 0] = np.arange(13, dtype=np.int8)

    y = torch_backend.spliceai_predict(models, x)

    rows_per_call = torch_backend.TORCH_POSITION_BUDGET // width
    assert rows_per_call == 6
    assert batch_sizes == [6] * 5 + [6] * 5 + [1] * 5
    # Rows must survive chunking in order, unduplicated: each row's value is
    # its own index times the mean of the five models' scales.
    np.testing.assert_allclose(
        y[:, 0, 0], np.arange(13) * np.mean(range(1, 6)))


def test_torch_chunking_does_not_change_results(
    torch_backend: ModuleType,
    torch_models: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chunks of two rows give the result of one call of five rows.

    PyTorch picks its CPU kernels by the batch size, so the two results
    differ in the last bits: about 3e-9 measured. The bound of 1e-7 is far
    below the DS_* tolerance, and a chunk that drops or mixes rows moves a
    probability by far more.
    """
    x = a_one_hot_window(MIN_WIDTH + 200, batch=5)

    monkeypatch.setattr(
        torch_backend, "TORCH_POSITION_BUDGET", 1024 * x.shape[1])
    unchunked = torch_backend.spliceai_predict(torch_models, x)
    monkeypatch.setattr(
        torch_backend, "TORCH_POSITION_BUDGET", 2 * x.shape[1])
    chunked = torch_backend.spliceai_predict(torch_models, x)

    assert chunked.shape == unchunked.shape == (5, 201, 3)
    np.testing.assert_allclose(chunked, unchunked, atol=1e-7)


def a_spliceai_pipeline_yaml(*backends: str | None) -> str:
    """One annotator for each entry; ``None`` leaves the key out.

    Each annotator names its `DS_MAX` after its position, so that two
    annotators fit in one pipeline.
    """
    annotators = []
    for index, backend in enumerate(backends):
        key = "" if backend is None else f"    backend: {backend}\n"
        annotators.append(
            "- spliceai_annotator:\n"
            "    genome: hg19/genome_10\n"
            "    gene_models: hg19/gene_models_small\n"
            f"{key}"
            "    attributes:\n"
            "    - source: DS_MAX\n"
            f"      name: ds_max_{index}\n")
    return "".join(annotators)


def a_spliceai_pipeline(
    grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    *backends: str | None,
) -> AnnotationPipeline:
    return load_pipeline_from_yaml(
        a_spliceai_pipeline_yaml(*backends), grr, work_dir=tmp_path)


def spliceai_annotators(
    pipeline: AnnotationPipeline,
) -> list[SpliceAIAnnotator]:
    return [
        cast(SpliceAIAnnotator, annotator)
        for annotator in pipeline.annotators]


def test_the_backend_key_wins_over_the_environment(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx")

    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, "onnx-fused")

    (annotator,) = spliceai_annotators(pipeline)
    assert annotator.backend == "onnx-fused"


def test_an_annotator_without_the_key_uses_the_environment(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx-fused")

    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, None)

    (annotator,) = spliceai_annotators(pipeline)
    assert annotator.backend == "onnx-fused"


def test_an_annotator_without_the_key_or_the_environment_runs_onnx(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(impl.SPLICEAI_BACKEND_ENV, raising=False)

    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, None)

    (annotator,) = spliceai_annotators(pipeline)
    assert annotator.backend == "onnx"


def test_an_unknown_backend_key_is_rejected_when_the_annotator_is_built(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    # The pipeline wraps the `ValueError` of the annotator in its own error.
    with pytest.raises(AnnotationConfigurationError) as raised:
        a_spliceai_pipeline(spliceai_grr, tmp_path, "theano")

    error = raised.value.__cause__
    assert isinstance(error, ValueError)
    assert "'theano'" in str(error)
    assert "['onnx', 'onnx-fused', 'tensorflow', 'torch']" in str(error)


# An acceptor variant of TUBB8 in the fixture GRR, with a DS_MAX far from 0.
ACCEPTOR_VARIANT = VCFAllele("10", 94077, "A", "C")


def ds_max_of(
    grr: GenomicResourceRepo, tmp_path: pathlib.Path, backend: str,
) -> float:
    """The DS_MAX of `ACCEPTOR_VARIANT` from a one-annotator pipeline."""
    pipeline = a_spliceai_pipeline(grr, tmp_path / backend, backend)
    with pipeline.open() as opened:
        result = opened.annotate(ACCEPTOR_VARIANT)
    return cast(float, result["ds_max_0"])


def spy_on_predict(
    backend: str, monkeypatch: pytest.MonkeyPatch,
) -> list[list]:
    """Record the models of each `spliceai_predict` call of ``backend``."""
    module = impl.load_spliceai_backend(backend)
    predict = module.spliceai_predict
    calls: list[list] = []

    def spy(models: list, x: np.ndarray) -> np.ndarray:
        calls.append(models)
        return cast(np.ndarray, predict(models, x))

    monkeypatch.setattr(module, "spliceai_predict", spy)
    return calls


def test_two_backends_run_in_one_pipeline(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = a_spliceai_pipeline(
        spliceai_grr, tmp_path / "both", "onnx", "onnx-fused")

    onnx_calls = spy_on_predict("onnx", monkeypatch)
    fused_calls = spy_on_predict("onnx-fused", monkeypatch)

    with pipeline.open() as opened:
        result = opened.annotate(ACCEPTOR_VARIANT)

    # Each module predicts only with the models of its own backend, so an
    # annotator that predicts through the wrong module fails here.
    assert onnx_calls
    assert fused_calls
    assert all(
        models is impl.spliceai_models("onnx") for models in onnx_calls)
    assert all(
        models is impl.spliceai_models("onnx-fused") for models in fused_calls)
    assert result["ds_max_0"] == pytest.approx(
        ds_max_of(spliceai_grr, tmp_path, "onnx"), abs=1e-9)
    assert result["ds_max_1"] == pytest.approx(
        ds_max_of(spliceai_grr, tmp_path, "onnx-fused"), abs=1e-9)
    assert result["ds_max_0"] > 0.1


def test_a_torch_annotator_scores_as_an_onnx_annotator_does(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    load_torch_backend()

    ds_max = ds_max_of(spliceai_grr, tmp_path, "torch")

    assert ds_max > 0.1
    assert ds_max == pytest.approx(
        ds_max_of(spliceai_grr, tmp_path, "onnx"), abs=1e-5)


def test_annotators_of_one_backend_share_one_set_of_models(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = a_spliceai_pipeline(
        spliceai_grr, tmp_path, "onnx-fused", "onnx-fused")
    calls = spy_on_predict("onnx-fused", monkeypatch)

    with pipeline.open() as opened:
        opened.annotate(ACCEPTOR_VARIANT)

    shared = impl.spliceai_models("onnx-fused")
    assert len(calls) >= 2
    assert all(models is shared for models in calls)


def test_the_close_of_one_annotator_leaves_the_other_able_to_annotate(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    expected = ds_max_of(spliceai_grr, tmp_path, "onnx-fused")
    pipeline = a_spliceai_pipeline(
        spliceai_grr, tmp_path / "pair", "onnx-fused", "onnx-fused")
    first, second = spliceai_annotators(pipeline)
    first.open()
    second.open()

    first.close()
    try:
        result = second.annotate(ACCEPTOR_VARIANT, {})
    finally:
        second.close()

    assert result["ds_max_1"] == pytest.approx(expected, abs=1e-9)


def test_concurrent_first_opens_of_one_backend_load_one_set_of_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The web API opens pipelines from several loader threads, so two
    # annotators of one backend can ask for its models at the same time.
    loads: list[list] = []

    def slow_load() -> list:
        models: list = [object()]
        loads.append(models)
        time.sleep(0.2)
        return models

    fake_backend = SimpleNamespace(spliceai_load_models=slow_load)
    monkeypatch.setattr(impl, "_LOADED_MODELS", {})
    monkeypatch.setattr(
        impl, "load_spliceai_backend", lambda _name: fake_backend)
    start = threading.Barrier(2)

    def first_open() -> list:
        start.wait(timeout=5)
        return impl.spliceai_models("onnx")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first_open) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]

    assert len(loads) == 1
    assert results[0] is results[1] is loads[0]


def test_the_session_guard_fails_an_open_that_ignores_the_environment(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The annotator resolves its backend when it is built, so a variable that
    # changes before the open leaves it on another backend than requested.
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx")
    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, None)
    (annotator,) = spliceai_annotators(pipeline)
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx-fused")

    with pytest.raises(AssertionError, match="SPLICEAI_BACKEND='onnx-fused'"):
        annotator.open()

    assert not annotator.is_open()


def test_the_session_guard_passes_an_annotator_with_the_key(
    spliceai_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx")
    pipeline = a_spliceai_pipeline(spliceai_grr, tmp_path, "onnx-fused")
    (annotator,) = spliceai_annotators(pipeline)

    annotator.open()
    try:
        assert annotator.backend == "onnx-fused"
    finally:
        annotator.close()
