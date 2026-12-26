"""No automatic garbage collection runs while the cache builds a pipeline.

A full collection stops every thread of the backend, and a build makes
enough objects to start several (iossifovlab/gain#2806). The builds here
run on the loader threads of the cache. Most of them put a fake in the
place of ``load_pipeline_from_yaml``. The fake makes its objects in the
load call and in the ``open()`` of the pipeline.
"""
import gc
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from gain.annotation.annotatable import VCFAllele
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.table_score_builder import (
    a_position_score,
)
from pytest_mock import MockerFixture

from web_annotation.pipeline_cache import LRUPipelineCache

CONTAINERS = 100_000
TIMEOUT = 30


@pytest.fixture(autouse=True)
def restored_collector() -> Iterator[None]:
    """Start each test with collection on, and restore the collector."""
    was_enabled = gc.isenabled()
    gc.enable()
    try:
        yield
    finally:
        gc.unfreeze()
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


class CollectionRecorder:
    """Record the generation of each collection that starts."""

    def __init__(self) -> None:
        self.generations: list[int] = []

    def __call__(self, phase: str, info: dict[str, Any]) -> None:
        if phase == "start":
            self.generations.append(info["generation"])

    def start(self) -> None:
        gc.callbacks.append(self)


@pytest.fixture(name="collections")
def collections_fixture() -> Iterator[CollectionRecorder]:
    """Record nothing until a build calls ``start``."""
    recorder = CollectionRecorder()
    yield recorder
    if recorder in gc.callbacks:
        gc.callbacks.remove(recorder)


def _make_containers() -> list[list[int]]:
    return [[index] for index in range(CONTAINERS)]


def _nothing() -> None:
    """Do nothing at a step of a build."""


class FakePipeline:
    """A pipeline that makes containers when it is made and when it opens."""

    def __init__(self) -> None:
        self.loaded = _make_containers()
        self.opened: list[list[int]] = []

    def open(self) -> "FakePipeline":
        self.opened = _make_containers()
        return self

    def close(self) -> None:
        """Keep the containers: only the cache releases a pipeline."""

    def get_resource_ids(self) -> set[str]:
        return set()


@dataclass
class FakeBuilds:
    """The builds of the fake, by pipeline config.

    ``first_steps`` holds what runs first in the load of a config.
    ``pipelines`` holds each pipeline that a load returned.
    """

    first_steps: dict[str, Callable[[], None]] = field(default_factory=dict)
    pipelines: dict[str, FakePipeline] = field(default_factory=dict)

    def load(
        self, raw: str, _grr: GenomicResourceRepo, *, work_dir: Path,
    ) -> FakePipeline:
        del work_dir
        self.first_steps.get(raw, _nothing)()
        self.pipelines[raw] = FakePipeline()
        return self.pipelines[raw]


@pytest.fixture(name="builds")
def builds_fixture(mocker: MockerFixture) -> FakeBuilds:
    """Put the fake in the place of the pipeline load of the cache."""
    fake = FakeBuilds()
    mocker.patch(
        "web_annotation.pipeline_cache.load_pipeline_from_yaml", fake.load)
    return fake


def _wait_for_build(cache: LRUPipelineCache, pipeline_id: str) -> None:
    """Wait for the end of a build, also of one that fails."""
    cache.get_pipeline_future(pipeline_id).exception(TIMEOUT)


def test_a_build_starts_no_collection(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
    collections: CollectionRecorder,
) -> None:
    """The load call and ``open()`` both make objects in the pause."""
    cache = LRUPipelineCache(test_grr, 2)
    builds.first_steps["config"] = collections.start

    cache.put_pipeline("A", "config")
    _wait_for_build(cache, "A")

    pipeline = builds.pipelines["config"]
    assert len(pipeline.loaded) == len(pipeline.opened) == CONTAINERS
    assert not collections.generations


def _collector_visits(container: object) -> bool:
    """Tell whether the next collections visit the container."""
    return any(visited is container for visited in gc.get_objects())


def test_collection_is_on_and_skips_the_pipeline_after_a_build(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
) -> None:
    """The end of the build freezes the objects of the pipeline."""
    cache = LRUPipelineCache(test_grr, 2)

    cache.put_pipeline("A", "config")
    _wait_for_build(cache, "A")

    assert gc.isenabled()
    assert not _collector_visits(builds.pipelines["config"].opened[0])


