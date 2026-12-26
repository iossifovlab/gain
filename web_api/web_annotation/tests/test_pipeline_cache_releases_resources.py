# W0621: a test takes a fixture by name. C0116: the test names say what holds.
# pylint: disable=W0621,C0116
"""The gene models of a pipeline go when the pipeline leaves the cache.

The gene-models memo holds its objects by weak reference, so an entry
stays only while a pipeline holds the gene models. These tests turn the
cyclic garbage collector off: a reference that the cache or its executor
keeps then shows as an entry that never goes.
"""
import gc
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from gain.genomic_resources.gene_models import gene_models_factory
from gain.genomic_resources.gene_models.gene_models import GeneModels
from gain.genomic_resources.memo import Memo
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline
from web_annotation.tests.test_validation_cache import FakeClock

GENES_CONFIG = """
- effect_annotator:
    gene_models: t4c8/t4c8_genes
    genome: t4c8/t4c8_genome
"""
OTHER_GENES_CONFIG = """
- simple_effect_annotator:
    gene_models: t4c8/t4c8_genes
"""
NO_GENES_CONFIG = "- position_score: scores/pos1"
UNBUILDABLE_CONFIG = "- position_score: scores/NONEXISTENT"
TIMEOUT = 30
IDLE_LIMIT = 100.0


@pytest.fixture(autouse=True)
def no_cyclic_gc() -> Iterator[None]:
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture(autouse=True)
def gene_models_memo(mocker: MockerFixture) -> Memo:
    """Replace the gene-models memo with an empty one of the same type."""
    memo = type(gene_models_factory._RESOURCE_CACHE)()
    mocker.patch.object(gene_models_factory, "_RESOURCE_CACHE", memo)
    return memo


@pytest.fixture
def loads(mocker: MockerFixture) -> list[str]:
    """Record the resource id of each load that reads the gene models."""
    loaded: list[str] = []
    real_load = GeneModels.load

    def recording_load(self: GeneModels) -> GeneModels:
        if not self.is_loaded():
            loaded.append(self.resource_id)
        return real_load(self)

    mocker.patch.object(GeneModels, "load", recording_load)
    return loaded


@pytest.fixture
def build_gate(mocker: MockerFixture) -> Iterator[threading.Event]:
    """Let builds through; a test clears the gate to hold them."""
    gate = threading.Event()
    gate.set()
    real_load = LRUPipelineCache._load_pipeline_raw

    def gated_load(
        raw: str, grr: GenomicResourceRepo, pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        assert gate.wait(TIMEOUT), "build gate was never released"
        return real_load(raw, grr, pipeline_id)

    mocker.patch.object(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(gated_load))
    yield gate
    gate.set()


def _put_built(
    cache: LRUPipelineCache, pipeline_id: str, config: str,
) -> None:
    """Put a pipeline and wait for its build, without keeping a reference."""
    cache.put_pipeline(pipeline_id, config)
    cache.get_pipeline_future(pipeline_id).exception(TIMEOUT)


def _entries_after_release(memo: Memo) -> int:
    """Wait until the memo is empty and return the entries that stay.

    The loader thread drops its last reference to a build shortly after
    the future of the build is done.
    """
    deadline = time.monotonic() + TIMEOUT
    while len(memo) > 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    return len(memo)


def _unload(cache: LRUPipelineCache) -> None:
    cache.unload_pipeline("A")


def _evict(cache: LRUPipelineCache) -> None:
    _put_built(cache, "other", NO_GENES_CONFIG)


def _change_config(cache: LRUPipelineCache) -> None:
    _put_built(cache, "A", NO_GENES_CONFIG)


def _change_to_a_config_that_fails(cache: LRUPipelineCache) -> None:
    _put_built(cache, "A", UNBUILDABLE_CONFIG)


def _pass_the_idle_limit(cache: LRUPipelineCache, clock: FakeClock) -> None:
    # Room for both entries, so capacity eviction drops nothing.
    cache.capacity = 2
    clock.advance(IDLE_LIMIT + 1)
    _put_built(cache, "other", NO_GENES_CONFIG)


@pytest.mark.parametrize(
    "drop",
    [
        lambda cache, _clock: _unload(cache),
        lambda cache, _clock: _evict(cache),
        lambda cache, _clock: _change_config(cache),
        lambda cache, _clock: _change_to_a_config_that_fails(cache),
        _pass_the_idle_limit,
    ],
    ids=[
        "unload", "evict", "config_change", "failed_config_change",
        "idle_limit",
    ],
)
def test_a_pipeline_that_leaves_the_cache_releases_its_gene_models(
    test_grr: GenomicResourceRepo,
    gene_models_memo: Memo,
    drop: Callable[[LRUPipelineCache, FakeClock], None],
) -> None:
    clock = FakeClock()
    cache = LRUPipelineCache(
        test_grr, 1, idle_limit_seconds=IDLE_LIMIT, clock=clock)
    _put_built(cache, "A", GENES_CONFIG)
    entries_while_cached = len(gene_models_memo)

    drop(cache, clock)

    assert entries_while_cached == 1
    assert _entries_after_release(gene_models_memo) == 0


@pytest.mark.parametrize(
    "new_config", [GENES_CONFIG, OTHER_GENES_CONFIG],
    ids=["same_config", "other_config"],
)
def test_a_replacement_reuses_the_gene_models_of_the_old_pipeline(
    test_grr: GenomicResourceRepo,
    build_gate: threading.Event,
    loads: list[str],
    new_config: str,
) -> None:
    cache = LRUPipelineCache(test_grr, 1)
    _put_built(cache, "A", GENES_CONFIG)

    build_gate.clear()
    cache.put_pipeline("A", new_config, force=True)
    build_gate.set()
    failure = cache.get_pipeline_future("A").exception(TIMEOUT)

    assert failure is None
    assert loads == ["t4c8/t4c8_genes"]


def test_a_replacement_of_a_queued_build_reuses_the_gene_models(
    test_grr: GenomicResourceRepo,
    build_gate: threading.Event,
    loads: list[str],
) -> None:
    """The second put cancels the build that the first put queued."""
    cache = LRUPipelineCache(test_grr, 2, load_workers=1)
    _put_built(cache, "A", GENES_CONFIG)

    build_gate.clear()
    cache.put_pipeline("blocker", NO_GENES_CONFIG)
    cache.put_pipeline("A", GENES_CONFIG, force=True)
    queued = cache.get_pipeline_future("A")
    cache.put_pipeline("A", GENES_CONFIG, force=True)
    build_gate.set()
    failure = cache.get_pipeline_future("A").exception(TIMEOUT)

    assert queued.cancelled()
    assert failure is None
    assert loads == ["t4c8/t4c8_genes"]
