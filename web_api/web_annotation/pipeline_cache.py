"""Module for thread-safe annotation utilities."""
import asyncio
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock
from types import TracebackType
from typing import TypeVar

from django.conf import settings
from gain import logging
from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import (
    AnnotationPreamble,
    AnnotatorInfo,
    Attribute,
    RawPipelineConfig,
)
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.annotation_pipeline import AnnotationPipeline, Annotator
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.utils.log_safety import escape_unsafe_characters
from gain.utils.zulip_logging import zulip_logger

from web_annotation.collector_pause import COLLECTOR_PAUSE
from web_annotation.executor import TaskExecutor, ThreadedTaskExecutor

logger = logging.getLogger(__name__)


def _load_test_build_delay() -> float:
    """Return the injected, deterministic build delay in seconds.

    LOAD-TEST AID (iossifovlab/gain#164). Gated by the
    ``GPFWA_BUILD_DELAY_SECONDS`` environment variable; **defaults to 0.0, i.e.
    a true no-op**, so this is safe to leave in production code. When set to a
    positive float it makes every GRR pipeline build sleep that long on the
    loader thread, simulating a slow GRR build deterministically. This lets the
    load harness in ``web_annotation/loadtest/`` dial contention without
    depending on a real slow GRR. A malformed value is ignored (treated as 0.0)
    so a typo can never take the build path down.
    """
    raw = os.environ.get("GPFWA_BUILD_DELAY_SECONDS")
    if not raw:
        return 0.0
    try:
        delay = float(raw)
    except ValueError:
        logger.warning(
            "ignoring invalid GPFWA_BUILD_DELAY_SECONDS=%r (not a float)", raw)
        return 0.0
    return max(0.0, delay)


def _warn_if_slow_build(
    pipeline_id: str, seconds: float, outcome: str, detail: str = "",
) -> None:
    """Log one Zulip warning when a build ran longer than the setting.

    ``detail`` goes on the second line of the message.
    """
    limit = float(settings.PIPELINE_BUILD_WARN_SECONDS)
    if limit <= 0.0 or seconds <= limit:
        return
    # A build exception can copy text of the pipeline config into its
    # message, so the text is escaped before it reaches the log (gain#655).
    # ZulipHandler renders the first line of a message as a markdown
    # heading outside its code fence, so the exception text goes on the
    # second line, inside the fence.
    message = escape_unsafe_characters(
        f"slow pipeline build: pipeline {pipeline_id} took "
        f"{seconds:.2f} s (limit {limit:g} s), {outcome}")
    if detail:
        message = f"{message}\n{escape_unsafe_characters(detail)}"
    zulip_logger().warning("%s", message)


class PipelineNotCached(Exception):
    """A pipeline id is not present in the cache.

    A dedicated type so callers can distinguish a genuine cache-miss (reload
    and retry) from a pipeline *build* failure -- both of which would
    otherwise be a bare ``ValueError`` (the annotation factory raises
    ``ValueError`` for bad configs). See iossifovlab/gain#150 review.
    """


class BuildCancelled(Exception):
    """The shared build future was cancelled (e.g. by a force-reload).

    The build future is *shared* across every concurrent reader, so a single
    request awaiting it must NOT cancel it on its own. When a force/config
    reload cancels the shared future, an awaiter sees this
    sentinel (rather than a bare ``asyncio.CancelledError``, which is
    indistinguishable from the awaiting task itself being cancelled) and
    retries against a freshly re-loaded entry. See iossifovlab/gain#163.
    """


class PipelineClosed(Exception):
    """The pipeline was closed by the cache and is retired for good.

    The cache closes a pipeline when it drops the pipeline's entry, for
    example when a save of the same id replaces it. A caller that still
    holds the pipeline gets this exception from ``open``, ``annotate`` and
    ``batch_annotate``, and gets the pipeline of the id again.
    """


_T = TypeVar("_T")


def _settle(waiter: "asyncio.Future[None]") -> None:
    """Wake the request that waits for a finished shared build future.

    Runs on the event-loop thread (scheduled via ``call_soon_threadsafe``).
    """
    if not waiter.done():
        waiter.set_result(None)


