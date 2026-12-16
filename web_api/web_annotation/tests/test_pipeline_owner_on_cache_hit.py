# pylint: disable=W0621,C0116
"""A cached pipeline answers only the users who may read it (gain#2698).

The shared pipeline cache holds the pipelines of every user. A request for
a saved or a temporary pipeline that is already in the cache gets the same
answer as on a cache miss: a user who does not own the pipeline gets the
404 of a missing pipeline, never its state or its data.
"""
import json
import threading
import time
from collections.abc import Generator
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.test import Client
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation import annotation_base_view
from web_annotation.annotation_base_view import AnnotationMixin
from web_annotation.executor import SequentialTaskExecutor
from web_annotation.models import User
from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline

STATUS_URL = "/api/editor/pipeline_status"
CONFIG = "- position_score: scores/pos1"
BROKEN_CONFIG = "- position_score: scores/does_not_exist"
#: A safety net only: a held build never outlives a failed test by more.
HOLD_LIMIT_SECONDS = 60.0


@pytest.fixture
def cache(
    mocker: MockerFixture,
    test_grr: GenomicResourceRepo,
) -> LRUPipelineCache:
    """Swap the cache that every view shares for an empty one."""
    cache = LRUPipelineCache(test_grr, 16)
    mocker.patch.object(AnnotationMixin, "lru_cache", new=cache)
    return cache


@pytest.fixture
def other_client(db: None) -> Client:
    """A client of a second user, who owns no pipeline."""
    User.objects.create_user("other-user", "other@example.com", "secret")
    client = Client()
    client.login(email="other@example.com", password="secret")
    return client


@pytest.fixture
def held_build(
    mocker: MockerFixture,
    cache: LRUPipelineCache,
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


def _get(path: str) -> Any:
    def request(client: Client, pipeline_id: str) -> Any:
        return client.get(f"{path}?pipeline_id={pipeline_id}")
    return request


def _post(path: str, payload: dict[str, Any]) -> Any:
    def request(client: Client, pipeline_id: str) -> Any:
        return client.post(
            path,
            json.dumps({**payload, "pipeline_id": pipeline_id}),
            content_type="application/json",
        )
    return request


#: Each endpoint that reads a pipeline by its id, other than the status.
ENDPOINTS = {
    "pipeline_attributes": _get("/api/editor/pipeline_attributes"),
    "annotator_attributes": _post("/api/editor/annotator_attributes", {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
    }),
    "annotator_yaml": _post("/api/editor/annotator_yaml", {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1_again", "source": "pos1", "internal": False},
        ],
    }),
    "annotator_aggregators": _post("/api/editor/annotator_aggregators", {
        "annotator_type": "position_score_annotator",
        "resource_id": "scores/pos1",
        "attribute_sources": ["pos1"],
    }),
    "pipeline_doc": _get("/api/pipelines/doc"),
    "single_annotation": _post("/api/single_allele/annotate", {
        "annotatable": {"chrom": "chr1", "pos": 1, "ref": "C", "alt": "A"},
    }),
}


VCF = "\n".join([
    "##fileformat=VCFv4.1",
    "##contig=<ID=chr1>",
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO",
    "chr1\t1\t.\tC\tA\t.\t.\t.",
])


@pytest.fixture
def sequential_jobs(mocker: MockerFixture) -> None:
    """Run each annotation job on the request thread."""
    mocker.patch.object(
        AnnotationMixin, "JOB_EXECUTOR", new=SequentialTaskExecutor())


def _annotate_vcf(client: Client, pipeline_id: str) -> Any:
    return client.post("/api/jobs/annotate_vcf", {
        "pipeline_id": pipeline_id,
        "data": ContentFile(VCF, "input.vcf"),
    })


def _wait_until_failed(cache: LRUPipelineCache, pipeline_id: str) -> None:
    for _ in range(int(HOLD_LIMIT_SECONDS * 10)):
        if cache.get_pipeline_error(pipeline_id) is not None:
            return
        time.sleep(0.1)
    raise AssertionError(f"{pipeline_id} never failed")


def _save_pipeline(
    client: Client, name: str | None = None, config: str = CONFIG,
) -> str:
    """Save a pipeline; without a name it is the session's temporary one."""
    data: dict[str, Any] = {"config": ContentFile(config)}
    if name is not None:
        data["name"] = name
    response = client.post("/api/pipelines/user", data)
    assert response.status_code == 200, response.content
    return str(response.json()["id"])


@pytest.mark.django_db
def test_status_of_a_cached_pipeline_of_another_user_is_404(
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)

    response = other_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content


