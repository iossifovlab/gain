"""Views for annotator editor API."""
import json
import sys
from itertools import islice
from pathlib import Path
from typing import Any, ClassVar

import yaml
from asgiref.sync import sync_to_async
from gain.annotation.annotation_config import (
    AnnotationConfigParser,
    AnnotationConfigurationError,
    AnnotatorInfo,
)
from gain.annotation.annotation_factory import (
    build_pipeline_annotator,
    check_for_repeated_attributes_in_pipeline,
    get_annotator_factory,
    get_available_annotator_types,
)
from gain.annotation.annotation_pipeline import Annotator
from gain.genomic_resources.aggregators import (
    AGGREGATOR_CLASS_DICT,
    NUMERIC_ONLY_AGGREGATORS,
)
from gain.genomic_resources.resource_types import (
    RETIRED_ANNOTATOR_NAMES,
    equivalent_resource_types,
    retired_annotator_message,
)
from gain.genomic_resources.utils import read_resource_id_label
from rest_framework.views import Request, Response, status

from web_annotation.annotation_base_view import (
    AnnotationBaseView,
    AsyncAnnotationBaseView,
)
from web_annotation.authentication import WebAnnotationAuthentication
from web_annotation.pipeline_cache import ThreadSafePipeline
from web_annotation.utils import non_object_body_response

#: The body of an editor answer while the build of the pipeline runs.
LOADING_BODY: dict[str, str] = {"status": "loading"}


def _loading_response() -> Response:
    """Answer 202 for a request that needs a pipeline still being built.

    No editor request waits for a pipeline build (gain#2654): the client
    asks again after ``pipeline_status`` reports ``loaded``.
    """
    return Response(dict(LOADING_BODY), status=status.HTTP_202_ACCEPTED)


class _InvalidSearchTermError(Exception):
    """Raised off-loop when a search term is not a string.

    Lets ``_collect_attributes`` defer the search-term type check until after
    the factory build (master's order) and have the async caller map it to the
    same 400 ("Search term must be a string").
    """


class _NoEditorTemplateError(Exception):
    """Raised for a registered annotator type the editor cannot draw a form for.

    Deliberately distinct from the ``ValueError`` that means "GAIn does not
    have this annotator at all": these are different answers to a client.
    ``AnnotatorConfig`` refuses with a 400 that says which of the two
    happened, because collapsing them would either tell a user that
    ``chrom_mapping`` is unknown -- it is not, it is usable in a pipeline
    -- or make an unregistered name look like a temporary gap here.

    ``ResourceAnnotators`` also catches it, to skip a type it cannot offer
    a form for. That branch does not currently fire: that endpoint walks
    ``_get_annotator_types()``, and every one of those nine is templated.
    It is carried because the two lists are maintained independently, so
    the day they diverge decides between one skipped annotator and a 500.
    """


def _unavailable_annotator_message(annotator_type: str) -> str:
    """Return what to tell a client that named an unusable annotator type.

    Every editor endpoint checks the available types before it reaches
    GAIn's registry, so the registry's own message for a retired name never
    surfaces here. This restates it, and otherwise keeps the generic text:
    a name GAIn never had has no replacement to name, and inventing one
    would be a guess.
    """
    if annotator_type in RETIRED_ANNOTATOR_NAMES:
        return retired_annotator_message(annotator_type)
    return f"Unknown annotator_type: {annotator_type}"


def _build_editor_annotator(
    pipeline: ThreadSafePipeline,
    annotator_type: str,
    data: dict[str, Any],
) -> Annotator:
    """Build an annotator from a configuration that the editor posted.

    Raises ``AnnotationConfigurationError`` when the factory refuses the
    configuration with a ``ValueError`` or a ``FileNotFoundError``, as
    ``build_pipeline_annotator`` does. Unlike that function, it runs no
    unused-parameter or repeated-attribute check: the editor posts partial
    configurations while the user types.
    """
    annotator_config = AnnotatorInfo(annotator_type, [], data)
    factory = get_annotator_factory(annotator_type)
    try:
        return factory(pipeline, annotator_config)
    except (ValueError, FileNotFoundError) as error:
        raise AnnotationConfigurationError(
            f"The {annotator_config.annotator_id} annotator"
            f" configuration is incorrect: ",
            error) from error


