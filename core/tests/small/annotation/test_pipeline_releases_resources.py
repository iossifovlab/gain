# W0621: a test takes a fixture by name. C0116: the test names say what holds.
# pylint: disable=W0621,C0116
"""A dropped pipeline is freed, with its gene models and chains.

Each test turns the cyclic garbage collector off: the release comes from
the last reference, not from a collection.
"""
import copy
import gc
import importlib
import importlib.metadata
import pathlib
import pickle  # ruff: ignore[suspicious-pickle-import] -- own data only
import weakref
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from gain.annotation import annotation_factory
from gain.annotation.annotation_factory import (
    get_available_annotator_types,
    load_pipeline_from_yaml,
)
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.genomic_resources import liftover_chain
from gain.genomic_resources.cached_repository import GenomicResourceCachedRepo
from gain.genomic_resources.fsspec_protocol import FsspecReadWriteProtocol
from gain.genomic_resources.gene_models import gene_models_factory
from gain.genomic_resources.memo import Memo
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.gene_models_builder import a_gene_models
from gain.genomic_resources.testing.liftover_chain_builder import (
    a_liftover_chain,
)
from gain.genomic_resources.testing.reference_genome_builder import (
    a_reference_genome,
)
from gain.genomic_resources.testing.table_score_builder import (
    a_position_score,
)

OpenPipeline = Callable[[str], AnnotationPipeline]


@pytest.fixture
def no_cyclic_gc() -> Iterator[None]:
    """Collect the garbage of earlier tests, then turn the collector off."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture
def grr(tmp_path: pathlib.Path) -> GenomicResourceRepo:
    genome = a_reference_genome().with_chromosome("chr1", "ACGT" * 50)
    return a_grr() \
        .with_resource("genome", genome) \
        .with_resource("genes", a_gene_models()) \
        .with_resource("chain", a_liftover_chain()) \
        .build_repo(tmp_path / "grr")


@pytest.fixture
def open_pipeline(
    grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> OpenPipeline:
    def build(config: str) -> AnnotationPipeline:
        return load_pipeline_from_yaml(
            config, grr, work_dir=tmp_path / "work").open()
    return build


@pytest.mark.usefixtures("no_cyclic_gc")
@pytest.mark.parametrize("config, attribute, memo", [
    pytest.param(
        "- effect_annotator: {gene_models: genes, genome: genome}",
        "gene_models", gene_models_factory._RESOURCE_CACHE,
        id="effect_annotator"),
    pytest.param(
        "- simple_effect_annotator: {gene_models: genes}",
        "gene_models", gene_models_factory._RESOURCE_CACHE,
        id="simple_effect_annotator"),
    pytest.param(
        "- liftover_annotator: "
        "{chain: chain, source_genome: genome, target_genome: genome}",
        "chain", liftover_chain._INMEMORY_CACHE,
        id="liftover_annotator"),
])
def test_the_last_dropped_pipeline_releases_the_shared_object(
    open_pipeline: OpenPipeline, config: str, attribute: str, memo: Memo,
) -> None:
    before = len(memo)

    first, second = open_pipeline(config), open_pipeline(config)
    shared = getattr(first.annotators[0], attribute) \
        is getattr(second.annotators[0], attribute)
    both_open = len(memo) - before
    first.close()
    del first
    one_open = len(memo) - before
    second.close()
    del second
    none_open = len(memo) - before

    assert shared
    assert (both_open, one_open, none_open) == (1, 1, 0)


@pytest.mark.usefixtures("no_cyclic_gc")
def test_an_annotator_outlives_its_pipeline_without_holding_it(
    open_pipeline: OpenPipeline,
) -> None:
    pipeline = open_pipeline("- simple_effect_annotator: {gene_models: genes}")
    annotator = pipeline.annotators[0]
    held_by_the_test = annotator.pipeline is pipeline

    pipeline.close()
    del pipeline

    assert held_by_the_test
    assert annotator.pipeline is None


@pytest.fixture
def score_grr(tmp_path: pathlib.Path) -> GenomicResourceRepo:
    """Hold one position score whose table reads a chrom mapping file."""
    score = a_position_score() \
        .with_score("s", "float") \
        .with_chrom_mapping_file(chr1="1") \
        .with_data("""
            chrom  pos_begin  s
            1      1          0.5
        """)
    return a_grr().with_resource("score", score).build_repo(tmp_path / "grr")


@pytest.mark.usefixtures("no_cyclic_gc")
def test_a_dropped_pipeline_that_read_a_mapping_file_is_freed(
    score_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    pipeline = load_pipeline_from_yaml(
        "- position_score: score", score_grr, work_dir=tmp_path / "work")
    pipeline.open()
    ref = weakref.ref(pipeline)

    pipeline.close()
    del pipeline

    assert ref() is None


@pytest.mark.usefixtures("no_cyclic_gc")
def test_a_dropped_pipeline_whose_download_was_retried_is_freed(
    score_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    download = FsspecReadWriteProtocol._download_resource_file
    failures = [ConnectionResetError("simulated drop")]

    def flaky_download(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return download(*args, **kwargs)

    monkeypatch.setattr(
        FsspecReadWriteProtocol, "_download_resource_file", flaky_download)
    monkeypatch.setattr(
        "gain.genomic_resources.fsspec_protocol.time.sleep", lambda _: None)
    cached = GenomicResourceCachedRepo(score_grr, str(tmp_path / "cache"))
    pipeline = load_pipeline_from_yaml(
        "- position_score: score", cached, work_dir=tmp_path / "work")
    pipeline.open()
    ref = weakref.ref(pipeline)

    pipeline.close()
    del pipeline

    assert not failures
    assert ref() is None


class _PluginThatLeavesACycle:
    """An entry point whose load keeps an exception it caught in a cycle."""

    name = "plugin_that_leaves_a_cycle"

    def load(self) -> Callable[..., None]:
        try:
            importlib.import_module("an_optional_dependency_that_is_missing")
        except ImportError as exc:
            # The traceback of the exception holds this frame, and the local
            # holds the exception.
            kept = exc
            assert kept.__traceback__ is not None
        return lambda *_: None


@pytest.fixture
def plugin_that_leaves_a_cycle(monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the next build load one fake plugin, and return its name."""
    # The real plugins load first: the pipeline needs `position_score`.
    get_available_annotator_types()
    plugin = _PluginThatLeavesACycle()
    entry_points = importlib.metadata.entry_points

    def fake_entry_points(**params: Any) -> Any:
        if params == {"group": "gain.annotation.annotators"}:
            return [plugin]
        return entry_points(**params)

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)
    monkeypatch.setattr(
        annotation_factory, "_ANNOTATOR_FACTORY_REGISTRY",
        dict(annotation_factory._ANNOTATOR_FACTORY_REGISTRY))
    monkeypatch.setattr(annotation_factory, "_EXTENTIONS_LOADED", False)
    return plugin.name