async def await_build(future: "Future[_T]") -> _T:
    """Await a *shared* build future without cancelling it on caller-cancel.

    Bridges a blocking ``concurrent.futures.Future`` (prod) -- or the test
    ``FakeFuture``, which the executor exposes typed as ``Future`` -- onto the
    running event loop via a per-request one-shot ``loop.create_future()``
    waiter. ``add_done_callback`` + ``call_soon_threadsafe`` settle the waiter
    when the shared build finishes.

    Cancelling the awaiting task cancels only the per-request ``waiter``, never
    the shared ``future`` (so a force-reloaded build that *is* cancelled
    surfaces as ``BuildCancelled``, not a spurious propagation). This is why a
    bare ``asyncio.wrap_future`` is wrong here -- it would cancel the shared
    build on caller-cancel and could not distinguish the two cancel sources.

    The waiter carries no outcome, only the end of the build. A waiter that
    held the exception would make a reference cycle: the traceback of the
    exception holds this frame, and this frame holds the waiter
    (iossifovlab/gain#2810).

    The method drops ``future`` when it ends, for the same reason: a failed
    future holds its exception, the traceback of the exception holds this
    frame, and this frame would hold the future. The cycle would keep the
    frames of the callers, with their local variables, until a full garbage
    collection. A caller that keeps the future in a local variable or a
    parameter makes the same cycle through its own frame, so it must drop
    the future too. A caller that passes the future inline has nothing to
    drop (iossifovlab/gain#2812).
    """
    loop = asyncio.get_running_loop()
    waiter: asyncio.Future[None] = loop.create_future()

    def _on_done(_source: "Future[_T]") -> None:
        loop.call_soon_threadsafe(_settle, waiter)

    try:
        # For an already-done future (e.g. the test FakeFuture, which fires its
        # callbacks immediately at add_done_callback time) this still schedules
        # the settle on the loop, so the await below resolves on the next loop
        # turn.
        future.add_done_callback(_on_done)
        await waiter
        if future.cancelled():
            raise BuildCancelled
        return future.result()
    finally:
        del future


class LoggedLock:
    """Lock wrapper that logs acquire and release events."""

    def __init__(self, name: str) -> None:
        self._lock = Lock()
        self._name = name

    def __enter__(self) -> "LoggedLock":
        thread = threading.current_thread().name
        logger.debug("[%s] thread %s requesting lock", self._name, thread)
        self._lock.acquire()
        logger.debug("[%s] thread %s acquired lock", self._name, thread)
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        thread = threading.current_thread().name
        self._lock.release()
        logger.debug("[%s] thread %s released lock", self._name, thread)


class LoggedRLock:
    """RLock wrapper that logs acquire and release events."""

    def __init__(self, name: str) -> None:
        self._lock = RLock()
        self._name = name
        self._owner: int | None = None
        self._depth = 0

    def __enter__(self) -> "LoggedRLock":
        thread = threading.current_thread()
        reentrant = self._owner == thread.ident
        if reentrant:
            logger.debug(
                "[%s] thread %s re-entering lock (depth %d)",
                self._name, thread.name, self._depth + 1)
        else:
            logger.debug(
                "[%s] thread %s requesting lock", self._name, thread.name)
        self._lock.acquire()
        self._owner = thread.ident
        self._depth += 1
        if not reentrant:
            logger.debug(
                "[%s] thread %s acquired lock", self._name, thread.name)
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        thread = threading.current_thread()
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
            self._lock.release()
            logger.debug(
                "[%s] thread %s released lock", self._name, thread.name)
        else:
            self._lock.release()
            logger.debug(
                "[%s] thread %s exiting re-entrant lock (depth %d)",
                self._name, thread.name, self._depth)


# The name of the open flag of the wrapped pipeline. The setter of
# ThreadSafePipeline._is_open writes it through a variable, because the flag
# is private to AnnotationPipeline.
_IS_OPEN = "_is_open"


