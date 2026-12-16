# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""No editor request waits for a pipeline build (gain#2654).

A build that takes longer than the ``ProxyTimeout`` of the frontend Apache
gave the editor 502 errors, because each of the five editor endpoints
awaited the build before it answered. These tests hold a build until the
test releases it, and bound each request with a timeout while the build is
held.
"""
import asyncio
import json
import threading
from collections.abc import Generator
from typing import Any

import pytest
from django.test import AsyncClient
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation import annotation_base_view
from web_annotation.annotation_base_view import AnnotationMixin
from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline

PIPELINE_ID = "pipeline/test_pipeline"
STATUS_URL = "/api/editor/pipeline_status"
REQUEST_TIMEOUT_SECONDS = 5.0
#: A safety net only: a held build never outlives a failed test by more.
HOLD_LIMIT_SECONDS = 60.0

LOADING = {"status": "loading"}


async def _status(client: AsyncClient) -> Any:
    return await client.get(f"{STATUS_URL}?pipeline_id={PIPELINE_ID}")


async def _pipeline_attributes(client: AsyncClient) -> Any:
    return await client.get(
        f"/api/editor/pipeline_attributes?pipeline_id={PIPELINE_ID}")


async def _post(client: AsyncClient, url: str, payload: dict) -> Any:
    return await client.post(
        url, data=json.dumps(payload), content_type="application/json")


async def _annotator_attributes(client: AsyncClient) -> Any:
    return await _post(client, "/api/editor/annotator_attributes", {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": PIPELINE_ID,
    })


async def _annotator_yaml(client: AsyncClient) -> Any:
    return await _post(client, "/api/editor/annotator_yaml", {
        "pipeline_id": PIPELINE_ID,
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1", "internal": False},
        ],
    })


async def _annotator_aggregators(client: AsyncClient) -> Any:
    return await _post(client, "/api/editor/annotator_aggregators", {
        "annotator_type": "position_score_annotator",
        "resource_id": "scores/pos1",
        "pipeline_id": PIPELINE_ID,
        "attribute_sources": ["pos1"],
    })


DATA_ENDPOINTS = {
    "pipeline_attributes": _pipeline_attributes,
    "annotator_attributes": _annotator_attributes,
    "annotator_yaml": _annotator_yaml,
    "annotator_aggregators": _annotator_aggregators,
}


async def _bounded(request: Any, client: AsyncClient) -> Any:
    return await asyncio.wait_for(request(client), REQUEST_TIMEOUT_SECONDS)


@pytest.fixture
def cold_cache(
    mocker: MockerFixture,
    test_grr: GenomicResourceRepo,
) -> LRUPipelineCache:
    """Swap the cache that every view shares for an empty one."""
    cache = LRUPipelineCache(test_grr, 16)
    mocker.patch.object(AnnotationMixin, "lru_cache", new=cache)
    return cache


@pytest.fixture
def held_build(
    mocker: MockerFixture,
    cold_cache: LRUPipelineCache,
) -> Generator[threading.Event, None, None]:
    """Hold each pipeline build on its loader thread until the test sets it."""
    release = threading.Event()
    real_load = LRUPipelineCache._load_pipeline_raw

    def held_load(
        raw: str, grr: GenomicResourceRepo, pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        release.wait(HOLD_LIMIT_SECONDS)
        return real_load(raw, grr, pipeline_id)

    mocker.patch.object(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(held_load))
    yield release
    release.set()


async def _wait_until_loaded(cache: LRUPipelineCache) -> None:
    for _ in range(int(HOLD_LIMIT_SECONDS * 10)):
        if cache.is_pipeline_loaded(PIPELINE_ID):
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"{PIPELINE_ID} never loaded")


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_status_answers_loading_while_the_build_is_held(
    held_build: threading.Event,
) -> None:
    client = AsyncClient()

    response = await _bounded(_status, client)

    assert response.status_code == 200, response.content
    assert response.json() == LOADING


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("endpoint", sorted(DATA_ENDPOINTS))
async def test_first_data_request_answers_202_while_the_build_is_held(
    held_build: threading.Event,
    endpoint: str,
) -> None:
    client = AsyncClient()

    response = await _bounded(DATA_ENDPOINTS[endpoint], client)

    assert response.status_code == 202, response.content
    assert response.json() == LOADING


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_each_endpoint_answers_loading_until_the_build_is_released(
    held_build: threading.Event,
) -> None:
    client = AsyncClient()
    await _bounded(_status, client)

    answers = {
        name: await _bounded(request, client)
        for name, request in DATA_ENDPOINTS.items()
    }
    status = await _bounded(_status, client)

    assert status.status_code == 200, status.content
    assert status.json() == LOADING
    assert {
        name: (response.status_code, response.json())
        for name, response in answers.items()
    } == dict.fromkeys(DATA_ENDPOINTS, (202, LOADING))


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_endpoints_answer_with_data_after_the_build_is_released(
    held_build: threading.Event,
    cold_cache: LRUPipelineCache,
) -> None:
    client = AsyncClient()
    await _bounded(_status, client)
    held_build.set()
    await _wait_until_loaded(cold_cache)

    status = await _bounded(_status, client)
    answers = {
        name: await _bounded(request, client)
        for name, request in DATA_ENDPOINTS.items()
    }

    assert status.status_code == 200, status.content
    assert status.json() == {
        "status": "loaded",
        "attributes_count": 1,
        "annotators_count": 1,
        "annotatables": [],
        "gene_lists": [],
    }
    assert {
        name: response.status_code for name, response in answers.items()
    } == dict.fromkeys(DATA_ENDPOINTS, 200)
    assert answers["pipeline_attributes"].json() == ["position_1"]
    assert answers["annotator_attributes"].json()["total_attributes"] == 1
    assert "pos1" in answers["annotator_aggregators"].json()
    assert "position_score" in answers["annotator_yaml"].json()


BROKEN_ID = "broken/editor_answers_at_once"


@pytest.fixture
def broken_pipeline(
    cold_cache: LRUPipelineCache,
) -> Generator[str, None, None]:
    original = dict(annotation_base_view.GRR_PIPELINES)
    annotation_base_view.GRR_PIPELINES[BROKEN_ID] = {
        "id": BROKEN_ID, "content": "- position_score: scores/does_not_exist",
    }
    yield BROKEN_ID
    annotation_base_view.GRR_PIPELINES.clear()
    annotation_base_view.GRR_PIPELINES.update(original)


async def _wait_until_failed(cache: LRUPipelineCache, pipeline_id: str) -> None:
    for _ in range(int(HOLD_LIMIT_SECONDS * 10)):
        if cache.get_pipeline_error(pipeline_id) is not None:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"{pipeline_id} never failed")


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_each_endpoint_answers_400_for_a_failed_build(
    broken_pipeline: str,
    cold_cache: LRUPipelineCache,
) -> None:
    client = AsyncClient()
    cold_cache.put_pipeline(
        broken_pipeline,
        annotation_base_view.GRR_PIPELINES[broken_pipeline]["content"],
    )
    await _wait_until_failed(cold_cache, broken_pipeline)

    responses = [
        await client.get(f"{STATUS_URL}?pipeline_id={broken_pipeline}"),
        await client.get(
            f"/api/editor/pipeline_attributes?pipeline_id={broken_pipeline}"),
        await _post(client, "/api/editor/annotator_attributes", {
            "annotator_type": "position_score",
            "resource_id": "scores/pos1",
            "pipeline_id": broken_pipeline,
        }),
        await _post(client, "/api/editor/annotator_yaml", {
            "annotator_type": "position_score",
            "resource_id": "scores/pos1",
            "pipeline_id": broken_pipeline,
        }),
        await _post(client, "/api/editor/annotator_aggregators", {
            "annotator_type": "position_score_annotator",
            "resource_id": "scores/pos1",
            "pipeline_id": broken_pipeline,
            "attribute_sources": ["pos1"],
        }),
    ]

    assert [response.status_code for response in responses] == [400] * 5
    for response in responses:
        assert "Pipeline could not be loaded" in response.content.decode()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_status_restarts_a_cancelled_build(
    mocker: MockerFixture,
    test_grr: GenomicResourceRepo,
    held_build: threading.Event,
) -> None:
    cache = LRUPipelineCache(test_grr, 16, load_workers=1)
    mocker.patch.object(AnnotationMixin, "lru_cache", new=cache)
    blocker_id = "t4c8/t4c8_pipeline"
    cache.put_pipeline(
        blocker_id, annotation_base_view.GRR_PIPELINES[blocker_id]["content"])
    cache.put_pipeline(
        PIPELINE_ID,
        annotation_base_view.GRR_PIPELINES[PIPELINE_ID]["content"])
    assert cache.get_pipeline_future(PIPELINE_ID).cancel()
    client = AsyncClient()

    loading = await _bounded(_status, client)
    held_build.set()
    await _wait_until_loaded(cache)
    loaded = await _bounded(_status, client)

    assert loading.status_code == 200, loading.content
    assert loading.json() == LOADING
    assert loaded.status_code == 200, loaded.content
    assert loaded.json()["status"] == "loaded"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_each_endpoint_answers_404_for_a_missing_pipeline(
    cold_cache: LRUPipelineCache,
) -> None:
    """A missing pipeline is a 404, never a ``loading`` answer."""
    missing = "does/not/exist"
    client = AsyncClient()

    responses = [
        await client.get(f"{STATUS_URL}?pipeline_id={missing}"),
        await client.get(
            f"/api/editor/pipeline_attributes?pipeline_id={missing}"),
        await _post(client, "/api/editor/annotator_attributes", {
            "annotator_type": "position_score",
            "resource_id": "scores/pos1",
            "pipeline_id": missing,
        }),
        await _post(client, "/api/editor/annotator_yaml", {
            "annotator_type": "position_score",
            "resource_id": "scores/pos1",
            "pipeline_id": missing,
            "attributes": [
                {"name": "pos1", "source": "pos1", "internal": False},
            ],
        }),
        await _post(client, "/api/editor/annotator_aggregators", {
            "annotator_type": "position_score_annotator",
            "resource_id": "scores/pos1",
            "pipeline_id": missing,
            "attribute_sources": ["pos1"],
        }),
    ]

    assert [response.status_code for response in responses] == [404] * 5
    assert not cold_cache.has_pipeline(missing)
