# pylint: disable=W0621,C0114,C0116,W0212,W0613
import asyncio
import time

import pytest
from django.test import AsyncClient
from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import AnnotationConfigurationError
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture
from rest_framework.exceptions import NotFound, ValidationError

from web_annotation import annotation_base_view
from web_annotation.annotation_base_view import (
    AnnotationBaseView,
    AsyncAnnotationBaseView,
)
from web_annotation.messages import (
    PIPELINE_CHANGED_DURING_ANNOTATION,
    SINGLE_ALLELE_QUOTA_EXCEEDED,
)
from web_annotation.models import User
from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline
from web_annotation.quota_models import QuotaSnapshot
from web_annotation.single_allele_annotation.views import SingleAnnotation
from web_annotation.tests.loop_stall import (
    HEARTBEAT_INTERVAL_SECONDS,
    SLOW_BUILD_SECONDS,
    STALL_THRESHOLD_SECONDS,
    max_gap,
)

ANNOTATE_URL = "/api/single_allele/annotate"


# ---------------------------------------------------------------------------
# Single-shared-cache invariant
# ---------------------------------------------------------------------------

def test_single_shared_cache_across_sync_and_async_bases() -> None:
    """The lru_cache + executors are one instance shared by both bases.

    A pipeline built through the async path must be visible to the sync path
    (and vice-versa). The mixin class body owns the attributes, so both bases
    and SingleAnnotation reference the identical objects.
    """
    assert AnnotationBaseView.lru_cache is AsyncAnnotationBaseView.lru_cache
    assert SingleAnnotation.lru_cache is AnnotationBaseView.lru_cache
    assert (
        AnnotationBaseView.JOB_EXECUTOR is AsyncAnnotationBaseView.JOB_EXECUTOR
    )
    assert (
        AnnotationBaseView.ANNOTATE_EXECUTOR
        is AsyncAnnotationBaseView.ANNOTATE_EXECUTOR
    )
    # The interactive-annotate executor is distinct from JOB_EXECUTOR.
    assert (
        AnnotationBaseView.ANNOTATE_EXECUTOR
        is not AnnotationBaseView.JOB_EXECUTOR
    )


def test_single_annotation_is_async_view() -> None:
    """SingleAnnotation must expose only async handlers (view_is_async)."""
    assert issubclass(SingleAnnotation, AsyncAnnotationBaseView)
    assert asyncio.iscoroutinefunction(SingleAnnotation.post)
    assert SingleAnnotation.view_is_async


