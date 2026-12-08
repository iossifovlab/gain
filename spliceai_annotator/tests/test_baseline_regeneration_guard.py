# pylint: disable=C0114,C0116
"""The baselines are TensorFlow ground truth; regeneration refuses ONNX.

The default backend is ONNX, so a plain run of a regenerate script would
otherwise rewrite the ground truth from the runtime it checks.
"""
from types import ModuleType

import pytest

from spliceai_annotator import spliceai_annotator_impl as impl
from tests.corpus import regenerate_baseline, regenerate_baseline_extra
from tests.corpus.pipeline_config import require_tensorflow_backend

SCRIPTS = pytest.mark.parametrize(
    "script", [regenerate_baseline, regenerate_baseline_extra],
    ids=["baseline", "baseline_extra"])


class Annotated(Exception):
    """Raised in place of the annotation, once the backend check passed."""


def stop_at_the_annotation(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def annotate(*_: object) -> None:
        raise Annotated

    for name in ("annotate_corpus", "annotate_extra"):
        monkeypatch.setattr(script, name, annotate, raising=False)


@SCRIPTS
@pytest.mark.parametrize("backend", ["onnx", "onnx-fused"])
def test_regeneration_refuses_a_pipeline_that_resolves_to_onnx(
    script: ModuleType, backend: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, backend)
    stop_at_the_annotation(script, monkeypatch)

    with pytest.raises(SystemExit) as refused:
        script.main()

    assert "SPLICEAI_BACKEND=tensorflow" in str(refused.value)
    assert repr(backend) in str(refused.value)


@SCRIPTS
def test_regeneration_refuses_a_pipeline_without_the_environment(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(impl.SPLICEAI_BACKEND_ENV, raising=False)
    stop_at_the_annotation(script, monkeypatch)

    with pytest.raises(SystemExit):
        script.main()


@SCRIPTS
def test_regeneration_accepts_a_pipeline_that_resolves_to_tensorflow(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "tensorflow")
    stop_at_the_annotation(script, monkeypatch)

    with pytest.raises(Annotated):
        script.main()


def a_pipeline_yaml_with_the_key(backend: str) -> str:
    return (
        "- spliceai_annotator:\n"
        "    genome: hg19/genome_10\n"
        "    gene_models: hg19/gene_models_small\n"
        f"    backend: {backend}\n")


def test_regeneration_refuses_a_key_that_overrides_tensorflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "tensorflow")

    with pytest.raises(SystemExit) as refused:
        require_tensorflow_backend(a_pipeline_yaml_with_the_key("onnx"))

    assert "'onnx'" in str(refused.value)


def test_regeneration_accepts_a_key_that_chooses_tensorflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(impl.SPLICEAI_BACKEND_ENV, "onnx")

    require_tensorflow_backend(a_pipeline_yaml_with_the_key("tensorflow"))