@pytest.mark.usefixtures("no_cyclic_gc")
def test_the_pipeline_whose_build_loads_the_plugins_is_freed(
    plugin_that_leaves_a_cycle: str,
    score_grr: GenomicResourceRepo, tmp_path: pathlib.Path,
) -> None:
    pipeline = load_pipeline_from_yaml(
        "- position_score: score", score_grr, work_dir=tmp_path / "work")
    pipeline.open()
    ref = weakref.ref(pipeline)

    pipeline.close()
    del pipeline

    assert plugin_that_leaves_a_cycle \
        in annotation_factory._ANNOTATOR_FACTORY_REGISTRY
    assert ref() is None


def test_the_pipeline_of_an_annotator_can_be_replaced_and_removed(
    open_pipeline: OpenPipeline,
) -> None:
    config = "- simple_effect_annotator: {gene_models: genes}"
    first, second = open_pipeline(config), open_pipeline(config)
    annotator = first.annotators[0]

    annotator.pipeline = second
    replaced = annotator.pipeline is second
    annotator.pipeline = None

    assert replaced
    assert annotator.pipeline is None


def _pickle_round_trip(pipeline: AnnotationPipeline) -> AnnotationPipeline:
    restored: AnnotationPipeline = pickle.loads(pickle.dumps(pipeline))
    return restored


@pytest.mark.parametrize("duplicate", [
    pytest.param(_pickle_round_trip, id="pickle"),
    pytest.param(copy.deepcopy, id="deepcopy"),
])
def test_the_annotators_of_a_copied_pipeline_belong_to_the_copy(
    tmp_path: pathlib.Path,
    duplicate: Callable[[AnnotationPipeline], AnnotationPipeline],
) -> None:
    score = a_position_score() \
        .with_score("s", "float") \
        .with_data("""
            chrom  pos_begin  s
            chr1   1          0.5
        """)
    repo = a_grr().with_resource("s", score).build_repo(tmp_path / "scores")
    original = load_pipeline_from_yaml(
        "- position_score: s", repo, work_dir=tmp_path / "work")

    duplicated = duplicate(original)

    assert duplicated is not original
    assert duplicated.annotators[0].pipeline is duplicated
    assert original.annotators[0].pipeline is original
