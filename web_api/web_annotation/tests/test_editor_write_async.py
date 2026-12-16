# pylint: disable=W0621,C0114,C0116,W0212,W0613
import asyncio
import json
import sys
import textwrap
import time
from typing import TYPE_CHECKING

import pytest
import yaml
from django.test import AsyncClient
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation import annotation_base_view
from web_annotation.editor.views import (
    AnnotatorAggregators,
    AnnotatorAttributes,
    AnnotatorYAML,
    AsyncEditorView,
)
from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline
from web_annotation.tests.loop_stall import (
    HEARTBEAT_INTERVAL_SECONDS,
    SLOW_BUILD_SECONDS,
    STALL_THRESHOLD_SECONDS,
    max_gap,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedASGIResponse

ATTRIBUTES_POST_URL = "/api/editor/annotator_attributes"
YAML_POST_URL = "/api/editor/annotator_yaml"
AGGREGATORS_POST_URL = "/api/editor/annotator_aggregators"

pytestmark = pytest.mark.usefixtures("loaded_editor_pipelines")

#: The pause between two polls of a request that answered 202.
POLL_INTERVAL_SECONDS = 0.1
#: The most polls of one request: far longer than one slow build.
POLL_LIMIT = 300


async def _post_json(
    client: AsyncClient, url: str, payload: dict,
) -> "_MonkeyPatchedASGIResponse":
    return await client.post(
        url, data=json.dumps(payload), content_type="application/json",
    )


# ---------------------------------------------------------------------------
# Async-view structure: each converted POST must expose ONLY async handlers
# ---------------------------------------------------------------------------

def test_converted_editor_posts_are_async_views() -> None:
    """The three converted POSTs must be async ``AsyncEditorView`` subclasses.

    adrf dispatches a view async iff *all* its handlers are coroutines, so each
    converted class must expose only an async ``post``.
    """
    for view in (AnnotatorAttributes, AnnotatorYAML, AnnotatorAggregators):
        assert issubclass(view, AsyncEditorView), view
        assert asyncio.iscoroutinefunction(view.post), view
        assert view.view_is_async, view


def test_converted_editor_posts_share_one_cache() -> None:
    """Single-shared-cache invariant holds for the converted POST views."""
    for view in (AnnotatorAttributes, AnnotatorYAML, AnnotatorAggregators):
        assert view.lru_cache is AsyncEditorView.lru_cache, view


# ---------------------------------------------------------------------------
# Async functional tests (full HTTP round-trip through adrf), anonymous client
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_anonymous_returns_200() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 200, response.content
    assert response.json() == {
        "page": 0,
        "total_pages": 1,
        "total_attributes": 1,
        "attributes": [{
            "name": "pos1",
            "source": "pos1",
            "type": "float",
            "description": "test position score",
            "default": True,
            "internal": False,
            "attribute_type": "attribute",
            "supports_aggregation": True,
        }],
    }


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_cnv_collection() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "cnv_collection",
        "resource_id": "cnv_collections/test_collection",
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["page"] == 0
    assert data["total_pages"] == 1
    assert data["total_attributes"] == 4
    assert data["attributes"][0] == {
        "name": "count",
        "source": "count",
        "type": "int",
        # Wording follows the vocabulary (gain#471); the attribute NAME is
        # still `count`, so no pipeline requesting it is affected.  gain#1124
        # added the filter clause: with a `fragment_filter` configured the
        # rejected fragments were never counted, which was always true and
        # was not said.  This endpoint serves the description to the pipeline
        # editor, which is why the string is pinned here as well as at its
        # source.
        "description": (
            "The number of fragments overlapping the annotatable "
            "and kept by the fragment filter."
        ),
        "default": True,
        "internal": False,
        "attribute_type": "attribute",
        "supports_aggregation": True,
    }


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_effect_annotator_attributes_paginates() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["page"] == 0
    assert data["total_pages"] == 2
    assert data["total_attributes"] == 61
    assert len(data["attributes"]) == 50
    attr_names = [attr["name"] for attr in data["attributes"]]
    assert "worst_effect" in attr_names
    assert "gene_list" in attr_names


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_search_paginates() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
        "search": "worst_effect",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["page"] == 0
    assert data["total_pages"] == 1
    assert data["total_attributes"] == 3
    assert [a["name"] for a in data["attributes"]] == [
        "worst_effect", "worst_effect_genes", "worst_effect_gene_list",
    ]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_search_matches_description() -> None:
    """A search term matching ``spec.description`` (not the source) hits.

    Mirrors the second case of the deleted sync ``test_attributes_search``:
    "all transcripts" matches only ``worst_effect`` via its description.
    """
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
        "search": "all transcripts",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["page"] == 0
    assert data["total_pages"] == 1
    assert data["total_attributes"] == 1
    assert len(data["attributes"]) == 1
    assert data["attributes"][0]["name"] == "worst_effect"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_no_match_has_no_pages() -> None:
    """Zero matches report zero pages, as ``SearchResources`` does (#1649)."""
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
        "search": "no attribute matches this",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["total_attributes"] == 0
    assert data["attributes"] == []
    assert data["total_pages"] == 0


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_exact_multiple_has_no_empty_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A count that fills its last page exactly adds no empty page (#1649).

    "worst_effect" matches exactly three attributes, so a page size of three
    makes one full page.
    """
    monkeypatch.setattr(AnnotatorAttributes, "ATTRIBUTE_PAGE_SIZE", 3)
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
        "search": "worst_effect",
    })
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["total_attributes"] == 3
    assert len(data["attributes"]) == 3
    assert data["total_pages"] == 1


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_missing_type_400() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 400, response.content
    assert "annotator_type is required" in response.content.decode()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_missing_pipeline_id_400() -> None:
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
    })
    assert response.status_code == 400, response.content
    assert "pipeline_id" in response.content.decode()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("page", [
    pytest.param("abc", id="string"),
    pytest.param("1", id="numeric-string"),
    pytest.param(1.5, id="float"),
    pytest.param(None, id="null"),
    # A Python `int` subclass once parsed, but not a page number.
    pytest.param(True, id="bool"),
    pytest.param(-1, id="negative"),
    pytest.param(99999999999999999999, id="past-int64"),
    # A valid index itself; it is the page's END that islice cannot address.
    pytest.param(2**62, id="page-end-past-maxsize"),
])
async def test_async_annotator_attributes_malformed_page_400(
    page: object,
) -> None:
    """A malformed ``page`` gets a 400 whose error names it and its value."""
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
        "page": page,
    })
    assert response.status_code == 400, response.content
    message = response.json()["error"]
    assert "page" in message
    assert json.dumps(page) in message


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_last_addressable_page_200() -> None:
    """The last page whose slice ends within ``sys.maxsize`` is served."""
    page = sys.maxsize // AnnotatorAttributes.ATTRIBUTE_PAGE_SIZE - 1
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
        "page": page,
    })
    assert response.status_code == 200, response.content
    assert response.json()["page"] == page
    assert response.json()["attributes"] == []


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_bad_page_refused_before_pipeline(
) -> None:
    """A bad ``page`` gets its 400 before the pipeline lookup's 404."""
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "no/such/pipeline/exists",
        "page": -1,
    })
    assert response.status_code == 400, response.content
    assert "page" in response.json()["error"]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_anonymous_returns_200() -> None:
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1", "internal": False},
        ],
    })
    assert response.status_code == 200, response.content
    assert yaml.safe_load(response.json()) == [{
        "position_score": {
            "resource_id": "scores/pos1",
            "attributes": [
                {"name": "pos1", "source": "pos1", "internal": False},
            ],
        },
    }]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_exact_format() -> None:
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1", "internal": False},
        ],
    })
    assert response.status_code == 200, response.content
    assert response.json().strip() == textwrap.dedent("""
    - position_score:
        resource_id: scores/pos1
        attributes:
        - name: pos1
          source: pos1
          internal: false
    """).strip()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_keeps_attribute_parameters() -> None:
    """The returned YAML carries the attribute parameters posted (#1155)."""
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1",
             "value_transform": "value * 2"},
        ],
    })

    assert response.status_code == 200, response.content
    attributes = yaml.safe_load(response.json())[0]["position_score"][
        "attributes"]
    assert attributes == [
        {"name": "pos1", "source": "pos1", "value_transform": "value * 2"},
    ]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_name_clash_400() -> None:
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "position_1", "source": "pos1", "internal": False},
        ],
    })
    assert response.status_code == 400, response.content
    assert response.json()["error"] == (
        "Invalid annotator configuration: "
        "Repeated attributes in pipeline were found - {'position_1': ['A0']}"
    )


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_missing_pipeline_id_400() -> None:
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
    })
    assert response.status_code == 400, response.content
    assert "pipeline_id is required" in response.content.decode()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_aggregators_numeric_source() -> None:
    client = AsyncClient()
    response = await _post_json(client, AGGREGATORS_POST_URL, {
        "annotator_type": "position_score_annotator",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
        "attribute_sources": ["pos1"],
    })
    assert response.status_code == 200, response.content
    result = response.json()
    assert "pos1" in result
    assert set(result["pos1"]["aggregators"]) == {
        "max", "min", "mean", "median", "sum", "product", "count",
        "concatenate", "mode", "join", "list", "bool", "value_count",
        "most_common",
    }
    assert result["pos1"]["default_aggregator"] == "mean"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_aggregators_non_aggregatable_source() -> None:
    client = AsyncClient()
    response = await _post_json(client, AGGREGATORS_POST_URL, {
        "annotator_type": "effect_annotator",
        "genome": "t4c8/t4c8_genome",
        "gene_models": "t4c8/t4c8_genes",
        "pipeline_id": "pipeline/test_pipeline",
        "attribute_sources": ["gene_effects"],
    })
    assert response.status_code == 200, response.content
    result = response.json()
    assert result["gene_effects"]["aggregators"] is None
    assert result["gene_effects"]["default_aggregator"] is None


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_aggregators_missing_type_400() -> None:
    client = AsyncClient()
    response = await _post_json(client, AGGREGATORS_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 400, response.content
    assert "annotator_type is required" in response.content.decode()


# ---------------------------------------------------------------------------
# Authenticated round-trip (these three carry WebAnnotationAuthentication)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_attributes_authenticated_returns_200() -> None:
    client = AsyncClient()
    await client.alogin(email="user@example.com", password="secret")
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
    })
    assert response.status_code == 200, response.content
    assert response.json()["attributes"][0]["name"] == "pos1"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_authenticated_returns_200() -> None:
    client = AsyncClient()
    await client.alogin(email="user@example.com", password="secret")
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1", "internal": False},
        ],
    })
    assert response.status_code == 200, response.content
    assert yaml.safe_load(response.json()) == [{
        "position_score": {
            "resource_id": "scores/pos1",
            "attributes": [
                {"name": "pos1", "source": "pos1", "internal": False},
            ],
        },
    }]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_aggregators_authenticated_returns_200() -> None:
    client = AsyncClient()
    await client.alogin(email="user@example.com", password="secret")
    response = await _post_json(client, AGGREGATORS_POST_URL, {
        "annotator_type": "position_score_annotator",
        "resource_id": "scores/pos1",
        "pipeline_id": "pipeline/test_pipeline",
        "attribute_sources": ["pos1"],
    })
    assert response.status_code == 200, response.content
    result = response.json()
    assert "pos1" in result
    assert result["pos1"]["default_aggregator"] == "mean"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_overlap_fraction_typed_in_the_editor(
) -> None:
    """A fraction typed into the editor form saves (gain#1125).

    The seam no other test covers: this endpoint BUILDS the annotator
    before dumping it, so the annotator's configuration guard runs on
    whatever the form posted -- and the form posts a STRING.  Why that is
    so, and why the template types the field `string`, is recorded where
    that decision lives, on the config template in `editor/views.py`.
    """
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "fragment_score",
        "resource_id": "cnv_collections/test_collection",
        "min_region_overlap_fraction": "0.5",
    })

    assert response.status_code == 200, response.content
    saved = yaml.safe_load(response.json())[0]["fragment_score"]
    # Echoed as posted rather than as coerced -- the dump serialises the
    # configuration the user supplied, not the annotator's reading of it.
    # What matters is that it survives into the saved pipeline, which the
    # annotator then accepts on the way back in.
    assert saved["min_region_overlap_fraction"] == "0.5"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("annotator_type,resources", [
    pytest.param(
        "position_score", {"resource_id": "scores/pos1"},
        id="position_score"),
    pytest.param(
        "allele_score", {"resource_id": "scores/allele1"},
        id="allele_score"),
    pytest.param(
        "effect_annotator",
        {"gene_models": "t4c8/t4c8_genes", "genome": "t4c8/t4c8_genome"},
        id="effect_annotator"),
])
async def test_async_annotator_yaml_region_length_cutoff_typed_in_the_editor(
    annotator_type: str, resources: dict[str, str],
) -> None:
    """A cutoff typed into the editor form saves (gain#1184).

    The same seam as the overlap fraction above, for the three types that
    offer ``region_length_cutoff``: this endpoint BUILDS the annotator
    before dumping it, so the annotator's configuration guard runs on
    whatever the form posted -- and the form posts a STRING.  Why the
    template types the field `string` is recorded where that decision
    lives, on the config templates in `editor/views.py`.
    """
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": annotator_type,
        **resources,
        "region_length_cutoff": "5",
    })

    assert response.status_code == 200, response.content
    saved = yaml.safe_load(response.json())[0][annotator_type]
    # Echoed as posted rather than as coerced, for the reason recorded on
    # the overlap fraction above.
    assert saved["region_length_cutoff"] == "5"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_promoter_len_typed_in_the_editor() -> None:
    """A promoter length typed into the editor form saves (gain#1209).

    The same seam as the region length cutoff above: this endpoint BUILDS
    the annotator before dumping it, and the form posts a STRING.  The
    effect annotator reads ``promoter_len`` through
    ``ParamsUsageMonitor.get_integer``, so the text is accepted and
    echoed as posted.
    """
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "effect_annotator",
        "gene_models": "t4c8/t4c8_genes",
        "genome": "t4c8/t4c8_genome",
        "promoter_len": "100",
    })

    assert response.status_code == 200, response.content
    saved = yaml.safe_load(response.json())[0]["effect_annotator"]
    assert saved["promoter_len"] == "100"


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_annotator_yaml_region_length_cutoff_not_a_number_400(
) -> None:
    """A cutoff that spells no number is refused before it is saved.

    What makes offering the field safe is not that the form's text
    reaches the annotator, but that the annotator reads it as a number
    (gain#1166) and refuses what is not one.  Pinned at the endpoint
    because that is where a form's mistake is caught: without the read,
    the text was accepted here and failed per-variant on the first
    annotation instead (gain#1179).
    """
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "pipeline/test_pipeline",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "region_length_cutoff": "big",
    })

    assert response.status_code == 400, response.content
    assert response.json()["error"] == (
        "Invalid annotator configuration: "
        "position_score configures region_length_cutoff: 'big', "
        "which is not a number."
    )