class EditorMixin:  # pylint: disable=too-few-public-methods
    """Editor-specific helpers shared by the sync and async editor bases.

    These helpers are pure config/template builders -- no ORM, no GRR build --
    so they are mixed into BOTH ``EditorView`` (sync) and ``AsyncEditorView``
    (async). The cache/executors and the (a)``get_pipeline`` machinery come
    from ``AnnotationMixin`` via the concrete annotation base each editor base
    inherits, so the single-shared-cache invariant (iossifovlab/gain#163) is
    preserved across both editor paths.
    """

    def _get_annotator_types(self) -> list[str]:
        """Get all available annotator types from the DAE registry."""

        return [
            "position_score_annotator",
            "allele_score_annotator",
            "gene_score_annotator",
            "gene_set_annotator",
            "fragment_score_annotator",
            "effect_annotator",
            "simple_effect_annotator",
            "liftover_annotator",
            "normalize_allele_annotator",
        ]

    # No trailing '#': every use below appends its own '#<anchor>'.  This
    # carried one, so every documentation link was emitted as `...html##a`,
    # whose fragment matches no element and silently lands at the top of
    # the page.  Pre-existing for all nine annotators; fixed here because
    # gain#471 requires the fragment score's Help link to actually resolve,
    # and leaving the other eight broken would be arbitrary.
    BASE_DOC_URL = "https://iossifovlab.com/gaindocs/annotation_infrastructure.html"

    def _get_annotator_config_template(
        self, annotator_type: str,
    ) -> dict[str, Any]:
        """
        Temporary method to get annotator config template
        until it is implemented internally in DAE.
        """

        if annotator_type not in get_available_annotator_types():
            raise ValueError(
                _unavailable_annotator_message(annotator_type))

        if annotator_type == "position_score_annotator":
            return {
                "annotator_type": "position_score_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#position-score-annotator"
                ),
                "resource_id": {
                    "field_type": "resource",
                    "resource_type": "position_score",
                    "optional": False,
                },
                # Read by `GenomicScoreAnnotatorBase`, so a parameter of
                # both genomic score annotators.  The effect annotator
                # offers it too, but reads it for itself rather than off
                # that base (gain#1184).  All three annotators share the
                # 15,000,000 bp default.  `string` for the reason
                # recorded on the fragment score template below: the
                # form renders no numeric field.  What makes the text safe is
                # gain#1166, which gave the annotators
                # `ParamsUsageMonitor.get_integer` -- a cutoff this form
                # posts quoted means the number it spells.  Offered
                # before that, it reached the annotator as a string and a
                # saved pipeline failed on its first annotation
                # (`int > str`), which is why gain#1179 withdrew it.
                "region_length_cutoff": {
                    "field_type": "string",
                    "optional": True,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        # Both spellings, for the same reason the fragment score below takes
        # three: the refusal for the retired `np_score` sends its reader here
        # to write `allele_score`, and this template *emits* that spelling,
        # so an endpoint that took only the suffixed one would 500 on both
        # its own migration advice and its own output (#919).
        if annotator_type in ("allele_score_annotator", "allele_score"):
            return {
                "annotator_type": "allele_score",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#allele-score-annotator"
                ),
                "resource_id": {
                    "field_type": "resource",
                    "resource_type": "allele_score",
                    "optional": False,
                },
                # The annotator's own parameters (gain#1165), `string`
                # for the reason recorded on the fragment score template
                # below.  `allele_filter` is the analogue of
                # `fragment_filter`.
                "allele_filter": {
                    "field_type": "string",
                    "optional": True,
                },
                "mode": {
                    "field_type": "string",
                    "optional": True,
                },
                # The same cutoff, for the reason recorded on the
                # position score template above.
                "region_length_cutoff": {
                    "field_type": "string",
                    "optional": True,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "gene_score_annotator":
            return {
                "annotator_type": "gene_score_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#gene-score-annotator"
                ),
                "resource_id": {
                    "field_type": "resource",
                    "resource_type": "gene_score",
                    "optional": False,
                },
                "input_gene_list": {
                    "field_type": "attribute",
                    "attribute_type": "gene_list",
                    "optional": False,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "gene_set_annotator":
            return {
                "annotator_type": "gene_set_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#gene-set-annotator"
                ),
                "resource_id": {
                    "field_type": "resource",
                    "resource_type": "gene_set_collection",
                    "optional": False,
                },
                "input_gene_list": {
                    "field_type": "attribute",
                    "attribute_type": "gene_list",
                    "optional": False,
                },
            }
        # All three spellings resolve to the same template, so a pipeline
        # saved with the legacy name still opens in the editor -- but what
        # the template EMITS is the new vocabulary, so anything saved from
        # here is written the new way, and re-saving a legacy pipeline is
        # how a user clears the deprecation warning (gain#538).  That is
        # also why `fragment_score` itself is accepted: the template emits
        # it, so refusing it would refuse this endpoint's own output --
        # the round trip gain#919 restored for the allele score (gain#959).
        if annotator_type in (
                "fragment_score_annotator",
                "fragment_score",
                "cnv_collection_annotator"):
            return {
                "annotator_type": "fragment_score",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#fragment-score-annotator"
                ),
                "resource_id": {
                    "field_type": "resource",
                    # Resolved against BOTH accepted resource types by the
                    # resources endpoint -- a repository that never
                    # migrated declares `cnv_collection`, and filtering on
                    # this string alone would offer the user an empty
                    # picker.
                    "resource_type": "fragment_score",
                    "optional": False,
                },
                "fragment_filter": {
                    "field_type": "string",
                    "optional": True,
                },
                # The two overlap thresholds (gain#1125), each named for
                # the length it is denominated by.  `string` because that
                # is what the form can render -- the UI branches on
                # `resource | string | bool | attribute` and a numeric
                # field_type would match none of them, leaving the field
                # invisible.  The annotator reads the text as the number
                # it spells, which is also what makes the value this form
                # posts acceptable back to it.
                "min_region_overlap_fraction": {
                    "field_type": "string",
                    "optional": True,
                },
                "min_fragment_overlap_fraction": {
                    "field_type": "string",
                    "optional": True,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "effect_annotator":
            return {
                "annotator_type": "effect_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#effect-annotator"
                ),
                "gene_models": {
                    "field_type": "resource",
                    "resource_type": "gene_models",
                    "optional": False,
                },
                "genome": {
                    "field_type": "resource",
                    "resource_type": "genome",
                    "optional": True,
                },
                # The same cutoff, for the reason recorded on the
                # position score template above.  The effect annotator
                # reads it itself, with the same 15,000,000 bp default as
                # the score annotators, and the form offers the key, not
                # the default.
                "region_length_cutoff": {
                    "field_type": "string",
                    "optional": True,
                },
                # A count of bases, typed as `string` for the same reason:
                # the effect annotator reads it through
                # `ParamsUsageMonitor.get_integer`, so the text the form
                # posts is the number it spells.
                "promoter_len": {
                    "field_type": "string",
                    "optional": True,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "simple_effect_annotator":
            return {
                "annotator_type": "effect_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#effect-annotator"
                ),
                "gene_models": {
                    "field_type": "resource",
                    "resource_type": "gene_models",
                    "optional": False,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "liftover_annotator":
            return {
                "annotator_type": "liftover_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#liftover-annotator"
                ),
                "chain": {
                    "field_type": "resource",
                    "resource_type": "liftover_chain",
                    "optional": False,
                },
                "source_genome": {
                    "field_type": "resource",
                    "resource_type": "genome",
                    "optional": False,
                },
                "target_genome": {
                    "field_type": "resource",
                    "resource_type": "genome",
                    "optional": False,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }
        if annotator_type == "normalize_allele_annotator":
            return {
                "annotator_type": "normalize_allele_annotator",
                "documentation_url": (
                    f"{self.BASE_DOC_URL}#normalize-allele-annotator"
                ),
                "genome": {
                    "field_type": "resource",
                    "resource_type": "genome",
                    "optional": False,
                },
                "input_annotatable": {
                    "field_type": "attribute",
                    "attribute_type": "annotatable",
                    "optional": True,
                },
            }

        # Registry-HAS only -- see `_NoEditorTemplateError`.
        raise _NoEditorTemplateError(
            "No editor configuration template for annotator_type: "
            f"{annotator_type}")


class EditorView(EditorMixin, AnnotationBaseView):
    """Synchronous base view for editor API endpoints.

    Dispatch is unchanged from ``AnnotationBaseView``; every existing sync
    editor view keeps working untouched. Editor helpers come from
    ``EditorMixin``; cache/executors from ``AnnotationMixin``.
    """


class AsyncEditorView(EditorMixin, AsyncAnnotationBaseView):
    """Async base view (``adrf``) for editor read GETs and POSTs that await the
    build.

    Shares the same ``EditorMixin`` helpers as ``EditorView`` and the same
    cache/executors as every other annotation view (via ``AnnotationMixin``).
    ``adrf`` dispatches a view async iff *all* its handlers are coroutines, so
    a subclass must expose ONLY async handlers (iossifovlab/gain#165).
    """


class AnnotatorConfig(EditorView):
    """View for annotator configuration templates."""
    def post(self, request: Request) -> Response:
        """POST method to get annotator config template."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        data = {**request.data}
        if "annotator_type" not in data:
            return Response(
                {"error": "annotator_type is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        annotator_type = data.pop("annotator_type", None)

        if not isinstance(annotator_type, str):
            return Response(
                {"error": "annotator_type must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # The three sibling endpoints answer an unusable annotator_type with
        # a 400; this one let the helper's ValueError escape as a 500, so a
        # client naming a retired -- or merely misspelt -- annotator got no
        # usable error at all. Pre-existing, and fixed here because #919
        # requires this endpoint to deliver the migration message.
        try:
            result = self._get_annotator_config_template(annotator_type)
        except (ValueError, _NoEditorTemplateError) as error:
            return Response(
                {"error": str(error)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        for key, value in data.items():
            if key in result:
                result[key]["value"] = value

        return Response(result, status=status.HTTP_200_OK)


class AnnotatorTypes(EditorView):
    """View for available annotator types."""
    def get(self, _request: Request) -> Response:
        """GET method to retrieve available annotator types."""
        annotator_types = self._get_annotator_types()
        return Response(annotator_types, status=status.HTTP_200_OK)


class AnnotatorAttributes(AsyncEditorView):
    """View for annotator attributes.

    The view never waits for the pipeline build: it answers 202 with
    ``{"status": "loading"}`` while the build runs. The annotator factory
    build and the attribute-spec computation touch GRR metadata, so they run
    off the loop via ``sync_to_async`` (asgiref default thread_sensitive).
    Build failure -> 400, missing -> 404 mapping comes from
    ``aget_pipeline_if_loaded``.
    ``request.data`` is parsed by adrf without blocking the loop. There is no
    ORM and no ``annotate()`` here, so no dedicated executor is needed.
    """

    ATTRIBUTE_PAGE_SIZE = 50

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    async def post(self, request: Request) -> Response:
        """POST method to get annotator attributes."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        data = dict(request.data)
        if "annotator_type" not in data:
            return Response(
                {"error": "annotator_type is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        annotator_type = data.pop("annotator_type")

        if not isinstance(annotator_type, str):
            return Response(
                {"error": "annotator_type must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pipeline_id = data.pop("pipeline_id", None)
        if pipeline_id is None or not isinstance(pipeline_id, str):
            return Response(
                {"error": "A pipeline_id string is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        page = data.pop("page", 0)
        if not isinstance(page, int) or isinstance(page, bool):
            return Response(
                {"error": f"page must be an integer: {json.dumps(page)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if page < 0:
            return Response(
                {"error": f"page must be non-negative: {page}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # `islice` refuses indices past `sys.maxsize` with a ValueError,
        # which neither this view nor DRF would turn into a 4xx.
        if (page + 1) * self.ATTRIBUTE_PAGE_SIZE > sys.maxsize:
            return Response(
                {"error": (
                    f"page {page} addresses positions past the maximal "
                    f"supported index {sys.maxsize}"
                )},
                status=status.HTTP_400_BAD_REQUEST,
            )

        search_term = data.pop("search", None)

        # Build failure -> 400, missing -> 404 mapping comes from
        # aget_pipeline_if_loaded; a build that runs answers 202.
        # Resolved before the unknown-type check to preserve the exact prior
        # validation order of the sync handler. The search-term string-type
        # check stays inside _collect_attributes (after the factory build) so a
        # dual-invalid request -- non-string search AND an unbuildable annotator
        # config -- still yields the build's 400, exactly as master did.
        pipeline = await self.aget_pipeline_if_loaded(
            pipeline_id, request.user)
        if pipeline is None:
            return _loading_response()

        data["work_dir"] = "/tmp"  # ruff: ignore[hardcoded-temp-file]

        if annotator_type not in get_available_annotator_types():
            return Response(
                {"error": _unavailable_annotator_message(annotator_type)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Factory build + spec computation touch GRR metadata; run off the loop.
        try:
            attributes_result, total_attribute_count = await sync_to_async(
                self._collect_attributes)(
                pipeline, annotator_type, data, page, search_term,
            )
        except AnnotationConfigurationError as e:
            return Response(
                {"error": f"Invalid annotator configuration: {e!s}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except _InvalidSearchTermError:
            return Response(
                {"error": "Search term must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "page": page,
                "total_pages": (
                    total_attribute_count + self.ATTRIBUTE_PAGE_SIZE - 1
                ) // self.ATTRIBUTE_PAGE_SIZE,
                "total_attributes": total_attribute_count,
                "attributes": attributes_result,
            },
            status=status.HTTP_200_OK,
        )

    def _collect_attributes(
        self,
        pipeline: ThreadSafePipeline,
        annotator_type: str,
        data: dict[str, Any],
        page: int,
        search_term: Any,
    ) -> tuple[list[dict[str, Any]], int]:
        """Build the annotator and page its attribute specs off the loop.

        Touches GRR metadata (factory build, ``get_attribute_specs``); raises
        ``AnnotationConfigurationError`` for an invalid annotator config and
        ``_InvalidSearchTermError`` for a non-string ``search_term`` (checked
        after the build, matching master), both mapped to 400 by the caller.
        """
        annotator = _build_editor_annotator(pipeline, annotator_type, data)
        all_specs = annotator.get_attribute_specs()
        attributes_by_source = {
            attr.source: attr for attr in annotator.attributes
        }
        if search_term is None:
            attribute_items: Any = list(all_specs.items())
        else:
            # Master validated the search-term type HERE, after the factory
            # build -- so a non-string search on an unbuildable config surfaces
            # the build's 400 first. Preserve that by checking after the build
            # and mapping to the same 400 in the caller (#166 review).
            if not isinstance(search_term, str):
                raise _InvalidSearchTermError
            attribute_items = [
                (name, spec)
                for name, spec in all_specs.items()
                if search_term.lower() in spec.source.lower()
                or search_term.lower() in spec.description.lower()
            ]
        total_attribute_count = len(attribute_items)
        page_attributes = islice(
            attribute_items,
            page * self.ATTRIBUTE_PAGE_SIZE,
            (page + 1) * self.ATTRIBUTE_PAGE_SIZE,
        )
        attributes_result = []
        for source, spec in page_attributes:
            attr = attributes_by_source.get(source)
            attributes_result.append({
                "name": attr.name if attr else source,
                **spec.as_dict(),
            })
        return attributes_result, total_attribute_count


class PipelineAttributes(AsyncEditorView):
    """View for annotator attributes.

    The view never waits for the pipeline build: it answers 202 with
    ``{"status": "loading"}`` while the build runs. The pipeline-metadata reads
    (``get_attributes`` / ``get_attributes_by_type``) touch GRR, so they run
    off the loop via ``sync_to_async`` (asgiref default thread_sensitive). There
    is no ``annotate()`` and no ORM here, so no dedicated executor is needed.
    """

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    async def get(self, request: Request) -> Response:
        """GET method to get pipeline attributes."""
        pipeline_id = request.query_params.get("pipeline_id")
        if pipeline_id is None:
            return Response(
                {"error": "pipeline_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        attribute_type = request.query_params.get("attribute_type")
        if attribute_type is not None and not isinstance(attribute_type, str):
            return Response(
                {"error": "attribute_type must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Build failure -> 400, missing -> 404 mapping comes from
        # aget_pipeline_if_loaded; a build that runs answers 202.
        pipeline = await self.aget_pipeline_if_loaded(
            pipeline_id, request.user)
        if pipeline is None:
            return _loading_response()

        result = await sync_to_async(self._collect_attribute_names)(
            pipeline, attribute_type,
        )

        return Response(result, status=status.HTTP_200_OK)

    @staticmethod
    def _collect_attribute_names(
        pipeline: ThreadSafePipeline, attribute_type: str | None,
    ) -> list[str]:
        """Read attribute names off the loop (touches GRR metadata)."""
        if attribute_type is not None:
            attributes = pipeline.get_attributes_by_type(attribute_type)
        else:
            attributes = pipeline.get_attributes()
        return [attr.name for attr in attributes]


class AnnotatorYAML(AsyncEditorView):
    """View for annotator configuration in YAML format.

    The view never waits for the pipeline build: it answers 202 with
    ``{"status": "loading"}`` while the build runs. The subsequent
    ``build_pipeline_annotator`` / repeated-attribute check and config
    serialization touch GRR metadata, so they run off the loop via
    ``sync_to_async``. Build failure -> 400, missing -> 404 mapping comes
    from ``aget_pipeline_if_loaded``; ``request.data`` is
    parsed by adrf without blocking the loop. No ORM, no ``annotate()``.
    """

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    async def post(self, request: Request) -> Response:
        """POST method to get annotator config in YAML format."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        data = dict(request.data)
        if "annotator_type" not in data:
            return Response(
                {"error": "annotator_type is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if "pipeline_id" not in data:
            return Response(
                {"error": "pipeline_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pipeline_id = data.pop("pipeline_id")
        if not isinstance(pipeline_id, str):
            return Response(
                {"error": "pipeline_id must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Build failure -> 400, missing -> 404 mapping comes from
        # aget_pipeline_if_loaded; a build that runs answers 202.
        pipeline = await self.aget_pipeline_if_loaded(
            pipeline_id, request.user)
        if pipeline is None:
            return _loading_response()

        annotator_type = data.pop("annotator_type")

        if not isinstance(annotator_type, str):
            return Response(
                {"error": "annotator_type must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if annotator_type not in get_available_annotator_types():
            return Response(
                {"error": _unavailable_annotator_message(annotator_type)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Annotator build + repeated-attribute check + serialization touch GRR
        # metadata; run off the loop.
        try:
            config_yaml = await sync_to_async(self._build_annotator_yaml)(
                pipeline, annotator_type, data,
            )
        except AnnotationConfigurationError as e:
            return Response(
                {"error": f"Invalid annotator configuration: {e!s}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(config_yaml, status=status.HTTP_200_OK)

    @staticmethod
    def _build_annotator_yaml(
        pipeline: ThreadSafePipeline,
        annotator_type: str,
        data: dict[str, Any],
    ) -> str:
        """Build the annotator against the pipeline and dump its config to YAML.

        Touches GRR metadata; raises ``AnnotationConfigurationError`` for an
        invalid config or a repeated-attribute clash, which the caller maps to
        400.
        """
        _, annotator_configs = AnnotationConfigParser.parse_raw(
            [{annotator_type: data}])

        assert len(annotator_configs) == 1
        annotator_config = annotator_configs[0]

        build_pipeline_annotator(
            pipeline, annotator_config, Path("./work"),
        )
        check_for_repeated_attributes_in_pipeline(
            pipeline, annotator_config=annotator_config,
        )

        config_dict = annotator_config.to_dict()

        if "work_dir" in config_dict[annotator_type]:
            del config_dict[annotator_type]["work_dir"]

        return yaml.safe_dump(
            [config_dict],
            sort_keys=False,
            default_flow_style=False,
        )


class ResourceAnnotators(EditorView):
    """View for annotators associated with a resource."""

    def get(self, request: Request) -> Response:
        """GET method to retrieve annotators associated with a resource."""
        resource_id = request.query_params.get("resource_id")
        if resource_id is None:
            return Response(
                {"error": "resource_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            resource = self.grr.get_resource(resource_id)
        except ValueError:
            return Response(
                {"error": f"Resource '{resource_id}' not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        configs = {}

        for annotator_type in self._get_annotator_types():
            config = {
                "annotator_type": annotator_type,
            }
            matched = False
            try:
                template = self._get_annotator_config_template(annotator_type)
            except _NoEditorTemplateError:
                continue
            for field_name, field in template.items():
                if isinstance(field, dict):
                    field_type = field.get("field_type")
                    if field_type is not None and field_type == "resource":
                        resource_type = field.get("resource_type")
                        # Expanded, not compared: the fragment score
                        # template names `fragment_score` while an
                        # unmigrated resource declares `cnv_collection`,
                        # and an equality match here empties `configs` while
                        # `default` still names an annotator -- which the
                        # UI then looks up in the empty list.
                        if resource_type is not None and (
                            resource.get_type()
                            in equivalent_resource_types(resource_type)
                        ):
                            matched = True
                            config[field_name] = resource_id
                            break

            if (
                resource.get_type() == "liftover_chain" and
                annotator_type == "liftover_annotator"
            ):
                # Read the way every other resource-id label is read: a
                # mapping whatever the resource declared, and a value that
                # is not a non-empty string reported and treated as absent
                # (gain#654, gain#1053) -- so the config the editor offers
                # never carries a value `get_resource` cannot even try.
                for label in ("source_genome", "target_genome"):
                    genome_id = read_resource_id_label(resource, label)
                    if genome_id is not None:
                        config[label] = genome_id

            if not matched:
                continue
            configs[annotator_type] = config

        resource_default_annotators_mapping = {
            "allele_score": "allele_score_annotator",
            "fragment_score": "fragment_score_annotator",
            # Both map to the one annotator, whose template emits the new
            # vocabulary.
            "cnv_collection": "fragment_score_annotator",
            "gene_models": "effect_annotator",
            "gene_score": "gene_score_annotator",
            "gene_set_collection": "gene_set_annotator",
            "liftover_chain": "liftover_annotator",
            "position_score": "position_score_annotator",
        }

        return Response(
            {
                "default": resource_default_annotators_mapping.get(
                    resource.get_type()),
                "configs": configs,
            }, status=status.HTTP_200_OK)


class PipelineStatus(AsyncEditorView):
    """View for pipeline status and statistics.

    The view starts the build of a pipeline that is not cached and never
    waits for it: the body has ``"status": "loading"`` while the build runs,
    and ``"status": "loaded"`` with the pipeline statistics after it. A
    failed build answers 400, and a pipeline that does not exist answers
    404. The pipeline-metadata reads touch GRR and run off the loop via
    ``sync_to_async``. No ``annotate()`` and no ORM here.
    """

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    async def get(self, request: Request) -> Response:
        """GET method to retrieve pipeline status."""
        pipeline_id = request.query_params.get("pipeline_id")
        if pipeline_id is None:
            return Response(
                {"error": "pipeline_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pipeline = await self.aget_pipeline_if_loaded(
            pipeline_id, request.user)
        if pipeline is None:
            return Response(dict(LOADING_BODY), status=status.HTTP_200_OK)

        status_info = await sync_to_async(self._build_status_info)(pipeline)

        return Response(status_info, status=status.HTTP_200_OK)

    @staticmethod
    def _build_status_info(pipeline: ThreadSafePipeline) -> dict[str, Any]:
        """Read pipeline metadata off the loop (touches GRR)."""
        return {
            "status": "loaded",
            "attributes_count": len(pipeline.get_attributes()),
            "annotators_count": len(pipeline.annotators),
            "annotatables": [
                attr.name for attr in
                pipeline.get_attributes_by_type("annotatable")
            ],
            "gene_lists": [
                attr.name for attr in
                pipeline.get_attributes_by_type("gene_list")
            ],
        }


class Aggregators(EditorView):
    """View listing all available aggregator types and their metadata."""

    def get(self, _request: Request) -> Response:
        """GET method to retrieve all aggregator types."""
        result = []
        for aggregator_type, aggregator_class in AGGREGATOR_CLASS_DICT.items():
            entry: dict[str, Any] = {
                "aggregator_type": aggregator_type,
                "parametrized": aggregator_class.parametrized,
            }
            if aggregator_class.default_parameter is not None:
                entry["default_parameter_value"] = (
                    aggregator_class.default_parameter)
            result.append(entry)
        return Response(result, status=status.HTTP_200_OK)


class AnnotatorAggregators(AsyncEditorView):
    """View for computing valid aggregators per attribute source.

    The view never waits for the pipeline build: it answers 202 with
    ``{"status": "loading"}`` while the build runs. The annotator factory
    build and per-source spec lookup touch GRR metadata, so they run off the
    loop via ``sync_to_async``. Build failure -> 400, missing -> 404 mapping
    comes from ``aget_pipeline_if_loaded``;
    ``request.data`` is parsed by adrf without blocking the loop. No ORM, no
    ``annotate()``.
    """

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    async def post(self, request: Request) -> Response:
        """POST method to get valid aggregators per attribute source."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        data = dict(request.data)

        if "annotator_type" not in data:
            return Response(
                {"error": "annotator_type is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if "pipeline_id" not in data:
            return Response(
                {"error": "pipeline_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        annotator_type = data.pop("annotator_type")
        pipeline_id = data.pop("pipeline_id")
        attribute_sources = data.pop("attribute_sources", [])

        if not isinstance(annotator_type, str):
            return Response(
                {"error": "annotator_type must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(pipeline_id, str):
            return Response(
                {"error": "pipeline_id must be a string"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(attribute_sources, list):
            return Response(
                {"error": "attribute_sources must be a list"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Build failure -> 400, missing -> 404 mapping comes from
        # aget_pipeline_if_loaded; a build that runs answers 202.
        pipeline = await self.aget_pipeline_if_loaded(
            pipeline_id, request.user)
        if pipeline is None:
            return _loading_response()
        data["work_dir"] = "/tmp"  # ruff: ignore[hardcoded-temp-file]

        if annotator_type not in get_available_annotator_types():
            return Response(
                {"error": _unavailable_annotator_message(annotator_type)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Factory build + spec lookup touch GRR metadata; run off the loop.
        try:
            result = await sync_to_async(self._compute_aggregators)(
                pipeline, annotator_type, data, attribute_sources,
            )
        except AnnotationConfigurationError as e:
            return Response(
                {"error": f"Invalid annotator configuration: {e!s}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result, status=status.HTTP_200_OK)

    @staticmethod
    def _compute_aggregators(
        pipeline: ThreadSafePipeline,
        annotator_type: str,
        data: dict[str, Any],
        attribute_sources: list[Any],
    ) -> dict[str, Any]:
        """Build the annotator and compute valid aggregators off the loop.

        Touches GRR metadata; raises ``AnnotationConfigurationError`` for an
        invalid annotator config, which the caller maps to 400.
        """
        annotator = _build_editor_annotator(pipeline, annotator_type, data)

        all_specs = annotator.get_attribute_specs()
        attributes_by_source = {
            attr.source: attr for attr in annotator.attributes
        }

        result: dict[str, Any] = {}
        for source in attribute_sources:
            if not isinstance(source, str):
                continue
            spec = all_specs.get(source)
            if spec is None or not spec.supports_aggregation:
                result[source] = {
                    "aggregators": None, "default_aggregator": None}
                continue

            valid_aggregators = [
                agg_type
                for agg_type in AGGREGATOR_CLASS_DICT
                if agg_type not in NUMERIC_ONLY_AGGREGATORS
                or spec.value_type in {"int", "float"}
            ]

            attr = attributes_by_source.get(source)
            default_aggregator = attr.aggregator if attr else None

            result[source] = {
                "aggregators": valid_aggregators,
                "default_aggregator": default_aggregator,
            }

        return result
