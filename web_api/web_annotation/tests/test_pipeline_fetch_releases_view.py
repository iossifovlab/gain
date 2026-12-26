# W0621: a test takes a fixture by name. C0116: the test names say what holds.
# R0903: a stub needs no public methods. W0212: a test holds the loader pool.
# pylint: disable=W0621,C0116,R0903,W0212
"""A pipeline fetch that misses the cache leaves no reference cycle.

An exception keeps the frames of its traceback, and with them the view,
the pipeline and the local variables of the callers. These tests turn the
cyclic garbage collector off: a cycle that a fetch leaves then shows as a
view or a pipeline that never goes (iossifovlab/gain#2810).
"""
import asyncio
import gc
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import cast

import pytest
from asgiref.sync import SyncToAsync, async_to_sync
from gain.genomic_resources.repository import GenomicResourceRepo
from rest_framework.exceptions import NotFound, ValidationError

from web_annotation.annotation_base_view import (
    AnnotationBaseView,
    AnnotationMixin,
    AsyncAnnotationBaseView,
)
from web_annotation.models import BaseUser, WebAnnotationAnonymousUser
from web_annotation.pipeline_cache import (
    LRUPipelineCache,
    PipelineNotCached,
    ThreadSafePipeline,
)

PIPELINE_ID = "p"
CONFIG = "- position_score: scores/pos1"
UNBUILDABLE_CONFIG = "- no_such_annotator: x"
TIMEOUT = 5


class StubPipeline:
    """Stand in for a built pipeline."""


class StubCache:
    """Miss the first ``misses`` fetches, and keep no result or exception.

    The next fetch returns a pipeline, or raises a build error when
    ``buildable`` is false.
    """

    def __init__(self, misses: int, *, buildable: bool = True) -> None:
        self.misses = misses
        self.buildable = buildable
        self.fetches = 0

    def has_pipeline(self, _pipeline_id: str) -> bool:
        return True

    def get_pipeline(self, pipeline_id: str) -> ThreadSafePipeline:
        self.fetches += 1
        if self.fetches <= self.misses:
            raise PipelineNotCached(f"Pipeline {pipeline_id} not found")
        if not self.buildable:
            raise ValueError("unsupported annotator type")
        return cast(ThreadSafePipeline, StubPipeline())

    async def aget_pipeline(self, pipeline_id: str) -> ThreadSafePipeline:
        return self.get_pipeline(pipeline_id)


AnyCache = StubCache | LRUPipelineCache


@dataclass
class Fetched:
    """What a fetch leaves: weak references only."""

    view: weakref.ref[AnnotationMixin]
    pipeline: weakref.ref[ThreadSafePipeline]


@dataclass
class FailedFetch:
    """What a failed fetch leaves: a weak reference and exception types."""

    view: weakref.ref[AnnotationMixin]
    raised: type[BaseException]
    cause: type[BaseException | None]


