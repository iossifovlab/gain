# W0621: a test takes a fixture by name. C0116: the test names say what holds.
# W0212: a test wraps the private build step and reads the closed state.
# pylint: disable=W0621,C0116,W0212
"""A put drops the pipelines that nobody used within the idle limit (#2791).

The tests move an injected clock, so no test sleeps to pass the limit.
"""
import asyncio
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.test import Client
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation import annotation_base_view, pipeline_cache
from web_annotation.annotation_base_view import AnnotationMixin
from web_annotation.pipeline_cache import (
    LoadingDetails,
    LRUPipelineCache,
    ThreadSafePipeline,
)

CONFIG = "- position_score: scores/pos1"
UNBUILDABLE_CONFIG = "- position_score: scores/NONEXISTENT"
IDLE_LIMIT = 100.0
TIMEOUT = 30
#: How long a reader waits for the cache lock before the test calls it held.
LOCK_TIMEOUT = 5


class FakeClock:
    """A clock that moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def cache(test_grr: GenomicResourceRepo, clock: FakeClock) -> LRUPipelineCache:
    return LRUPipelineCache(
        test_grr, 16, idle_limit_seconds=IDLE_LIMIT, clock=clock)


@pytest.fixture
def deleted() -> list[str]:
    """The ids whose delete callback ran, one item for each call."""
    return []


def _put_built(
    cache: LRUPipelineCache, pipeline_id: str, deleted: list[str],
    config: str = CONFIG,
) -> None:
    """Put a pipeline, record its deletion, and wait for its build."""
    cache.put_pipeline(
        pipeline_id, config,
        delete_callback=lambda details: deleted.append(details.pipeline_id))
    cache.get_pipeline_future(pipeline_id).exception(TIMEOUT)


def _wait_until_loaded_without_a_use(
    cache: LRUPipelineCache, pipeline_id: str,
) -> None:
    """Wait for the build through the status read, which is not a use.

    The finish callback runs before the build counts as finished, so a test
    that waits for the callback can put the next pipeline too early.
    """
    deadline = time.monotonic() + TIMEOUT
    while not cache.is_pipeline_loaded(pipeline_id):
        assert time.monotonic() < deadline, "the build never finished"
        time.sleep(0.01)


def _is_closed(pipeline: ThreadSafePipeline) -> bool:
    return not pipeline._is_open


def test_a_put_that_starts_a_build_drops_an_idle_pipeline(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted)
    pipeline = cache.get_pipeline("A")

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("B", CONFIG)

    assert not cache.has_pipeline("A")
    assert _is_closed(pipeline)
    assert deleted == ["A"]


def test_a_put_that_starts_no_build_drops_an_idle_pipeline(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted)
    pipeline = cache.get_pipeline("A")
    clock.advance(IDLE_LIMIT / 2)
    _put_built(cache, "B", deleted)
    kept_build = cache.get_pipeline_future("B")

    clock.advance(IDLE_LIMIT / 2 + 1)
    cache.put_pipeline("B", CONFIG)

    assert cache.get_pipeline_future("B") is kept_build
    assert not cache.has_pipeline("A")
    assert _is_closed(pipeline)
    assert deleted == ["A"]


def test_a_put_that_starts_a_build_sets_the_idle_time(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    cache.put_pipeline(
        "A", CONFIG,
        delete_callback=lambda details: deleted.append(details.pipeline_id))
    _wait_until_loaded_without_a_use(cache, "A")

    clock.advance(IDLE_LIMIT - 1)
    cache.put_pipeline("B", CONFIG)

    assert cache.has_pipeline("A")
    assert deleted == []


def test_a_put_keeps_a_pipeline_whose_idle_time_equals_the_limit(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted)

    clock.advance(IDLE_LIMIT)
    cache.put_pipeline("B", CONFIG)

    assert cache.has_pipeline("A")
    assert deleted == []


def test_a_put_of_an_idle_pipeline_with_the_same_config_keeps_it(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted)
    build = cache.get_pipeline_future("A")

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("A", CONFIG)

    assert cache.get_pipeline_future("A") is build
    assert deleted == []


@pytest.mark.parametrize(
    "use",
    [
        lambda cache: cache.get_pipeline("A"),
        lambda cache: asyncio.run(cache.aget_pipeline("A")),
        lambda cache: cache.get_pipeline_future("A"),
        lambda cache: cache.put_pipeline("A", CONFIG),
    ],
    ids=["get_pipeline", "aget_pipeline", "get_pipeline_future", "same_put"],
)
def test_a_use_renews_the_idle_time(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
    use: Callable[[LRUPipelineCache], object],
) -> None:
    _put_built(cache, "A", deleted)

    clock.advance(IDLE_LIMIT - 1)
    use(cache)
    clock.advance(IDLE_LIMIT - 1)
    cache.put_pipeline("B", CONFIG)

    assert cache.has_pipeline("A")
    assert deleted == []


def test_a_put_that_starts_no_build_makes_the_pipeline_most_recently_used(
    test_grr: GenomicResourceRepo, deleted: list[str],
) -> None:
    cache = LRUPipelineCache(test_grr, 2)
    _put_built(cache, "A", deleted)
    _put_built(cache, "B", deleted)

    cache.put_pipeline("A", CONFIG)
    cache.put_pipeline("C", CONFIG)

    assert deleted == ["B"]
    assert cache.has_pipeline("A")


@pytest.mark.parametrize(
    "limit", [{"idle_limit_seconds": 0}, {"idle_limit_seconds": -1}, {}],
    ids=["zero", "negative", "default"],
)
def test_a_limit_that_is_off_drops_no_pipeline(
    test_grr: GenomicResourceRepo, clock: FakeClock, deleted: list[str],
    limit: dict[str, Any],
) -> None:
    cache = LRUPipelineCache(test_grr, 16, clock=clock, **limit)
    _put_built(cache, "A", deleted)

    clock.advance(1_000_000)
    cache.put_pipeline("B", CONFIG)

    assert cache.has_pipeline("A")
    assert deleted == []


def _read_status(cache: LRUPipelineCache, pipeline_id: str) -> None:
    assert cache.has_pipeline(pipeline_id)
    assert cache.is_pipeline_loaded(pipeline_id)
    assert cache.get_pipeline_error(pipeline_id) is None


def test_a_status_read_does_not_renew_the_idle_time(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted)

    clock.advance(IDLE_LIMIT - 1)
    _read_status(cache, "A")
    clock.advance(2)
    cache.put_pipeline("B", CONFIG)

    assert not cache.has_pipeline("A")
    assert deleted == ["A"]


def test_a_status_read_does_not_change_what_capacity_eviction_drops(
    test_grr: GenomicResourceRepo, deleted: list[str],
) -> None:
    cache = LRUPipelineCache(test_grr, 2)
    _put_built(cache, "A", deleted)
    _put_built(cache, "B", deleted)

    _read_status(cache, "A")
    cache.put_pipeline("C", CONFIG)

    assert deleted == ["A"]


def test_a_put_keeps_an_idle_pipeline_that_get_pipeline_resolves(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
    mocker: MockerFixture,
) -> None:
    _put_built(cache, "A", deleted)
    build = cache.get_pipeline_future("A")
    pipeline = build.result()

    def put_before_the_result() -> ThreadSafePipeline:
        clock.advance(IDLE_LIMIT + 1)
        cache.put_pipeline("B", CONFIG)
        return pipeline

    mocker.patch.object(build, "result", put_before_the_result)

    assert cache.get_pipeline("A") is pipeline
    assert cache.has_pipeline("A")
    assert deleted == []


def test_a_put_keeps_an_idle_pipeline_that_aget_pipeline_resolves(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
    mocker: MockerFixture,
) -> None:
    _put_built(cache, "A", deleted)
    pipeline = cache.get_pipeline("A")
    real_await = pipeline_cache.await_build

    async def put_before_the_result(
        build: Future[ThreadSafePipeline],
    ) -> ThreadSafePipeline:
        clock.advance(IDLE_LIMIT + 1)
        cache.put_pipeline("B", CONFIG)
        return await real_await(build)

    mocker.patch.object(pipeline_cache, "await_build", put_before_the_result)

    assert asyncio.run(cache.aget_pipeline("A")) is pipeline
    assert cache.has_pipeline("A")
    assert deleted == []


def test_a_put_keeps_an_idle_entry_whose_build_is_unfinished(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
    mocker: MockerFixture,
) -> None:
    gate = threading.Event()
    real_load = LRUPipelineCache._load_pipeline_raw

    def gated_load(
        raw: str, grr: GenomicResourceRepo, pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        assert gate.wait(TIMEOUT), "build gate was never released"
        return real_load(raw, grr, pipeline_id)

    mocker.patch.object(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(gated_load))
    cache.put_pipeline(
        "A", CONFIG,
        delete_callback=lambda details: deleted.append(details.pipeline_id))

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("B", CONFIG)
    kept = cache.has_pipeline("A")
    gate.set()

    assert kept
    assert deleted == []
    assert cache.get_pipeline_future("A").exception(TIMEOUT) is None


def test_a_put_keeps_an_idle_exempt_pipeline(
    test_grr: GenomicResourceRepo, clock: FakeClock, deleted: list[str],
) -> None:
    cache = LRUPipelineCache(
        test_grr, 16, idle_limit_seconds=IDLE_LIMIT, exempt_ids=["exempt"],
        clock=clock)
    _put_built(cache, "exempt", deleted)

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("B", CONFIG)

    assert cache.has_pipeline("exempt")
    assert deleted == []


def test_an_idle_pipeline_leaves_before_capacity_eviction_picks_an_exempt_one(
    test_grr: GenomicResourceRepo, clock: FakeClock, deleted: list[str],
) -> None:
    cache = LRUPipelineCache(
        test_grr, 2, idle_limit_seconds=IDLE_LIMIT, exempt_ids=["exempt"],
        clock=clock)
    _put_built(cache, "exempt", deleted)
    _put_built(cache, "idle", deleted)

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("new", CONFIG)

    assert deleted == ["idle"]
    assert cache.has_pipeline("exempt")


@pytest.mark.parametrize(
    "put_id", ["new", "cached"], ids=["starts_a_build", "starts_no_build"])
def test_the_cache_lock_is_free_while_an_idle_pipeline_is_deleted(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
    put_id: str,
) -> None:
    lock_was_free: list[bool] = []

    def read_the_cache_on_another_thread(_details: LoadingDetails) -> None:
        reader = threading.Thread(
            target=cache.has_pipeline, args=("idle",), daemon=True)
        reader.start()
        reader.join(LOCK_TIMEOUT)
        lock_was_free.append(not reader.is_alive())

    cache.put_pipeline(
        "idle", CONFIG, delete_callback=read_the_cache_on_another_thread)
    cache.get_pipeline("idle")
    clock.advance(IDLE_LIMIT / 2)
    _put_built(cache, "cached", deleted)

    clock.advance(IDLE_LIMIT / 2 + 1)
    cache.put_pipeline(put_id, CONFIG)

    assert lock_was_free == [True]


def test_the_shared_cache_has_the_limit_of_the_setting() -> None:
    limit = AnnotationMixin.lru_cache.idle_limit_seconds

    assert limit == settings.PIPELINE_IDLE_LIMIT_SECONDS


def test_the_shared_cache_exempts_each_grr_pipeline() -> None:
    exempt_ids = AnnotationMixin.lru_cache.exempt_ids

    assert "pipeline/test_pipeline" in exempt_ids
    assert exempt_ids == set(annotation_base_view.GRR_PIPELINES)


@pytest.mark.django_db
def test_a_view_rebuilds_a_user_pipeline_that_the_idle_limit_dropped(
    cache: LRUPipelineCache, clock: FakeClock, user_client: Client,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(AnnotationMixin, "lru_cache", new=cache)
    saved = user_client.post("/api/pipelines/user", {
        "config": ContentFile(CONFIG), "name": "own"})
    pipeline_id = str(saved.json()["id"])
    cache.get_pipeline(pipeline_id)
    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("other", CONFIG)
    assert not cache.has_pipeline(pipeline_id)

    response = user_client.post(
        "/api/single_allele/annotate",
        json.dumps({
            "annotatable": {"chrom": "chr1", "pos": 1, "ref": "C", "alt": "A"},
            "pipeline_id": pipeline_id,
        }),
        content_type="application/json")

    assert response.status_code == 200, response.content
    assert cache.is_pipeline_loaded(pipeline_id)


def test_a_put_drops_an_idle_entry_whose_build_failed(
    cache: LRUPipelineCache, clock: FakeClock, deleted: list[str],
) -> None:
    _put_built(cache, "A", deleted, UNBUILDABLE_CONFIG)
    assert cache.get_pipeline_error("A") is not None

    clock.advance(IDLE_LIMIT + 1)
    cache.put_pipeline("B", CONFIG)

    assert not cache.has_pipeline("A")
    assert deleted == ["A"]