# ---------------------------------------------------------------------------
# Pinned exception-mapping regression (unbuildable -> 400, missing -> 404)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_aggregators_unbuildable_pipeline_maps_to_400() -> None:
    """A genuinely unbuildable (in-GRR) pipeline -> 400 (not 500).

    Validation is deferred to the background build (#150 H1), so an unbuildable
    saved pipeline first fails inside ``aget_pipeline``; that build failure must
    map to a 400, not escape as a 500.
    """
    bad_id = "broken/editor_post_bad_pipeline"
    bad_config = "- position_score: scores/does_not_exist"
    original = dict(annotation_base_view.GRR_PIPELINES)
    annotation_base_view.GRR_PIPELINES[bad_id] = {
        "id": bad_id, "content": bad_config,
    }
    try:
        client = AsyncClient()
        # The first request starts the build and answers 202 (gain#2654),
        # so the test asks again until the build failed.
        for _ in range(POLL_LIMIT):
            response = await _post_json(client, AGGREGATORS_POST_URL, {
                "annotator_type": "position_score_annotator",
                "resource_id": "scores/pos1",
                "pipeline_id": bad_id,
                "attribute_sources": ["pos1"],
            })
            if response.status_code != 202:
                break
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
        assert response.status_code == 400, response.content
    finally:
        annotation_base_view.GRR_PIPELINES.clear()
        annotation_base_view.GRR_PIPELINES.update(original)
        AnnotatorAggregators.lru_cache.unload_pipeline(bad_id)


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_attributes_missing_pipeline_maps_to_404() -> None:
    """A pipeline id that resolves to nothing -> 404 (not 500)."""
    client = AsyncClient()
    response = await _post_json(client, ATTRIBUTES_POST_URL, {
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "pipeline_id": "no/such/pipeline/exists",
    })
    assert response.status_code == 404, response.content


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_async_yaml_missing_pipeline_maps_to_404() -> None:
    """A pipeline id that resolves to nothing -> 404 (not 500)."""
    client = AsyncClient()
    response = await _post_json(client, YAML_POST_URL, {
        "pipeline_id": "no/such/pipeline/exists",
        "annotator_type": "position_score",
        "resource_id": "scores/pos1",
        "attributes": [
            {"name": "pos1", "source": "pos1", "internal": False},
        ],
    })
    assert response.status_code == 404, response.content


