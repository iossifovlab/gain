# pylint: disable=W0621,C0114,C0116,W0212,W0613
import operator
import pathlib
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import cast

import pytest
from gain.annotation.annotatable import VCFAllele
from gain.annotation.annotation_config import (
    AnnotationConfigurationError,
    AnnotationPreamble,
)
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing import build_inmemory_test_repository
from pytest_mock import MockerFixture

from web_annotation.executor import (
    SequentialTaskExecutor,
    ThreadedTaskExecutor,
)
from web_annotation.pipeline_cache import (
    LoadingDetails,
    LRUPipelineCache,
    ThreadSafePipeline,
)


@pytest.fixture
def sample_pipeline_factory(
    test_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> Callable[[], AnnotationPipeline]:
    def pipeline_factory() -> AnnotationPipeline:
        pipeline_config = "- position_score: scores/pos1"
        return load_pipeline_from_yaml(
            pipeline_config,
            test_grr,
            work_dir=tmp_path,
        )
    return pipeline_factory


def test_thread_safe_pipeline(
    sample_pipeline_factory: Callable[[], AnnotationPipeline],
) -> None:
    pipeline = sample_pipeline_factory()
    cached_pipeline = ThreadSafePipeline(pipeline)

    cached_pipeline.open()
    assert pipeline._is_open  # pylint: disable=protected-access
    result = cached_pipeline.annotate(
        VCFAllele("chr1", 3, "A", "T"),
        {},
    )
    assert result == {"pos1": 0.1}
    cached_pipeline.close()
    assert not pipeline._is_open  # pylint: disable=protected-access


def test_thread_safe_pipeline_writes_through_to_the_wrapped_pipeline(
    sample_pipeline_factory: Callable[[], AnnotationPipeline],
    test_grr: GenomicResourceRepo,
) -> None:
    pipeline = sample_pipeline_factory()
    wrapper = ThreadSafePipeline(pipeline)
    other = sample_pipeline_factory()
    preamble = AnnotationPreamble(
        summary="other summary",
        description="other description",
        input_reference_genome=None,
        input_reference_genome_res=None,
        metadata={},
    )
    other_grr = build_inmemory_test_repository({})
    assert pipeline.preamble is None
    assert pipeline.repository is test_grr

    wrapper.annotators = other.annotators
    wrapper.preamble = preamble
    wrapper.raw = [{"position_score": "scores/pos2"}]
    wrapper.repository = other_grr
    wrapper._is_open = True

    assert pipeline.annotators is other.annotators
    assert pipeline.preamble is preamble
    assert pipeline.raw == [{"position_score": "scores/pos2"}]
    assert pipeline.repository is other_grr
    assert pipeline._is_open
    assert wrapper.annotators is other.annotators
    assert wrapper.preamble is preamble
    assert wrapper.raw == [{"position_score": "scores/pos2"}]
    assert wrapper.repository is other_grr
    assert wrapper._is_open


def test_thread_safe_pipeline_concurrent(
    sample_pipeline_factory: Callable[[], AnnotationPipeline],
) -> None:
    pipeline = ThreadSafePipeline(sample_pipeline_factory())

    pipeline.open()
    assert pipeline.pipeline._is_open  # pylint: disable=protected-access

    def annotate_allele(pos: int) -> dict:
        return pipeline.annotate(
            VCFAllele("chr1", pos, "A", "T"),
            {},
        )

    positions = [3, 4, 5, 6, 7]
    expected_results = [
        {"pos1": 0.1},
        {"pos1": 0.2},
        {"pos1": 0.2},
        {"pos1": 0.3},
        {"pos1": 0.4},
    ]

    executor = ThreadPoolExecutor(max_workers=5)

    futures = [executor.submit(annotate_allele, pos) for pos in positions]
    results = [
        future.result() for future in as_completed(futures)
    ]

    assert sorted(results, key=operator.itemgetter("pos1")) == expected_results

    pipeline.close()
    assert not pipeline._is_open  # pylint: disable=protected-access


def test_lru_pipeline_cache_uses_executor(
    test_grr: GenomicResourceRepo,
    mocker: MockerFixture,
) -> None:
    lru_cache = LRUPipelineCache(test_grr, 2)
    execute_spy = mocker.spy(lru_cache._load_executor, "execute")
    build_spy = mocker.spy(LRUPipelineCache, "_load_pipeline_raw")

    assert len(lru_cache._cache) == 0  # pylint: disable=protected-access

    lru_cache.put_pipeline(
        "pipeline1", "- position_score: scores/pos1")
    assert len(lru_cache._cache) == 1  # pylint: disable=protected-access
    assert len(execute_spy.call_args_list) == 1
    call_args = execute_spy.call_args_list[0]
    assert call_args[0][0] == \
        lru_cache._timed_load_pipeline_raw  # pylint: disable=comparison-with-callable
    assert call_args[1]["raw"] == \
        "- position_score: scores/pos1"
    assert call_args[1]["grr"] == test_grr

    lru_cache.get_pipeline_future("pipeline1").result(timeout=30)
    build_spy.assert_called_once_with(
        raw="- position_score: scores/pos1",
        grr=test_grr,
        pipeline_id="pipeline1",
    )


def test_lru_pipeline_cache_basic_sources(
    test_grr: GenomicResourceRepo,
) -> None:
    lru_cache = LRUPipelineCache(test_grr, 2)

    assert len(lru_cache._cache) == 0  # pylint: disable=protected-access

    lru_cache.put_pipeline(
        "pipeline1", "- position_score: scores/pos1")
    assert len(lru_cache._cache) == 1  # pylint: disable=protected-access
    pipeline_ids = set(
        lru_cache._cache.keys())  # pylint: disable=protected-access
    assert pipeline_ids == {"pipeline1"}

    lru_cache.put_pipeline(
        "pipeline2", "- position_score: scores/pos1")
    assert len(lru_cache._cache) == 2  # pylint: disable=protected-access
    pipeline_ids = set(
        lru_cache._cache.keys())  # pylint: disable=protected-access
    assert pipeline_ids == {"pipeline1", "pipeline2"}

    lru_cache.put_pipeline(
        "pipeline3", "- position_score: scores/pos1")
    assert len(lru_cache._cache) == 2  # pylint: disable=protected-access
    pipeline_ids = set(
        lru_cache._cache.keys())  # pylint: disable=protected-access
    assert pipeline_ids == {"pipeline2", "pipeline3"}

    lru_cache.get_pipeline("pipeline2")
    lru_cache.put_pipeline(
        "pipeline4", "- position_score: scores/pos1")
    assert len(lru_cache._cache) == 2  # pylint: disable=protected-access
    pipeline_ids = set(
        lru_cache._cache.keys())  # pylint: disable=protected-access
    assert pipeline_ids == {"pipeline2", "pipeline4"}


def test_lru_pipeline_cache_pipeline_loaded_check(
    test_grr: GenomicResourceRepo,
) -> None:
    lru_cache = LRUPipelineCache(test_grr, 2)

    assert len(lru_cache._cache) == 0  # pylint: disable=protected-access

    assert lru_cache.has_pipeline("pipeline1") is False
    lru_cache.put_pipeline(
        "pipeline1", "- position_score: scores/pos1")
    assert lru_cache.has_pipeline("pipeline1") is True
    assert len(lru_cache._cache) == 1  # pylint: disable=protected-access
    pipeline_ids = set(
        lru_cache._cache.keys())  # pylint: disable=protected-access
    assert pipeline_ids == {"pipeline1"}


def test_lru_pipeline_cache_callbacks(
    test_grr: GenomicResourceRepo,
) -> None:
    lru_cache = LRUPipelineCache(test_grr, 1)
    lru_cache._load_executor = cast(
        ThreadedTaskExecutor,
        SequentialTaskExecutor(),
    )
    deleted_pipelines = []

    def delete_callback(pipeline: LoadingDetails) -> None:
        deleted_pipelines.append(pipeline)

    lru_cache.put_pipeline(
        "pipeline1",
        "- position_score: scores/pos1",
        delete_callback=delete_callback,
    )
    assert len(lru_cache._cache) == 1  # pylint: disable=protected-access

    lru_cache.put_pipeline(
        "pipeline2",
        "- position_score: scores/pos1",
        delete_callback=delete_callback,
    )
    assert len(lru_cache._cache) == 1  # pylint: disable=protected-access

    assert len(deleted_pipelines) == 1
    assert deleted_pipelines[0].pipeline_id == "pipeline1"


def test_sequential_executor_failed_load_is_interchangeable(
    test_grr: GenomicResourceRepo,
) -> None:
    """A failed deferred load behaves the same under either executor (#154).

    The latent prod trap: with the exception-swallowing FakeFuture a failed
    SequentialTaskExecutor load was reported 'loaded' (is_pipeline_loaded True)
    and looped forever in get_pipeline (result() returned None). Honoring the
    exception makes the failure path match ThreadedTaskExecutor.
    """
    lru_cache = LRUPipelineCache(test_grr, 2)
    lru_cache._load_executor = cast(
        ThreadedTaskExecutor, SequentialTaskExecutor())

    lru_cache.put_pipeline("broken", "- position_score: scores/NONEXISTENT")

    assert lru_cache.is_pipeline_loaded("broken") is False
    assert lru_cache.get_pipeline_error("broken") is not None
    with pytest.raises(AnnotationConfigurationError):
        lru_cache.get_pipeline("broken")


def test_failed_pipeline_is_retried_on_next_put(
    test_grr: GenomicResourceRepo,
) -> None:
    """A failed build is replaced by a fresh build on the next put_pipeline.

    Previously the same-config fast-path would re-report the failure and
    return early, leaving the failed future cached forever. Now a failed
    entry is treated like a config change so the next put triggers a rebuild.
    """
    lru_cache = LRUPipelineCache(test_grr, 2)
    lru_cache._load_executor = cast(
        ThreadedTaskExecutor, SequentialTaskExecutor())

    lru_cache.put_pipeline("p", "- position_score: scores/NONEXISTENT")
    assert lru_cache.get_pipeline_error("p") is not None

    lru_cache.put_pipeline("p", "- position_score: scores/pos1")
    assert lru_cache.is_pipeline_loaded("p") is True
    assert lru_cache.get_pipeline_error("p") is None
    assert lru_cache.get_pipeline("p") is not None


def test_sequential_executor_successful_load_is_interchangeable(
    test_grr: GenomicResourceRepo,
) -> None:
    """A successful deferred load behaves the same under either executor (#154).

    The other half of interchangeability: a buildable config loads, reports
    loaded with no error, and get_pipeline returns a usable pipeline.
    """
    lru_cache = LRUPipelineCache(test_grr, 2)
    lru_cache._load_executor = cast(
        ThreadedTaskExecutor, SequentialTaskExecutor())

    lru_cache.put_pipeline("good", "- position_score: scores/pos1")

    assert lru_cache.is_pipeline_loaded("good") is True
    assert lru_cache.get_pipeline_error("good") is None
    pipeline = lru_cache.get_pipeline("good")
    assert pipeline is not None
    assert pipeline.raw == [{"position_score": "scores/pos1"}]


def test_lru_pipeline_cache_finish_callback_on_already_loaded(
    test_grr: GenomicResourceRepo,
) -> None:
    lru_cache = LRUPipelineCache(test_grr, 2)
    lru_cache._load_executor = cast(  # pylint: disable=protected-access
        ThreadedTaskExecutor,
        SequentialTaskExecutor(),
    )
    finish_calls: list[None] = []

    def finish_callback() -> None:
        finish_calls.append(None)

    lru_cache.put_pipeline(
        "pipeline1",
        "- position_score: scores/pos1",
        finish_load_callback=finish_callback,
    )
    assert len(finish_calls) == 1

    lru_cache.put_pipeline(
        "pipeline1",
        "- position_score: scores/pos1",
        finish_load_callback=finish_callback,
    )
    assert len(finish_calls) == 2


def test_in_flight_pipeline_not_evicted_under_capacity_pressure(
    test_grr: GenomicResourceRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pipeline a caller is actively getting must not be evicted.

    Reproduces iossifovlab/gain#140: under capacity pressure a concurrent
    ``put_pipeline`` for a different id evicts the LRU entry. If that entry
    is one another thread has just put and is currently resolving via
    ``get_pipeline``, the getter races into a ``ValueError`` (surfaced as a
    spurious HTTP 400 "Pipeline ... not found" in the view).

    The interleaving is made deterministic with two gates: the getter is
    paused after entering ``get_pipeline`` but before it resolves the entry,
    the evictor is released to perform the capacity eviction of pipelineA,
    and only then is the getter allowed to continue.
    """
    config = "- position_score: scores/pos1"
    lru_cache = LRUPipelineCache(test_grr, 1)

    # pipelineA is put and fully loaded; it is the only (LRU) cache entry.
    lru_cache.put_pipeline("pipelineA", config)
    lru_cache.get_pipeline_future("pipelineA").result()

    getter_parked = threading.Event()
    eviction_done = threading.Event()

    original_get_future = lru_cache._resolve_entry

    def gated_get_future(pipeline_id: str) -> LoadingDetails:
        # Park the getter for pipelineA right at the start of resolution,
        # then wait until the concurrent eviction has happened.
        if pipeline_id == "pipelineA":
            getter_parked.set()
            assert eviction_done.wait(timeout=30)
        return original_get_future(pipeline_id)

    monkeypatch.setattr(lru_cache, "_resolve_entry", gated_get_future)

    errors: list[BaseException] = []
    result: list[object] = []

    def getter() -> None:
        try:
            result.append(lru_cache.get_pipeline("pipelineA"))
        except BaseException as exc:  # ruff: ignore[blind-except]
            errors.append(exc)

    getter_thread = threading.Thread(target=getter)
    getter_thread.start()

    # Wait until the getter is parked inside get_pipeline, then evict
    # pipelineA via a capacity-pressure put for a different pipeline.
    assert getter_parked.wait(timeout=30)
    lru_cache.put_pipeline("pipelineB", config)
    eviction_done.set()

    getter_thread.join(timeout=30)
    assert not getter_thread.is_alive(), "getter hung (possible deadlock)"

    assert not errors, (
        f"get_pipeline for an actively-requested pipeline failed: {errors}"
    )
    assert result and result[0] is not None
