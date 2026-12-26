# W0621: a test takes a fixture by name. C0116: the test names say what holds.
# R0903: a stub needs no public methods. W0212: a test calls the method of the
# view that awaits the task.
# pylint: disable=W0621,C0116,R0903,W0212
"""A failed pool task leaves no reference cycle in the methods that await it.

A failed future holds its exception, and the traceback of the exception
holds the frames of the callers. These tests turn the cyclic garbage
collector off: a frame that still holds the future then shows as a local
object of a caller that never goes (iossifovlab/gain#2812).

A helper coroutine makes each call, and passes the future inline: a future
in a local variable of the helper is a cycle of the helper itself.
"""
import asyncio
import gc
import time
import weakref
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

import pytest
from gain.annotation.annotatable import Annotatable, Position
from rest_framework.request import Request

from web_annotation.annotation_base_view import AnnotationBaseView
from web_annotation.executor import ThreadedTaskExecutor
from web_annotation.models import BaseUser
from web_annotation.pipeline_cache import (
    PipelineClosed,
    ThreadSafePipeline,
    await_build,
)
from web_annotation.pipelines.views import PipelineValidation
from web_annotation.single_allele_annotation.views import SingleAnnotation

TIMEOUT = 5


class LocalObject:
    """Stand in for an object that a caller holds in a local variable."""


class StubUser:
    """A user with no quota limit."""

    is_unlimited = True

    def get_quota(self) -> None:
        return


class StubRequest:
    """Stand in for a request: a real one holds itself."""

    def __init__(self) -> None:
        self.user = StubUser()


class StubPipeline:
    """A pipeline whose ``annotate`` raises a new exception in each call."""

    def __init__(self, error: type[Exception]) -> None:
        self.annotators: list[Any] = []
        self.error = error

    def annotate(
        self, _annotatable: Annotatable, _context: dict[str, Any],
    ) -> dict[str, Any]:
        raise self.error("the annotate failed")


@dataclass
class FailedAnnotation:
    """What a failed annotation leaves: weak references only."""

    pipeline: weakref.ref[StubPipeline]
    request: weakref.ref[StubRequest]


@pytest.fixture(autouse=True)
def no_cyclic_gc() -> Iterator[None]:
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture
def executor() -> Iterator[ThreadedTaskExecutor]:
    pool = ThreadedTaskExecutor(
        max_workers=1, thread_name_prefix="test-releases")
    try:
        yield pool
    finally:
        pool.shutdown()


def _fail() -> None:
    raise ValueError("the task failed")


def _is_released(ref: weakref.ref) -> bool:
    """Wait until the object is dead.

    The worker thread drops its last reference shortly after the caller
    gets the result.
    """
    deadline = time.monotonic() + TIMEOUT
    while ref() is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    return ref() is None


async def _await_failed_build(
    executor: ThreadedTaskExecutor,
) -> weakref.ref[LocalObject]:
    local = LocalObject()
    try:
        await await_build(executor.execute(_fail))
    except ValueError:
        return weakref.ref(local)
    raise AssertionError("the task did not fail")


def test_await_build_of_a_failed_task_releases_the_caller(
    executor: ThreadedTaskExecutor,
) -> None:
    local = asyncio.run(_await_failed_build(executor))

    assert _is_released(local)


async def _fail_to_annotate(
    error: type[Exception], monkeypatch: pytest.MonkeyPatch,
) -> FailedAnnotation:
    pipeline = StubPipeline(error)
    request = StubRequest()
    pipeline_ref = weakref.ref(pipeline)

    async def aget_pipeline(
        _view: SingleAnnotation, _pipeline_id: str, _user: BaseUser,
    ) -> ThreadSafePipeline:
        await asyncio.sleep(0)
        return cast(ThreadSafePipeline, pipeline_ref())

    monkeypatch.setattr(SingleAnnotation, "aget_pipeline", aget_pipeline)
    try:
        await SingleAnnotation()._annotate_with_pipeline(
            cast(Request, request), "p", Position("chr1", 1))
    except error:
        return FailedAnnotation(pipeline_ref, weakref.ref(request))
    raise AssertionError("the annotation did not fail")


@pytest.mark.parametrize("error", [ValueError, PipelineClosed])
def test_failed_annotate_releases_the_pipeline_and_the_request(
    error: type[Exception],
    executor: ThreadedTaskExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AnnotationBaseView, "ANNOTATE_EXECUTOR", executor)

    failed = asyncio.run(_fail_to_annotate(error, monkeypatch))

    assert _is_released(failed.pipeline)
    assert _is_released(failed.request)


async def _await_failed_validation_task(
    executor: ThreadedTaskExecutor,
) -> weakref.ref[LocalObject]:
    local = LocalObject()
    try:
        await PipelineValidation._await_cancellable(executor.execute(_fail))
    except ValueError:
        return weakref.ref(local)
    raise AssertionError("the task did not fail")


def test_await_cancellable_of_a_failed_task_releases_the_caller(
    executor: ThreadedTaskExecutor,
) -> None:
    local = asyncio.run(_await_failed_validation_task(executor))

    assert _is_released(local)