class ThreadSafePipeline(AnnotationPipeline):
    """Thread-safe annotation pipeline wrapper.

    Each attribute of :class:`AnnotationPipeline` reads and writes the
    attribute of the wrapped pipeline.
    """

    def __init__(
        self, pipeline: AnnotationPipeline, pipeline_id: str = "unknown",
    ):  # pylint: disable=super-init-not-called
        self.pipeline = pipeline
        self.pipeline_id = pipeline_id
        self.lock = LoggedLock(f"pipeline:{pipeline_id}")
        self._retired = False

    @property
    def annotators(self) -> list[Annotator]:
        """Return the list of annotators in the pipeline."""
        return self.pipeline.annotators

    @annotators.setter
    def annotators(self, value: list[Annotator]) -> None:
        self.pipeline.annotators = value

    @property
    def preamble(self) -> AnnotationPreamble | None:
        """Return the pipeline's preamble."""
        return self.pipeline.preamble

    @preamble.setter
    def preamble(self, value: AnnotationPreamble | None) -> None:
        self.pipeline.preamble = value

    @property
    def raw(self) -> RawPipelineConfig:
        """Return the pipeline's raw configuration."""
        return self.pipeline.raw

    @raw.setter
    def raw(self, value: RawPipelineConfig) -> None:
        self.pipeline.raw = value

    @property
    def repository(self) -> GenomicResourceRepo:
        """Return the pipeline's repository"""
        return self.pipeline.repository

    @repository.setter
    def repository(self, value: GenomicResourceRepo) -> None:
        self.pipeline.repository = value

    @property
    def _is_open(self) -> bool:
        """Return whether the pipeline is open."""
        return self.pipeline._is_open  # ruff: ignore[private-member-access]

    @_is_open.setter
    def _is_open(self, value: bool) -> None:
        setattr(self.pipeline, _IS_OPEN, value)

    def get_info(self) -> list[AnnotatorInfo]:
        return self.pipeline.get_info()

    def get_attributes(self) -> list[Attribute]:
        return self.pipeline.get_attributes()

    def get_attribute_info(
            self, attribute_name: str) -> Attribute | None:
        return self.pipeline.get_attribute_info(attribute_name)

    def get_resource_ids(self) -> set[str]:
        return self.pipeline.get_resource_ids()

    def get_annotator_by_attribute_info(
        self, attribute_info: Attribute,
    ) -> Annotator | None:
        return self.pipeline.get_annotator_by_attribute_info(attribute_info)

    def add_annotator(self, annotator: Annotator) -> None:
        with self.lock:
            self.pipeline.add_annotator(annotator)

    def _refuse_if_retired(self) -> None:
        """Raise ``PipelineClosed`` once ``close`` has run.

        Must be called while holding ``lock``.
        """
        if self._retired:
            raise PipelineClosed(
                f"Pipeline {self.pipeline_id} was closed by the cache")

    def annotate(
        self, annotatable: Annotatable | None,
        context: dict | None = None,
    ) -> dict:
        with self.lock:
            self._refuse_if_retired()
            return self.pipeline.annotate(annotatable, context)

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],
        contexts: list[dict] | None = None,
        batch_work_dir: str | None = None,
    ) -> list[dict]:
        with self.lock:
            self._refuse_if_retired()
            return self.pipeline.batch_annotate(
                annotatables, contexts=contexts, batch_work_dir=batch_work_dir,
            )

    def open(self) -> AnnotationPipeline:
        with self.lock:
            self._refuse_if_retired()
            return self.pipeline.open()

    def close(self) -> None:
        """Close the wrapped pipeline and retire this wrapper for good.

        After ``close``, ``open``, ``annotate`` and ``batch_annotate`` raise
        ``PipelineClosed`` and leave the wrapped pipeline closed.
        """
        with self.lock:
            self._retired = True
            self.pipeline.close()

    def print(self) -> None:
        self.pipeline.print()

    def __enter__(self) -> AnnotationPipeline:
        return self

    def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_value: BaseException | None,
            exc_tb: TracebackType | None) -> bool:
        if exc_type is not None:
            logger.error(
                "exception during annotation: %s, %s, %s",
                exc_type, exc_value, exc_tb)
        self.close()
        return exc_type is None


class _LoadAnnouncements:
    """Announce one build's status: ``loading`` first, then its outcome.

    ``begin`` announces ``loading``; ``finish`` and ``fail`` announce the
    terminal status. A terminal status that arrives before ``begin`` has
    run is held back and announced by ``begin`` right after ``loading``,
    so the terminal announcement never waits and never blocks the thread
    that reports it. Once ``dropped`` is set the terminal status is not
    announced at all, including one still held back. An exception raised
    by the terminal announcement is logged, never propagated, so it
    cannot fail the build.
    """

    def __init__(
        self,
        dropped: threading.Event,
        *,
        begin: Callable[[], None] | None,
        finish: Callable[[], None] | None,
        fail: Callable[[BaseException], None] | None,
    ) -> None:
        self._dropped = dropped
        self._begin = begin
        self._finish = finish
        self._fail = fail
        self._lock = Lock()
        self._begun = False
        self._held: Callable[[], None] | None = None

    def begin(self) -> None:
        """Announce ``loading``, then any terminal status held back.

        The held terminal status is announced even when announcing
        ``loading`` raises.
        """
        try:
            if self._begin is not None:
                self._begin()
        finally:
            with self._lock:
                self._begun = True
                held, self._held = self._held, None
            if held is not None:
                held()

    def finish(self) -> None:
        """Announce ``loaded``, after ``loading``."""
        if self._finish is not None:
            self._terminal(self._finish)

    def fail(self, exception: BaseException) -> None:
        """Announce ``failed`` with ``exception``, after ``loading``."""
        if self._fail is not None:
            fail = self._fail
            self._terminal(lambda: fail(exception))

    def _terminal(self, announce: Callable[[], None]) -> None:
        # A terminal announcement that raises is logged and swallowed,
        # whether it was held or runs live on the loader thread: it must
        # never fail the build it announces.
        def unless_dropped() -> None:
            if self._dropped.is_set():
                return
            try:
                announce()
            except Exception:  # pylint: disable=broad-except
                logger.exception("Error announcing pipeline status")

        with self._lock:
            if not self._begun:
                self._held = unless_dropped
                return
        unless_dropped()


@dataclass
class LoadingDetails:
    """Utility for identifying which pipeline is being loaded.

    ``dropped`` is set once the entry leaves the cache. Its build may still
    be running; from then on it reports nothing.

    ``last_used`` is the time of the last use of the entry, on the clock of
    the cache.

    ``replaced`` holds the builds that this entry replaced under the same
    id. It is emptied when the build of this entry ends.
    """
    config_hash: int
    pipeline_id: str
    future: Future[ThreadSafePipeline]
    dropped: threading.Event
    last_used: float
    replaced: list[Future[ThreadSafePipeline]] = field(default_factory=list)

    def __hash__(self) -> int:
        return hash(self.pipeline_id)