@pytest.mark.django_db
def test_status_of_a_cached_pipeline_of_a_user_is_404_for_anonymous(
    cache: LRUPipelineCache,
    user_client: Client,
    anonymous_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)

    response = anonymous_client.get(
        f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content


@pytest.mark.django_db
def test_status_of_a_pipeline_of_another_user_is_404_while_it_builds(
    held_build: threading.Event,
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")

    response = other_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert cache.has_pipeline(pipeline_id)
    assert response.status_code == 404, response.content


@pytest.mark.django_db
def test_status_of_a_failed_pipeline_of_another_user_is_404(
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "broken", BROKEN_CONFIG)
    _wait_until_failed(cache, pipeline_id)

    response = other_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content
    assert cache.get_pipeline_error(pipeline_id) is not None


@pytest.mark.django_db
def test_status_is_404_when_the_owner_caches_the_pipeline_mid_request(
    mocker: MockerFixture,
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.unload_pipeline(pipeline_id)
    real_check = User.check_pipeline_owner

    def owner_puts_the_pipeline(user: User, pipeline: Any) -> bool:
        cache.put_pipeline(pipeline_id, CONFIG)
        return real_check(user, pipeline)

    mocker.patch.object(
        User, "check_pipeline_owner", autospec=True,
        side_effect=owner_puts_the_pipeline)

    response = other_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content
    assert cache.has_pipeline(pipeline_id), "the race did not happen"


@pytest.mark.django_db
def test_status_of_another_user_leaves_a_cancelled_entry_alone(
    mocker: MockerFixture,
    test_grr: GenomicResourceRepo,
    held_build: threading.Event,
    user_client: Client,
    other_client: Client,
) -> None:
    cache = LRUPipelineCache(test_grr, 16, load_workers=1)
    mocker.patch.object(AnnotationMixin, "lru_cache", new=cache)
    blocker_id = "t4c8/t4c8_pipeline"
    cache.put_pipeline(
        blocker_id, annotation_base_view.GRR_PIPELINES[blocker_id]["content"])
    pipeline_id = _save_pipeline(user_client, "own")
    cancelled = cache.get_pipeline_future(pipeline_id)
    assert cancelled.cancel(), "the build was not queued"

    response = other_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content
    assert cache.has_pipeline(pipeline_id)
    assert cache.get_pipeline_future(pipeline_id) is cancelled
    assert cancelled.cancelled()


@pytest.mark.django_db
def test_owner_gets_the_status_of_a_cached_pipeline(
    cache: LRUPipelineCache,
    user_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)

    response = user_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "loaded"


@pytest.mark.django_db
@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize("caller", ["other", "anonymous"])
def test_endpoint_answers_404_for_a_cached_pipeline_of_another_user(
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
    anonymous_client: Client,
    endpoint: str,
    caller: str,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)
    client = {"other": other_client, "anonymous": anonymous_client}[caller]

    response = ENDPOINTS[endpoint](client, pipeline_id)

    assert response.status_code == 404, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
def test_endpoint_answers_the_owner_from_a_warm_cache(
    cache: LRUPipelineCache,
    user_client: Client,
    endpoint: str,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)

    response = ENDPOINTS[endpoint](user_client, pipeline_id)

    assert response.status_code == 200, response.content


@pytest.mark.django_db
@pytest.mark.usefixtures("sequential_jobs")
def test_job_with_a_cached_pipeline_of_another_user_is_refused(
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    cache.get_pipeline(pipeline_id)

    response = _annotate_vcf(other_client, pipeline_id)

    assert response.status_code == 400, response.content
    assert response.json() == {
        "reason": "User not authorized to access pipeline!"}


@pytest.mark.django_db
@pytest.mark.usefixtures("sequential_jobs")
@pytest.mark.parametrize("cached", [True, False])
def test_anonymous_job_with_a_saved_pipeline_is_4xx(
    cache: LRUPipelineCache,
    user_client: Client,
    anonymous_client: Client,
    cached: bool,
) -> None:
    pipeline_id = _save_pipeline(user_client, "own")
    if cached:
        cache.get_pipeline(pipeline_id)
    else:
        cache.unload_pipeline(pipeline_id)

    response = _annotate_vcf(anonymous_client, pipeline_id)

    assert cache.has_pipeline(pipeline_id) == cached
    assert 400 <= response.status_code < 500, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("url", [STATUS_URL, "/api/pipelines/doc"])
def test_cached_temporary_pipeline_of_another_session_is_404(
    cache: LRUPipelineCache,
    url: str,
) -> None:
    session_a, session_b = Client(), Client()
    pipeline_id = _save_pipeline(session_a)
    cache.get_pipeline(pipeline_id)

    response = session_b.get(f"{url}?pipeline_id={pipeline_id}")
    own = session_a.get(f"{url}?pipeline_id={pipeline_id}")

    assert response.status_code == 404, response.content
    assert own.status_code == 200, own.content


@pytest.mark.django_db
@pytest.mark.parametrize("caller", ["user", "other", "anonymous"])
def test_cached_grr_pipeline_answers_every_user(
    cache: LRUPipelineCache,
    user_client: Client,
    other_client: Client,
    anonymous_client: Client,
    caller: str,
) -> None:
    pipeline_id = "pipeline/test_pipeline"
    user_client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")
    cache.get_pipeline(pipeline_id)
    client = {
        "user": user_client,
        "other": other_client,
        "anonymous": anonymous_client,
    }[caller]

    response = client.get(f"{STATUS_URL}?pipeline_id={pipeline_id}")

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "loaded"