@pytest.fixture(autouse=True)
def no_cyclic_gc() -> Iterator[None]:
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture(autouse=True)
def reloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the reload, and record the id of each one.

    The patches are on the class: a patch on a view would hold the view.
    """
    reloaded: list[str] = []

    def put_pipeline(
        _view: AnnotationMixin, pipeline_id: str, _user: BaseUser,
    ) -> None:
        reloaded.append(pipeline_id)

    def check_access(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        return

    monkeypatch.setattr(AnnotationMixin, "put_pipeline", put_pipeline)
    monkeypatch.setattr(
        AnnotationMixin, "_check_pipeline_access", check_access)
    return reloaded


def _fetch(cache: AnyCache) -> Fetched:
    view = AnnotationBaseView()
    view.lru_cache = cast(LRUPipelineCache, cache)
    user = WebAnnotationAnonymousUser(session_id="s")
    pipeline = view.get_pipeline(PIPELINE_ID, user)
    return Fetched(weakref.ref(view), weakref.ref(pipeline))


def _fetch_error(cache: AnyCache) -> FailedFetch:
    view = AnnotationBaseView()
    view.lru_cache = cast(LRUPipelineCache, cache)
    user = WebAnnotationAnonymousUser(session_id="s")
    try:
        view.get_pipeline(PIPELINE_ID, user)
    # Blind: the tests assert the type of whatever the fetch raises.
    except Exception as error:  # ruff: ignore[blind-except]
        return FailedFetch(
            weakref.ref(view), type(error), type(error.__cause__))
    raise AssertionError("the fetch did not fail")


async def _afetch(cache: AnyCache) -> Fetched:
    view = AsyncAnnotationBaseView()
    view.lru_cache = cast(LRUPipelineCache, cache)
    user = WebAnnotationAnonymousUser(session_id="s")
    pipeline = await view.aget_pipeline(PIPELINE_ID, user)
    return Fetched(weakref.ref(view), weakref.ref(pipeline))


async def _afetch_error(cache: AnyCache) -> FailedFetch:
    view = AsyncAnnotationBaseView()
    view.lru_cache = cast(LRUPipelineCache, cache)
    user = WebAnnotationAnonymousUser(session_id="s")
    try:
        await view.aget_pipeline(PIPELINE_ID, user)
    # Blind: the tests assert the type of whatever the fetch raises.
    except Exception as error:  # ruff: ignore[blind-except]
        return FailedFetch(
            weakref.ref(view), type(error), type(error.__cause__))
    raise AssertionError("the fetch did not fail")


def _run_afetch(cache: AnyCache) -> Fetched:
    return asyncio.run(_afetch(cache))


both_getters = pytest.mark.parametrize(
    "fetch", [_fetch, _run_afetch], ids=["get_pipeline", "aget_pipeline"])


def _run_afetch_error(cache: AnyCache) -> FailedFetch:
    return asyncio.run(_afetch_error(cache))


both_failing_getters = pytest.mark.parametrize(
    "fetch_error", [_fetch_error, _run_afetch_error],
    ids=["get_pipeline", "aget_pipeline"])


def _is_released(ref: weakref.ref) -> bool:
    """Wait until the object is dead.

    The worker thread of ``sync_to_async`` drops its last reference shortly
    after the caller gets the result.
    """
    deadline = time.monotonic() + TIMEOUT
    while ref() is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    return ref() is None


@both_getters
def test_fetch_after_a_miss_releases_the_pipeline_and_the_view(
    fetch: Callable[[AnyCache], Fetched],
    reloads: list[str],
) -> None:
    fetched = fetch(StubCache(misses=1))

    assert reloads == [PIPELINE_ID]
    assert _is_released(fetched.pipeline)
    assert _is_released(fetched.view)


@both_getters
def test_reload_that_notifies_a_channel_releases_the_view(
    fetch: Callable[[AnyCache], Fetched],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``async_to_sync`` stores an exception that is active at its call."""
    async def notify() -> None:
        await asyncio.sleep(0)

    def put_pipeline(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        async_to_sync(notify)()

    monkeypatch.setattr(AnnotationMixin, "put_pipeline", put_pipeline)

    fetched = fetch(StubCache(misses=1))

    assert _is_released(fetched.pipeline)
    assert _is_released(fetched.view)


@both_failing_getters
def test_fetch_that_always_misses_releases_the_view(
    fetch_error: Callable[[AnyCache], FailedFetch],
    reloads: list[str],
) -> None:
    attempts = AnnotationMixin.GET_PIPELINE_MAX_ATTEMPTS
    cache = StubCache(misses=attempts + 1)

    failed = fetch_error(cache)

    assert failed.raised is NotFound
    assert failed.cause is PipelineNotCached
    assert cache.fetches == attempts
    assert reloads == [PIPELINE_ID] * attempts
    assert _is_released(failed.view)


@both_failing_getters
def test_failed_build_after_a_miss_releases_the_view(
    fetch_error: Callable[[AnyCache], FailedFetch],
) -> None:
    failed = fetch_error(StubCache(misses=1, buildable=False))

    assert failed.raised is ValidationError
    assert failed.cause is ValueError
    assert _is_released(failed.view)


@both_failing_getters
def test_fetches_of_a_cached_failed_build_release_their_views(
    fetch_error: Callable[[AnyCache], FailedFetch],
    test_grr: GenomicResourceRepo,
) -> None:
    """The cache keeps one build error, and each fetch raises it again."""
    cache = LRUPipelineCache(test_grr, 2)
    cache.put_pipeline(PIPELINE_ID, UNBUILDABLE_CONFIG)

    failures = [fetch_error(cache) for _ in range(3)]

    assert cache.get_pipeline_error(PIPELINE_ID) is not None
    assert [failed.raised for failed in failures] == [ValidationError] * 3
    assert all(_is_released(failed.view) for failed in failures)


@both_getters
def test_fetch_of_a_cancelled_build_releases_the_view(
    fetch: Callable[[AnyCache], Fetched],
    test_grr: GenomicResourceRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real cache reports the cancelled build as a miss."""
    cache = LRUPipelineCache(test_grr, 2, load_workers=1)
    worker_is_free = threading.Event()
    cache._load_executor.execute(worker_is_free.wait, timeout=TIMEOUT)
    cache.put_pipeline(PIPELINE_ID, CONFIG)
    assert cache.get_pipeline_future(PIPELINE_ID).cancel()
    worker_is_free.set()

    def put_pipeline(
        view: AnnotationMixin, pipeline_id: str, _user: BaseUser,
    ) -> None:
        view.lru_cache.put_pipeline(pipeline_id, CONFIG)

    monkeypatch.setattr(AnnotationMixin, "put_pipeline", put_pipeline)

    fetched = fetch(cache)

    assert cache.is_pipeline_loaded(PIPELINE_ID)
    assert _is_released(fetched.view)


@pytest.mark.parametrize(
    ("fetch_error", "error", "expected"),
    [
        (_fetch_error, ValueError, ValueError),
        (_run_afetch_error, ValueError, NotFound),
        (_fetch_error, FileNotFoundError, FileNotFoundError),
        (_run_afetch_error, FileNotFoundError, FileNotFoundError),
    ],
    ids=[
        "get_pipeline-lookup_error", "aget_pipeline-lookup_error",
        "get_pipeline-no_config_file", "aget_pipeline-no_config_file",
    ])
def test_failed_reload_after_a_miss_releases_the_view(
    fetch_error: Callable[[AnyCache], FailedFetch],
    error: type[Exception],
    expected: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def put_pipeline(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        raise error("the reload failed")

    monkeypatch.setattr(AnnotationMixin, "put_pipeline", put_pipeline)

    failed = fetch_error(StubCache(misses=1))

    assert failed.raised is expected
    assert _is_released(failed.view)


@pytest.mark.parametrize(
    ("fetch_error", "expected"),
    [(_fetch_error, ValueError), (_run_afetch_error, NotFound)],
    ids=["get_pipeline", "aget_pipeline"])
def test_failed_access_check_after_a_miss_releases_the_view(
    fetch_error: Callable[[AnyCache], FailedFetch],
    expected: type[Exception],
    reloads: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def check_access(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        if reloads:
            raise ValueError("the pipeline has another owner")

    monkeypatch.setattr(
        AnnotationMixin, "_check_pipeline_access", check_access)

    failed = fetch_error(StubCache(misses=1))

    assert failed.raised is expected
    assert reloads == [PIPELINE_ID]
    assert _is_released(failed.view)


async def _acancelled_fetch(
    cache: AnyCache, started: threading.Event,
    before_cancel: Callable[[], None] | None = None,
) -> weakref.ref[AnnotationMixin]:
    """Cancel a fetch once its off-loop call has ``started``.

    ``before_cancel`` runs on the loop thread, so it blocks the loop.

    ``asyncio.wait`` does not raise the ``CancelledError`` here, so its
    traceback does not hold this frame.
    """
    view = AsyncAnnotationBaseView()
    view.lru_cache = cast(LRUPipelineCache, cache)
    user = WebAnnotationAnonymousUser(session_id="s")
    task = asyncio.create_task(view.aget_pipeline(PIPELINE_ID, user))
    assert await asyncio.to_thread(started.wait, TIMEOUT)
    if before_cancel is not None:
        before_cancel()
    task.cancel()
    await asyncio.wait([task])
    assert task.cancelled()
    return weakref.ref(view)


@pytest.mark.parametrize(
    "off_loop_call", ["put_pipeline", "_check_pipeline_access"])
def test_cancelled_fetch_releases_the_view_when_its_worker_fails(
    off_loop_call: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker thread fails after the request has gone."""
    started = threading.Event()
    cancelled = threading.Event()

    def fail_late(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        started.set()
        cancelled.wait(TIMEOUT)
        raise ValueError("the pipeline does not exist")

    monkeypatch.setattr(AnnotationMixin, off_loop_call, fail_late)

    view = asyncio.run(_acancelled_fetch(StubCache(misses=1), started))
    cancelled.set()

    assert _is_released(view)


@pytest.mark.parametrize(
    "off_loop_call", ["put_pipeline", "_check_pipeline_access"])
def test_fetch_cancelled_after_its_worker_fails_releases_the_view(
    off_loop_call: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker thread fails before the request sees the cancellation."""
    started = threading.Event()
    may_fail = threading.Event()

    def fail(
        _view: AnnotationMixin, _pipeline_id: str, _user: BaseUser,
    ) -> None:
        started.set()
        may_fail.wait(TIMEOUT)
        raise ValueError("the pipeline does not exist")

    def finish_worker() -> None:
        may_fail.set()
        # The executor has one thread, so this job runs after the worker.
        SyncToAsync.single_thread_executor.submit(int).result(TIMEOUT)

    monkeypatch.setattr(AnnotationMixin, off_loop_call, fail)

    view = asyncio.run(_acancelled_fetch(
        StubCache(misses=1), started, before_cancel=finish_worker))

    assert _is_released(view)