def test_collection_that_was_off_stays_off_after_a_build(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
) -> None:
    """The end of the build restores the state that the build found."""
    cache = LRUPipelineCache(test_grr, 2)
    gc.disable()

    cache.put_pipeline("A", "config")
    _wait_for_build(cache, "A")

    assert "config" in builds.pipelines
    assert not gc.isenabled()


def _fail() -> None:
    raise ValueError("the build failed")


def test_collection_is_on_after_a_build_that_raises(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
) -> None:
    """A failed build ends the pause as a good build does."""
    cache = LRUPipelineCache(test_grr, 2)
    builds.first_steps["config"] = _fail

    cache.put_pipeline("A", "config")
    _wait_for_build(cache, "A")

    assert isinstance(cache.get_pipeline_error("A"), ValueError)
    assert gc.isenabled()


def _run_overlapping_builds(
    first_cache: LRUPipelineCache,
    last_cache: LRUPipelineCache,
    builds: FakeBuilds,
    last_step: Callable[[], None],
) -> None:
    """Run the builds "first" and "last", which are open at the same time.

    The build "last" waits for the end of the build "first". Then it runs
    ``last_step`` and makes its objects.
    """
    both_open = threading.Barrier(2)
    first_ended = threading.Event()

    def wait_for_last() -> None:
        both_open.wait(TIMEOUT)

    def wait_for_end_of_first() -> None:
        both_open.wait(TIMEOUT)
        assert first_ended.wait(TIMEOUT), "the first build never ended"
        last_step()

    builds.first_steps["first"] = wait_for_last
    builds.first_steps["last"] = wait_for_end_of_first
    first_cache.put_pipeline("first", "first")
    last_cache.put_pipeline("last", "last")
    _wait_for_build(first_cache, "first")
    first_ended.set()
    _wait_for_build(last_cache, "last")


@pytest.mark.parametrize("cache_count", [1, 2])
def test_collection_stays_off_until_the_last_parallel_build_ends(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
    collections: CollectionRecorder,
    cache_count: int,
) -> None:
    """One count covers the builds of one cache and of two caches."""
    caches = [LRUPipelineCache(test_grr, 2) for _ in range(cache_count)]

    _run_overlapping_builds(caches[0], caches[-1], builds, collections.start)

    assert len(builds.pipelines["last"].opened) == CONTAINERS
    assert not collections.generations
    assert gc.isenabled()


def test_a_last_build_that_raises_ends_the_pause_of_the_first(
    test_grr: GenomicResourceRepo,
    builds: FakeBuilds,
) -> None:
    """The failed last build also freezes the pipeline of the first."""
    cache = LRUPipelineCache(test_grr, 2)

    _run_overlapping_builds(cache, cache, builds, _fail)

    assert isinstance(cache.get_pipeline_error("last"), ValueError)
    assert gc.isenabled()
    assert not _collector_visits(builds.pipelines["first"].opened[0])


def _annotate_and_unload(
    cache: LRUPipelineCache, pipeline_id: str,
) -> tuple[dict[str, Any], weakref.ref[Any]]:
    """Return the annotation, and a weak reference to the real pipeline."""
    pipeline = cache.get_pipeline_future(pipeline_id).result(TIMEOUT)
    result = pipeline.annotate(VCFAllele("chr1", 1, "A", "C"))
    cache.unload_pipeline(pipeline_id)
    return result, weakref.ref(pipeline.pipeline)


def _dies(ref: weakref.ref[Any]) -> bool:
    """Wait for the loader thread to drop its last reference."""
    deadline = time.monotonic() + TIMEOUT
    while ref() is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    return ref() is None


def test_an_unloaded_pipeline_is_freed_after_the_freeze(
    tmp_path: Path,
) -> None:
    """The score has a mapping file, which once left a cycle (gain#2808)."""
    score = a_position_score() \
        .with_score("s", "float") \
        .with_chrom_mapping_file(chr1="1") \
        .with_data("""
            chrom  pos_begin  s
            1      1          0.5
        """)
    grr = a_grr().with_resource("score", score).build_repo(tmp_path / "grr")
    cache = LRUPipelineCache(grr, 2)

    cache.put_pipeline("A", "- position_score: score")
    result, pipeline = _annotate_and_unload(cache, "A")

    assert result["s"] == 0.5
    assert _dies(pipeline)