class LRUPipelineCache:
    """LRU cache that wraps and provides thread-safe annotation pipelines.

    A pipeline build that has started is never timed out: its loader thread
    runs until the build finishes. Its cache entry is removed only by
    capacity eviction of an unpinned entry, by the idle limit, by a
    force/config reload, by an unload, or by a reader finding the build
    cancelled by the loader pool (see ``_unload_cancelled_build``).

    Each put first drops the idle entries: those that nobody used for more
    than ``idle_limit_seconds``. A limit of 0 or less drops nothing. A put,
    ``get_pipeline``, ``aget_pipeline`` and ``get_pipeline_future`` are
    uses. The status reads are not. An entry stays, whatever its idle time,
    when its id is the one being put or is in ``exempt_ids``, when it is
    pinned, or when its build is unfinished. Capacity eviction can still
    drop an exempt entry.

    ``load_timeout`` is passed to the loader pool as its ``job_timeout``;
    see ``ThreadedTaskExecutor`` for what that does and does not cancel.

    Automatic garbage collection is off in the whole process while a build
    of any cache runs, the ``open()`` of the pipeline included. A build
    makes millions of objects, which would start full collections, and a
    full collection stops every thread of the backend. When the last
    parallel build ends, also when it fails, ``gc.freeze()`` excludes the
    objects in memory from later collections, and automatic collection
    returns to its state before the first build. Without the freeze, the
    first full collection after a build would visit all the new objects.

    Only reference counts free a frozen object. A reference cycle that
    holds a pipeline therefore keeps it in memory until the process stops,
    also after the pipeline leaves the cache.
    """

    def __init__(
        self,
        grr: GenomicResourceRepo,
        capacity: int,
        load_workers: int = 8,
        load_timeout: float = 5 * 60,
        *,
        idle_limit_seconds: float = 0.0,
        exempt_ids: Iterable[str] = (),
        clock: Callable[[], float] = time.monotonic,
    ):
        self._grr = grr
        self._clock = clock
        # Typed to the TaskExecutor interface (the cache only uses .execute).
        # Production uses ThreadedTaskExecutor for real concurrency; tests may
        # swap in a SequentialTaskExecutor, now behaviorally interchangeable on
        # the failure path too (FakeFuture honors exceptions, gain#154).
        self._load_executor: TaskExecutor = ThreadedTaskExecutor(
            max_workers=load_workers,
            job_timeout=load_timeout,
            thread_name_prefix="pipeline-loader",
        )

        self.capacity = capacity
        self.idle_limit_seconds = idle_limit_seconds
        self.exempt_ids = frozenset(exempt_ids)
        self._cache: dict[str, LoadingDetails] = {}
        self._pipeline_callbacks: dict[str, Callable | None] = {}
        self._cache_lock: LoggedRLock = LoggedRLock("pipeline_cache")
        self._order: list[str] = []
        # Refcount of pipelines currently being resolved by a get_pipeline
        # caller, keyed by pipeline_id (the cache key / name) -- NOT by the
        # identity of a particular LoadingDetails entry. A pinned (in-use)
        # pipeline is never chosen for LRU eviction (#140) or dropped at the
        # idle limit, so neither takes it from under an in-flight caller.
        # The pin is name-scoped: a force/config-change delete+re-put of the
        # same id pops the pin, so a concurrent awaiter is no longer pinning
        # the replacement entry -- that residual case is recovered by the
        # reload-on-miss retry in AnnotationBaseView.get_pipeline, not here.
        self._in_use: dict[str, int] = {}

    def has_pipeline(
        self, pipeline_id: str,
    ) -> bool:
        """Check if a pipeline is in the cache.

        The check is not a use of the pipeline.
        """
        with self._cache_lock:
            return pipeline_id in self._cache

    def is_pipeline_loaded(
        self, pipeline_id: str,
    ) -> bool:
        """Check if a pipeline is loaded.

        A finished-but-failed load is *not* loaded: ``Future.done()`` is True
        for a failed future too, so check that it completed without an
        exception (resource validation is deferred to this load, #150 H1, so
        failed builds are an expected state). The check is not a use of the
        pipeline.
        """
        with self._cache_lock:
            entry = self._cache.get(pipeline_id)
            if entry is None or not entry.future.done():
                return False
            try:
                return entry.future.exception() is None
            except CancelledError:
                return False

    def get_pipeline_error(
        self, pipeline_id: str,
    ) -> BaseException | None:
        """Return the build exception of a finished-but-failed load, else None.

        Lets the listing surface a 'failed' status with a reason after a page
        refresh (#155): the cache retains the failed future, so the exception
        that broke the deferred build is still recoverable. The status lasts
        until the entry leaves the cache, for example at the idle limit.
        Returns None for loaded, in-flight, cancelled, or not-cached
        pipelines. The call is not a use of the pipeline.
        """
        with self._cache_lock:
            entry = self._cache.get(pipeline_id)
            if entry is None or not entry.future.done():
                return None
            try:
                return entry.future.exception()
            except CancelledError:
                return None

    @staticmethod
    def _load_pipeline_raw(
        raw: str,
        grr: GenomicResourceRepo,
        pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        thread = threading.current_thread().name
        logger.debug(
            "thread %s loading pipeline %s", thread, pipeline_id)
        # LOAD-TEST AID (iossifovlab/gain#164): deterministic, env-gated build
        # delay -- a true no-op unless GPFWA_BUILD_DELAY_SECONDS is set. Runs on
        # the loader thread (the same place a slow real GRR build would block),
        # so the async path's off-thread await is exercised faithfully.
        build_delay = _load_test_build_delay()
        if build_delay > 0.0:
            time.sleep(build_delay)
        # The work dir is a setting under the data storage dir: the container
        # cwd is root-owned, so a path under it EPERMs once the process runs
        # as a non-root uid (gain#276). This is the editor / pipeline_status
        # path, which is what the healthcheck exercises.
        pipeline = ThreadSafePipeline(
            load_pipeline_from_yaml(
                raw, grr, work_dir=Path(settings.PIPELINE_WORK_DIR)),
            pipeline_id)
        pipeline.open()
        logger.debug(
            "thread %s finished loading pipeline %s", thread, pipeline_id)
        return pipeline

    def _timed_load_pipeline_raw(
        self,
        raw: str,
        grr: GenomicResourceRepo,
        pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        """Build a pipeline and warn on Zulip when the build is slow.

        Runs on the loader thread, so the measured time is the build
        itself and not the wait in the queue of the loader pool. A build
        that runs longer than ``settings.PIPELINE_BUILD_WARN_SECONDS``
        logs one warning through ``zulip_logger()`` when it ends. A value
        of 0 or less turns the warning off. The result of the build, or
        its exception, passes through unchanged.
        """
        started = time.monotonic()
        try:
            with COLLECTOR_PAUSE.hold():
                pipeline = self._load_pipeline_raw(
                    raw=raw, grr=grr, pipeline_id=pipeline_id)
        except Exception as exc:
            first_line = str(exc).split("\n", 1)[0]
            _warn_if_slow_build(
                pipeline_id, time.monotonic() - started,
                f"failed: {type(exc).__name__}", first_line)
            raise
        _warn_if_slow_build(
            pipeline_id, time.monotonic() - started,
            "loaded; resources: "
            f"{', '.join(sorted(pipeline.get_resource_ids()))}")
        return pipeline

    def _evictable_pipeline_id(self) -> str | None:
        """Return the LRU pipeline id that is not pinned in-use.

        Must be called while holding ``self._cache_lock``. Returns ``None``
        when every cached pipeline is currently being resolved by a
        ``get_pipeline`` caller; in that case the caller skips eviction and
        the cache is allowed to exceed capacity briefly rather than evict an
        in-flight pipeline out from under its requester (#140).
        """
        for pipeline_id in self._order:
            if self._in_use.get(pipeline_id, 0) == 0:
                return pipeline_id
        return None

    def _detach_idle_locked(
        self, *, keep_id: str,
    ) -> list[tuple[LoadingDetails, Callable | None]]:
        """Remove every idle entry but ``keep_id`` from the cache dict.

        An exempt entry, a pinned entry and an entry with an unfinished
        build stay.

        Must be called while holding ``_cache_lock``. Returns what the
        caller passes to ``_close_detached`` *outside* the lock.
        """
        if self.idle_limit_seconds <= 0:
            return []
        now = self._clock()
        idle = [
            pipeline_id for pipeline_id, entry in self._cache.items()
            if now - entry.last_used > self.idle_limit_seconds
            and pipeline_id != keep_id
            and pipeline_id not in self.exempt_ids
            and self._in_use.get(pipeline_id, 0) == 0
            and entry.future.done()
        ]
        return [
            self._detach_pipeline_locked(pipeline_id, do_cancel=False)
            for pipeline_id in idle
        ]

    def put_pipeline(  # pylint: disable=too-many-arguments
        self,
        pipeline_id: str,
        pipeline_config: str,
        *,
        begin_load_callback: Callable[[], None] | None = None,
        finish_load_callback: Callable[[], None] | None = None,
        fail_load_callback: Callable[[BaseException], None] | None = None,
        delete_callback: Callable[[LoadingDetails], None] | None = None,
        force: bool = False,
    ) -> None:
        """Put a pipeline into the cache.

        Every put, also one that starts no build, first drops the other
        entries that passed the idle limit.

        A put that starts a build announces it through the callbacks:
        ``begin_load_callback`` (``loading``) on the calling thread, then
        exactly one of ``finish_load_callback`` (``loaded``) or
        ``fail_load_callback`` (``failed``, with the build's exception).
        The terminal callback never runs before ``begin_load_callback``
        has returned: an outcome reported earlier is held and announced
        right after ``loading``, on the calling thread, outside the cache
        lock. It is still announced when ``begin_load_callback`` is
        ``None`` or raises. A build whose entry leaves the cache before its
        outcome is announced announces no outcome. Neither does a build
        cancelled before it runs (the loader pool's ``job_timeout`` sweep,
        or a shutdown that cancels queued work), even though its entry
        stays cached: its subscribers stay on ``loading`` until a resync,
        and the next put of that id rebuilds it like a failed one.

        A put whose cached entry already has this config starts no build:
        it announces the outcome of that entry's build if it has finished,
        and nothing while it is still in flight.

        A put that replaces the pipeline of a cached id closes the old
        pipeline at once, but holds a reference to it until the new build
        ends, also when that build fails. The new build then reuses the
        gene models and the liftover chains that both configs name.

        A failed build stays cached with its exception, and the traceback
        of that exception can hold gene models and liftover chains that
        the build already had. They go when the entry leaves the cache, or
        when a view reports the failure and drops the traceback.

        The callbacks are one-shot; nothing replays a status to a
        subscriber that missed it.
        """
        pipeline_config_hash = hash(pipeline_config)
        started = time.time()
        thread = threading.current_thread().name
        logger.debug(
            "thread %s calling put_pipeline for %s", thread, pipeline_id)
        same_config = False
        same_config_future: Future[ThreadSafePipeline] | None = None
        replaced: list[Future[ThreadSafePipeline]] = []
        with self._cache_lock:
            detached = self._detach_idle_locked(keep_id=pipeline_id)
            if pipeline_id in self._cache:
                details = self._cache[pipeline_id]
                # A build the loader pool cancelled on its own (its
                # job_timeout sweep) will never produce a pipeline: rebuild
                # it like a failed one.
                existing_failed = details.future.cancelled() or (
                    details.future.done()
                    and details.future.exception() is not None
                )
                if (
                    details.config_hash == pipeline_config_hash
                    and not force
                    and not existing_failed
                ):
                    same_config = True
                    same_config_future = details.future
                    self._mark_used_locked(details)
                else:
                    # Copied before the detach: it cancels a queued build,
                    # and the end of that build empties its own list.
                    replaced = [details.future, *details.replaced]
                    detached.append(self._detach_pipeline_locked(pipeline_id))

            if not same_config:
                while len(self._cache) >= self.capacity:
                    evict_id = self._evictable_pipeline_id()
                    if evict_id is None:
                        logger.warning(
                            "pipeline cache temporarily over capacity: all %d "
                            "entries are pinned in-use, cannot evict to make "
                            "room for %s",
                            len(self._cache), pipeline_id,
                        )
                        break
                    detached.append(
                        self._detach_pipeline_locked(evict_id, do_cancel=False))

                dropped = threading.Event()
                announcements = _LoadAnnouncements(
                    dropped,
                    begin=begin_load_callback,
                    finish=finish_load_callback,
                    fail=fail_load_callback,
                )
                pipeline_future = self._load_executor.execute(
                    self._timed_load_pipeline_raw,
                    raw=pipeline_config,
                    grr=self._grr,
                    pipeline_id=pipeline_id,
                    callback_success=announcements.finish,
                    callback_failure=announcements.fail,
                )

                loading_details = LoadingDetails(
                    pipeline_id=pipeline_id,
                    config_hash=pipeline_config_hash,
                    future=pipeline_future,
                    dropped=dropped,
                    last_used=self._clock(),
                    replaced=replaced,
                )
                # The future keeps this callback after the build ends, so
                # the callback holds only the list, which it empties.
                pipeline_future.add_done_callback(
                    lambda _built: replaced.clear())

                self._pipeline_callbacks[pipeline_id] = delete_callback
                self._cache[pipeline_id] = loading_details
                self._order.append(pipeline_id)

        for old_details, old_delete_cb in detached:
            self._close_detached(old_details, old_delete_cb)

        if same_config:
            # The cached entry already has this exact config. Only announce a
            # terminal status if its load has finished, and make it match the
            # outcome: a cached failed load must not be reported as loaded
            # (#150 H1 follow-up). If the load is still in flight, fire
            # nothing -- its own begin/finish/fail callbacks will announce it.
            fut = same_config_future
            if fut is not None and fut.done():
                try:
                    exc = fut.exception()
                except CancelledError:
                    exc = None
                if exc is not None:
                    if fail_load_callback is not None:
                        fail_load_callback(exc)
                elif finish_load_callback is not None:
                    finish_load_callback()
            return

        announcements.begin()

        elapsed = time.time() - started
        logger.debug(
            "put pipeline %s in %.2f seconds", pipeline_id, elapsed)

    def get_pipeline_future(
        self, pipeline_id: str,
    ) -> Future[ThreadSafePipeline]:
        """Get a pipeline future by its ID."""
        return self._resolve_entry(pipeline_id).future

    def _resolve_entry(self, pipeline_id: str) -> LoadingDetails:
        """Return the cache entry of the id and count the call as a use."""
        started = time.time()
        logger.debug(
            "thread %s calling get_pipeline_future for %s",
            threading.current_thread().name, pipeline_id)
        with self._cache_lock:
            if pipeline_id not in self._cache:
                raise PipelineNotCached(
                    f"Pipeline {pipeline_id} not found")
            entry = self._cache[pipeline_id]
            self._mark_used_locked(entry)
            elapsed = time.time() - started
            logger.debug(
                "get_pipeline_future %s in %.2f seconds", pipeline_id, elapsed)
            return entry

    def _mark_used_locked(self, entry: LoadingDetails) -> None:
        """Renew the idle time of the entry; make it most recently used.

        Must be called while holding ``_cache_lock``, for a cached entry.
        """
        entry.last_used = self._clock()
        self._order.remove(entry.pipeline_id)
        self._order.append(entry.pipeline_id)

    def _detach_pipeline_locked(
        self, pipeline_id: str, *, do_cancel: bool = True,
    ) -> tuple[LoadingDetails, Callable | None]:
        """Remove a pipeline entry from the cache dict.

        Must be called while holding ``_cache_lock``, for an id that is
        cached. Returns ``(details, delete_cb)`` so the caller can close
        the pipeline *outside* the lock. With ``do_cancel=True`` (the
        default) an unfinished future is also cancelled, which stops a
        build still queued for a loader thread; a build that is already
        running cannot be cancelled and runs to completion.
        """
        details = self._cache.pop(pipeline_id)
        delete_cb = self._pipeline_callbacks.pop(pipeline_id)
        details.dropped.set()
        self._order.remove(pipeline_id)
        self._in_use.pop(pipeline_id, None)
        if do_cancel and not details.future.done():
            details.future.cancel()
        return details, delete_cb

    @staticmethod
    def _close_detached(
        details: LoadingDetails,
        delete_cb: Callable | None,
    ) -> None:
        """Close a detached pipeline and call its delete callback.

        The delete callback runs now, whether or not the build has
        finished. The pipeline is closed once its build finishes: now, if
        it has already finished, otherwise on the loader thread when it
        does. A build that failed or was cancelled has nothing to close.

        Must be called *outside* ``_cache_lock`` — ``pipeline.close()``
        can block while holding the pipeline's own lock.
        """
        pipeline_id = details.pipeline_id

        def close_built_pipeline(
            built: Future[ThreadSafePipeline],
        ) -> None:
            if built.cancelled() or built.exception() is not None:
                return
            try:
                built.result().close()
            except Exception:  # pylint: disable=broad-except
                logger.exception(
                    "Error during pipeline close for %s", pipeline_id)

        details.future.add_done_callback(close_built_pipeline)
        if delete_cb:
            try:
                delete_cb(details)
            except Exception:  # pylint: disable=broad-except
                logger.exception(
                    "Error during pipeline deletion"
                    "callback for %s", pipeline_id)

    def _pin_pipeline(self, pipeline_id: str) -> bool:
        """Mark a cached pipeline as in-use so it is skipped by eviction.

        Returns ``True`` if the pipeline was present and pinned, ``False`` if
        it is not (currently) in the cache. Pinning under ``_cache_lock`` is
        atomic with the cache-membership check, so the pin reliably prevents
        *capacity-driven* eviction of an in-flight pipeline. It does not by
        itself close every removal window (the view's check-then-act between
        put_pipeline and get_pipeline, or a force/config reload can still
        race); those residual windows are recovered by the
        reload-on-miss retry in AnnotationBaseView.get_pipeline.
        """
        with self._cache_lock:
            if pipeline_id not in self._cache:
                return False
            self._in_use[pipeline_id] = self._in_use.get(pipeline_id, 0) + 1
            return True

    def _unpin_pipeline(self, pipeline_id: str) -> None:
        """Release one in-use reference acquired by ``_pin_pipeline``."""
        with self._cache_lock:
            count = self._in_use.get(pipeline_id, 0)
            if count <= 1:
                self._in_use.pop(pipeline_id, None)
            else:
                self._in_use[pipeline_id] = count - 1

    def _unload_cancelled_build(self, entry: LoadingDetails) -> bool:
        """Unload ``entry`` if its cancelled build is still the cached one.

        A reader whose awaited build was cancelled calls this. An entry that
        has left the cache (``dropped``) was replaced or unloaded: nothing
        is unloaded and the reader re-resolves the id. An entry still cached
        holds a build the loader pool's ``job_timeout`` sweep cancelled
        while it was queued, which will never produce a pipeline: it is
        unloaded and ``True`` returned, so the reader reports a miss for
        the view's reload-on-miss to rebuild.
        """
        with self._cache_lock:
            if entry.dropped.is_set():
                return False
            detached = self._detach_pipeline_locked(entry.pipeline_id)
        self._close_detached(*detached)
        return True

    def unload_if_cancelled(self, pipeline_id: str) -> bool:
        """Unload the cached build of the id if it was cancelled.

        A cancelled build never produces a pipeline, so a reader that does
        not wait for the build calls this and starts a new build when it
        returns ``True``. Returns ``False`` when the id is not cached or its
        build was not cancelled.
        """
        with self._cache_lock:
            entry = self._cache.get(pipeline_id)
            if entry is None or not entry.future.cancelled():
                return False
        return self._unload_cancelled_build(entry)

    def get_pipeline(self, pipeline_id: str) -> ThreadSafePipeline:
        """Get a pipeline by its ID."""
        started = time.time()
        logger.debug(
            "thread %s calling get_pipeline for %s",
            threading.current_thread().name, pipeline_id)
        # Pin the entry before resolving its future so a concurrent
        # capacity-pressure put_pipeline cannot evict it out from under us
        # (#140). The pin only prevents capacity-driven eviction; the entry
        # can still be removed by another path (force/config reload, unload,
        # or it was never cached because of the view's check-then-act
        # window). A build dropped while we waited on it is never returned
        # -- its pipeline gets closed -- so the entry is resolved again, and
        # once the id is no longer cached resolving it raises
        # PipelineNotCached, which the caller
        # (AnnotationBaseView.get_pipeline) recovers via reload-on-miss.
        pinned = self._pin_pipeline(pipeline_id)
        try:
            while True:
                entry = self._resolve_entry(pipeline_id)
                try:
                    pipeline = entry.future.result()
                except CancelledError:
                    if self._unload_cancelled_build(entry):
                        raise PipelineNotCached(
                            f"Pipeline {pipeline_id} build was cancelled",
                        ) from None
                    logger.debug("Retrying to get %s", pipeline_id)
                    continue
                if entry.dropped.is_set():
                    logger.debug(
                        "Retrying to get %s: its build was dropped",
                        pipeline_id)
                    continue
                elapsed = time.time() - started
                logger.debug(
                    "got pipeline %s in %.2f seconds", pipeline_id, elapsed)
                return pipeline
        finally:
            if pinned:
                self._unpin_pipeline(pipeline_id)

    async def aget_pipeline(self, pipeline_id: str) -> ThreadSafePipeline:
        """Async mirror of ``get_pipeline``: await the build off the loop.

        Pins the entry (fast, microsecond lock bookkeeping), awaits the shared
        build future via ``await_build`` so the event-loop thread is never
        parked on ``future.result()``, then unpins in ``finally``. The same
        retry-on-cancel contract as the sync ``get_pipeline`` is expressed here
        through ``BuildCancelled`` (the decoupled-waiter analogue of the sync
        path's ``CancelledError``): a force-reload cancel of the shared
        build loops to re-resolve the (possibly replaced) entry rather than
        surfacing a spurious failure. A build that was dropped while awaited
        is re-resolved the same way, since its pipeline gets closed. A build
        the loader pool cancelled becomes a ``PipelineNotCached``
        (``_unload_cancelled_build``). A genuine
        ``PipelineNotCached`` is left to propagate so the view's reload-on-miss
        retry can recover it.
        """
        started = time.time()
        logger.debug(
            "thread %s calling aget_pipeline for %s",
            threading.current_thread().name, pipeline_id)
        pinned = self._pin_pipeline(pipeline_id)
        try:
            while True:
                entry = self._resolve_entry(pipeline_id)
                try:
                    pipeline = await await_build(entry.future)
                except BuildCancelled:
                    if self._unload_cancelled_build(entry):
                        raise PipelineNotCached(
                            f"Pipeline {pipeline_id} build was cancelled",
                        ) from None
                    logger.debug("Retrying to get %s", pipeline_id)
                    continue
                if entry.dropped.is_set():
                    logger.debug(
                        "Retrying to get %s: its build was dropped",
                        pipeline_id)
                    continue
                elapsed = time.time() - started
                logger.debug(
                    "got pipeline %s in %.2f seconds", pipeline_id, elapsed)
                return pipeline
        finally:
            if pinned:
                self._unpin_pipeline(pipeline_id)

    def unload_pipeline(
        self, pipeline_id: str,
        *,
        do_cancel: bool = True,
    ) -> None:
        """Unload a pipeline from the in-memory cache."""
        logger.debug(
            "thread %s calling unload_pipeline for %s",
            threading.current_thread().name, pipeline_id)
        with self._cache_lock:
            if pipeline_id not in self._cache:
                return
            old_details, old_delete_cb = self._detach_pipeline_locked(
                pipeline_id, do_cancel=do_cancel)
        self._close_detached(old_details, old_delete_cb)