# ---------------------------------------------------------------------------
# Threaded non-blocking proof: a slow build must not park the event loop
# ---------------------------------------------------------------------------

@pytest.fixture
def slow_build(mocker: MockerFixture) -> float:
    """Make builds take ~``SLOW_BUILD_SECONDS`` on the loader thread.

    The injected delay sits at ``_load_pipeline_raw`` -- the same point a slow
    real GRR build would block, on the loader thread -- so the async path's
    off-loop await of that build is exercised faithfully. (#164 added the
    ``GPFWA_BUILD_DELAY_SECONDS`` env hook there too; monkeypatching here keeps
    the test self-contained and independent of process env.)

    Returns the injected latency for diagnostics only. The assertion bound is
    the independent ``STALL_THRESHOLD_SECONDS`` -- see ``loop_stall`` for why
    the two must not be the same number (#454).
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
async def test_concurrent_slow_aggregator_posts_do_not_park_event_loop(
    slow_build: float,
) -> None:
    """Concurrent slow GRR builds behind POSTs leave the loop responsive.

    Uses the REAL ThreadedTaskExecutor (production path). With the build wait
    left to the loader thread, a cheap heartbeat coroutine keeps ticking
    while N annotator_aggregators POSTs ask again until the build ends. If
    the build were resolved ON the loop thread (the bug this issue fixes), the
    heartbeat would stall for the whole slow-build window.

    Discriminating: the assertion ``worst_gap < STALL_THRESHOLD_SECONDS`` only
    holds if the loop kept turning *during* the build. The four concurrent
    POSTs dedupe onto ONE shared build future, so a loop parked on
    ``future.result()`` would show a single gap of ~``SLOW_BUILD_SECONDS``
    (measured 2.05s) -- not four times it. The off-loop await keeps every
    inter-tick gap near the heartbeat interval instead.
    """
    # Force a cold cache so each request actually waits on a build.
    AnnotatorAggregators.lru_cache.unload_pipeline("pipeline/test_pipeline")

    heartbeats: list[float] = []
    stop = asyncio.Event()

    async def heartbeat() -> None:
        while not stop.is_set():
            heartbeats.append(time.monotonic())
            await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)

    async def fire_request() -> int:
        # The endpoint answers 202 at once while the build runs
        # (gain#2654), so each request asks again, as the editor does.
        client = AsyncClient()
        for _ in range(POLL_LIMIT):
            response = await _post_json(client, AGGREGATORS_POST_URL, {
                "annotator_type": "position_score_annotator",
                "resource_id": "scores/pos1",
                "pipeline_id": "pipeline/test_pipeline",
                "attribute_sources": ["pos1"],
            })
            if response.status_code != 202:
                return response.status_code
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
        return -1

    hb_task = asyncio.ensure_future(heartbeat())
    requests = [asyncio.ensure_future(fire_request()) for _ in range(4)]
    statuses = await asyncio.gather(*requests)
    stop.set()
    await hb_task

    assert all(s == 200 for s in statuses), statuses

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
    assert len(heartbeats) >= 5, len(heartbeats)