# ---------------------------------------------------------------------------
# Async functional tests (full HTTP round-trip through adrf)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_single_annotation_anonymous_returns_200() -> None:
    client = AsyncClient()
    response = await client.post(
        ANNOTATE_URL,
        {
            "annotatable": {"chrom": "chr1", "pos": "3"},
            "pipeline_id": "t4c8/t4c8_pipeline",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["annotatable"]["chrom"] == "chr1"
    assert body["annotatable"]["pos"] == 3
    assert "annotators" in body


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_single_annotation_authenticated_returns_200() -> None:
    user = await User.objects.acreate_user(
        "async-user", "async-user@example.com", "secret",
    )
    client = AsyncClient()
    await client.aforce_login(user)
    response = await client.post(
        ANNOTATE_URL,
        {
            "annotatable": {
                "chrom": "chr1", "pos": "3", "ref": "A", "alt": "T",
            },
            "pipeline_id": "t4c8/t4c8_pipeline",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["annotatable"]["type"] == "SUBSTITUTION"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_single_annotation_missing_annotatable_400() -> None:
    client = AsyncClient()
    response = await client.post(
        ANNOTATE_URL,
        {"pipeline_id": "t4c8/t4c8_pipeline"},
        content_type="application/json",
    )
    assert response.status_code == 400, response.content
    assert "Annotatable not provided" in response.content.decode()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_single_annotation_missing_pipeline_400() -> None:
    client = AsyncClient()
    response = await client.post(
        ANNOTATE_URL,
        {"annotatable": {"chrom": "chr1", "pos": "3"}},
        content_type="application/json",
    )
    assert response.status_code == 400, response.content
    assert "Pipeline not provided" in response.content.decode()


# ---------------------------------------------------------------------------
# Pinned exception-mapping regression (unbuildable -> 400, missing -> 404)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_unbuildable_pipeline_maps_to_400_with_reason() -> None:
    """A genuinely unbuildable (in-GRR) pipeline -> 400 with config reason.

    Validation is deferred to the background build (#150 H1), so an unbuildable
    saved pipeline first fails inside aget_pipeline; that build failure must map
    to a 400 carrying the format_config_error reason -- not a 500.
    """
    bad_id = "broken/async_bad_pipeline"
    bad_config = "- position_score: scores/does_not_exist"
    # Inject a poisoned global pipeline whose deferred build fails. The view
    # copies GRR_PIPELINES (module-level) into self.grr_pipelines in __init__,
    # so patch the module-level dict the per-request instance reads from.
    original = dict(annotation_base_view.GRR_PIPELINES)
    annotation_base_view.GRR_PIPELINES[bad_id] = {
        "id": bad_id, "content": bad_config,
    }
    try:
        client = AsyncClient()
        response = await client.post(
            ANNOTATE_URL,
            {
                "annotatable": {"chrom": "chr1", "pos": "3"},
                "pipeline_id": bad_id,
            },
            content_type="application/json",
        )
        assert response.status_code == 400, response.content
    finally:
        annotation_base_view.GRR_PIPELINES.clear()
        annotation_base_view.GRR_PIPELINES.update(original)
        SingleAnnotation.lru_cache.unload_pipeline(bad_id)


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_missing_pipeline_maps_to_404() -> None:
    """A pipeline id that resolves to nothing -> 404 (not 500)."""
    client = AsyncClient()
    response = await client.post(
        ANNOTATE_URL,
        {
            "annotatable": {"chrom": "chr1", "pos": "3"},
            "pipeline_id": "no/such/pipeline/exists",
        },
        content_type="application/json",
    )
    assert response.status_code == 404, response.content


def test_exception_mapping_helper_validation_error() -> None:
    """The shared build->4xx mapper returns a ValidationError (400).

    A known configuration error keeps its text in the client message.
    """
    view = SingleAnnotation()
    err = AnnotationConfigurationError("bad resource")
    mapped = view._build_error_to_drf(err)
    assert isinstance(mapped, ValidationError)
    assert "bad resource" in str(mapped)


def test_build_error_message_hides_unknown_exception_text() -> None:
    """An unexpected build error reaches the client as a bare message.

    The text of an ``OSError`` can carry a server path, so no part of it
    may reach the client (iossifovlab/gain#2108).
    """
    mapped = SingleAnnotation._build_error_to_drf(
        OSError("/srv/secret/path"))

    assert isinstance(mapped, ValidationError)
    assert mapped.detail == [
        "Pipeline could not be loaded: Invalid configuration"]


def test_exception_mapping_helper_not_found() -> None:
    """The shared mapper returns a NotFound (404) for a missing pipeline."""
    view = SingleAnnotation()
    mapped = view._missing_pipeline_to_drf("some/pipeline")
    assert isinstance(mapped, NotFound)


# ---------------------------------------------------------------------------
# Threaded non-blocking proof: a slow build must not park the event loop
# ---------------------------------------------------------------------------

# The injected latency (SLOW_BUILD_SECONDS) and the stall bound
# (STALL_THRESHOLD_SECONDS) are shared across all five stall proofs and live in
# web_annotation.tests.loop_stall, together with the measurements that justify
# them and the reason they must stay different numbers (#433, #454).


@pytest.fixture
def slow_build(mocker: MockerFixture) -> float:
    """Make pipeline builds take ~SLOW_BUILD_SECONDS on the loader thread.

    Returns the injected latency for use in diagnostics only -- the stall
    threshold is the independent STALL_THRESHOLD_SECONDS (#433).
    """
    slow_seconds = SLOW_BUILD_SECONDS
    real_load = LRUPipelineCache._load_pipeline_raw

    def slow_load(
        raw: str, grr: GenomicResourceRepo, pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        time.sleep(slow_seconds)
        return real_load(raw, grr, pipeline_id)

    mocker.patch.object(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(slow_load),
    )
    return slow_seconds


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_concurrent_slow_builds_do_not_park_event_loop(
    slow_build: float,
) -> None:
    """Concurrent slow GRR builds must leave the event loop responsive.

    Uses the REAL ThreadedTaskExecutor (production path). With the build wait
    awaited off-thread, a cheap heartbeat coroutine keeps ticking on the loop
    while N annotate requests block on the slow build they share. If the build
    were resolved on the loop thread (the bug this issue fixes), the heartbeat
    would stall for the length of that one build.
    """
    # Force a cold cache so each request actually waits on a build.
    SingleAnnotation.lru_cache.unload_pipeline("t4c8/t4c8_pipeline")

    heartbeats: list[float] = []
    stop = asyncio.Event()

    async def heartbeat() -> None:
        while not stop.is_set():
            heartbeats.append(time.monotonic())
            await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)

    async def fire_request() -> int:
        client = AsyncClient()
        response = await client.post(
            ANNOTATE_URL,
            {
                "annotatable": {"chrom": "chr1", "pos": "3"},
                "pipeline_id": "t4c8/t4c8_pipeline",
            },
            content_type="application/json",
        )
        return response.status_code

    hb_task = asyncio.ensure_future(heartbeat())
    requests = [asyncio.ensure_future(fire_request()) for _ in range(4)]
    statuses = await asyncio.gather(*requests)
    stop.set()
    await hb_task

    assert all(s == 200 for s in statuses), statuses

    # The event loop kept ticking throughout the slow build: the heartbeat
    # never went silent for longer than STALL_THRESHOLD_SECONDS. A loop parked
    # on future.result() shows a single gap of roughly one build's duration.
    #
    # The stall check comes first so that a regression reports the stall it
    # actually caused; the tick-count guard below would otherwise fire first
    # (a parked loop also ticks fewer times) and misreport the cause.
    assert len(heartbeats) >= 2, (
        f"heartbeat coroutine barely ran ({len(heartbeats)} ticks) -- "
        f"no gap to measure"
    )
    worst_gap = max_gap(heartbeats)
    assert worst_gap < STALL_THRESHOLD_SECONDS, (
        f"event loop stalled for {worst_gap:.3f}s "
        f"(>= threshold {STALL_THRESHOLD_SECONDS:.3f}s, injected build "
        f"latency {slow_build:.3f}s) -- build ran ON the loop"
    )
    # A responsive loop ticking every HEARTBEAT_INTERVAL_SECONDS across a
    # ~SLOW_BUILD_SECONDS build
    # fires far more than 5 times; this only guards against the heartbeat
    # having been starved in some way the gap metric cannot see.
    assert len(heartbeats) >= 5, len(heartbeats)


# ---------------------------------------------------------------------------
# A pipeline the cache closes between the get and the annotate (#2710)
# ---------------------------------------------------------------------------

def _build_pipeline(pipeline_id: str) -> ThreadSafePipeline:
    """Build a pipeline of the view's GRR, outside the shared cache."""
    return LRUPipelineCache._load_pipeline_raw(
        annotation_base_view.GRR_PIPELINES[pipeline_id]["content"],
        annotation_base_view.GRR,
        pipeline_id,
    )


def _attributes_count(pipeline: ThreadSafePipeline) -> int:
    return sum(
        1 for annotator in pipeline.annotators
        for attr in annotator.attributes
        if not attr.internal
    )


def _serve_pipelines(
    mocker: MockerFixture, pipelines: list[ThreadSafePipeline],
) -> list[ThreadSafePipeline]:
    """Make ``aget_pipeline`` return ``pipelines`` in order.

    A pipeline that is closed when it is served stands for a pipeline that
    the cache closed after the get and before the annotate.
    """
    remaining = list(pipelines)
    served: list[ThreadSafePipeline] = []

    def serve(_pipeline_id: str, _user: object) -> ThreadSafePipeline:
        served.append(remaining.pop(0))
        return served[-1]

    mocker.patch.object(
        SingleAnnotation, "aget_pipeline", mocker.AsyncMock(side_effect=serve))
    return served


async def _post_as_new_user(username: str) -> tuple[int, dict]:
    user = await User.objects.acreate_user(
        username, f"{username}@example.com", "secret",
    )
    client = AsyncClient()
    await client.aforce_login(user)
    response = await client.post(
        ANNOTATE_URL,
        {
            "annotatable": {"chrom": "chr1", "pos": "3"},
            "pipeline_id": "t4c8/t4c8_pipeline",
        },
        content_type="application/json",
    )
    return response.status_code, response.json()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_retired_pipeline_is_retried_on_the_new_pipeline(
    mocker: MockerFixture,
) -> None:
    old = _build_pipeline("pipeline/test_pipeline")
    old.close()
    new = _build_pipeline("t4c8/t4c8_pipeline")
    assert _attributes_count(old) != _attributes_count(new)
    served = _serve_pipelines(mocker, [old, new])
    quota_use = mocker.spy(User, "quota_single_allele_complete")

    try:
        status, body = await _post_as_new_user("retired-retry-user")
    finally:
        new.close()

    assert status == 200, body
    assert served == [old, new]
    names = {
        attribute["name"]
        for annotator in body["annotators"]
        for attribute in annotator["attributes"]
    }
    assert names == {
        attr.name
        for annotator in new.annotators
        for attr in annotator.attributes
        if not attr.internal
    }
    quota_use.assert_called_once_with(mocker.ANY, _attributes_count(new))


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_pipeline_retired_on_both_attempts_answers_503(
    mocker: MockerFixture,
) -> None:
    first = _build_pipeline("pipeline/test_pipeline")
    first.close()
    second = _build_pipeline("t4c8/t4c8_pipeline")
    second.close()
    served = _serve_pipelines(mocker, [first, second])
    quota_use = mocker.spy(User, "quota_single_allele_complete")

    status, body = await _post_as_new_user("retired-twice-user")

    assert status == 503, body
    assert body["reason"] == PIPELINE_CHANGED_DURING_ANNOTATION
    assert served == [first, second]
    quota_use.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_retry_checks_the_quota_of_the_new_pipeline(
    mocker: MockerFixture,
) -> None:
    smaller, larger = sorted(
        [
            _build_pipeline("pipeline/test_pipeline"),
            _build_pipeline("t4c8/t4c8_pipeline"),
        ],
        key=_attributes_count,
    )
    assert _attributes_count(smaller) < _attributes_count(larger)
    smaller.close()
    served = _serve_pipelines(mocker, [smaller, larger])
    allowed_count = _attributes_count(smaller)
    mocker.patch.object(
        QuotaSnapshot, "single_allele_allowed", autospec=True,
        side_effect=lambda _snapshot, count: count <= allowed_count,
    )
    quota_use = mocker.spy(User, "quota_single_allele_complete")

    try:
        status, body = await _post_as_new_user("retired-quota-user")
    finally:
        larger.close()

    assert status == 429, body
    assert body["reason"] == SINGLE_ALLELE_QUOTA_EXCEEDED
    assert served == [smaller, larger]
    quota_use.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_save_during_annotate_retries_on_the_new_cached_pipeline(
    mocker: MockerFixture,
) -> None:
    pipeline_id = "t4c8/t4c8_pipeline"
    new_config = annotation_base_view.GRR_PIPELINES[
        "pipeline/test_pipeline"]["content"]
    cache = LRUPipelineCache(annotation_base_view.GRR, 4)
    mocker.patch.object(SingleAnnotation, "lru_cache", cache)
    run_annotate = SingleAnnotation._run_annotate
    annotated: list[ThreadSafePipeline] = []

    def save_then_annotate(
        pipeline: ThreadSafePipeline, annotatable: Annotatable,
    ) -> dict:
        annotated.append(pipeline)
        if len(annotated) == 1:
            cache.put_pipeline(pipeline_id, new_config)
        return run_annotate(pipeline, annotatable)

    mocker.patch.object(
        SingleAnnotation, "_run_annotate",
        new=staticmethod(save_then_annotate),
    )
    quota_use = mocker.spy(User, "quota_single_allele_complete")

    try:
        status, body = await _post_as_new_user("retired-cache-user")
        current = cache.get_pipeline(pipeline_id)
    finally:
        cache.unload_pipeline(pipeline_id)

    assert status == 200, body
    assert len(annotated) == 2
    old, new = annotated[0], annotated[1]
    assert new is current
    assert old is not new
    assert all(not annotator.is_open() for annotator in old.annotators)
    names = {
        attribute["name"]
        for annotator in body["annotators"]
        for attribute in annotator["attributes"]
    }
    assert names == {
        attr.name
        for annotator in new.annotators
        for attr in annotator.attributes
        if not attr.internal
    }
    quota_use.assert_called_once_with(mocker.ANY, _attributes_count(new))
