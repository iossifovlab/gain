"""Module for single allele annotation views."""
from datetime import datetime
from typing import Any, ClassVar, cast

from asgiref.sync import sync_to_async
from django.db.models import CharField, QuerySet
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.http import last_modified
from gain import logging
from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import Attribute
from gain.annotation.annotation_pipeline import Annotator
from gain.annotation.gene_score_annotator import GeneScoreAnnotator
from gain.annotation.genomic_score_annotator_base import (
    GenomicScoreAnnotatorBase,
)
from gain.annotation.record_to_annotatable import (
    MalformedRecordError,
    build_annotatable_from_dict,
)
from gain.gene_scores.gene_scores import build_gene_score_from_resource
from gain.genomic_resources.aggregators import Aggregator
from gain.genomic_resources.genomic_scores import build_score_from_resource
from gain.genomic_resources.histogram import (
    Histogram,
    NullHistogram,
    NullHistogramConfig,
)
from gain.genomic_resources.reference_genome import ReferenceGenome
from gain.genomic_resources.repository import GenomicResource
from rest_framework import generics, permissions, views
from rest_framework.views import Request, Response

from web_annotation.annotation_base_view import (
    AnnotationBaseView,
    AsyncAnnotationBaseView,
)
from web_annotation.authentication import WebAnnotationAuthentication
from web_annotation.messages import (
    DAE_INDEL_NOT_SUPPORTED,
    INVALID_ANNOTATABLE,
    PIPELINE_CHANGED_DURING_ANNOTATION,
    SINGLE_ALLELE_QUOTA_EXCEEDED,
)
from web_annotation.models import AlleleQuery, BaseUser, User
from web_annotation.pipeline_cache import (
    PipelineClosed,
    ThreadSafePipeline,
    await_build,
)
from web_annotation.serializers import AlleleSerializer
from web_annotation.single_allele_annotation.throttling import (
    AnnotateUserRateThrottle,
)
from web_annotation.utils import non_object_body_response

logger = logging.getLogger(__name__)


class _ReferenceGenomeNeededError(Exception):
    """The requested allele converts only against a real genome."""


class _NoReferenceGenome:
    """Reference-genome stand-in that refuses every sequence read.

    A single-allele request names no genome. The annotatable builder reads
    one only once it has chosen a DAE converter, parsed the position and
    matched an ``ins(...)`` / ``del(...)`` variant -- so a read here is
    exactly the well-formed allele that needs a genome, told apart from
    one that is malformed (iossifovlab/gain#1680).
    """

    resource_id = None

    def get_sequence(self, chrom: str, start: int, stop: int) -> str:
        raise _ReferenceGenomeNeededError(chrom, start, stop)

    def __getattr__(self, name: str) -> Any:
        # Any other member means the builder's use of the genome outgrew
        # this stand-in. Fail loudly -- a RuntimeError is outside the
        # malformed-input catch, which would pass it off as a 400.
        raise RuntimeError(
            f"single-allele stand-in genome has no {name!r}; "
            "the annotatable builder now reads more of the genome",
        )


_NO_REFERENCE_GENOME = cast(ReferenceGenome, _NoReferenceGenome())


def resource_index_url(resource: GenomicResource) -> str:
    """Return the URL of the resource's documentation page.

    Built from the resource's own public URL rather than from one base
    URL for the whole repository: a GRR is not necessarily one place.
    Production serves a group whose children are published on different
    hosts, and only the resource knows which of them it came from
    (#838).

    Spelling the address is the join's business, not this caller's; see
    ``GenomicResource.get_public_url``.
    """
    return f"{resource.get_public_url()}/index.html"


def get_histogram_genomic_score(
    resource: GenomicResource, score_id: str,
) -> tuple[Histogram, dict[str, Any]]:
    """Get histogram and extra data for a genomic score."""
    if resource.get_type() not in [
        "allele_score", "position_score",
    ]:
        raise ValueError(f"{resource.resource_id} is not a genomic score!")
    score = build_score_from_resource(resource)
    if score_id not in score.score_definitions:
        return NullHistogram(NullHistogramConfig("score id not found")), {}
    score_def = score.score_definitions[score_id]
    return (
        score.get_score_histogram(score_id),
        {
            "small_values_desc": score_def.small_values_desc,
            "large_values_desc": score_def.large_values_desc,
        },
    )


def get_histogram_gene_score(
    resource: GenomicResource, score_id: str,
) -> tuple[Histogram, dict[str, Any]]:
    """Get histogram and extra data for a gene score."""
    if resource.get_type() != "gene_score":
        raise ValueError(f"{resource.resource_id} is not a genomic score!")
    score = build_gene_score_from_resource(resource)
    if score_id not in score.score_definitions:
        return NullHistogram(NullHistogramConfig("score id not found")), {}
    score_def = score.score_definitions[score_id]
    return (
        score.get_score_histogram(score_id),
        {
            "small_values_desc": score_def.small_values_desc,
            "large_values_desc": score_def.large_values_desc,
        },
    )


def get_histogram_not_supported(
    _resource: GenomicResource, _score: str,  # pylint: disable=unused-argument
) -> tuple[Histogram, dict[str, Any]]:
    """Return an empty histogram for unsupported resources."""
    return (NullHistogram(NullHistogramConfig("not supported")), {})


HISTOGRAM_GETTERS = {
    "allele_score": get_histogram_genomic_score,
    "position_score": get_histogram_genomic_score,
    "gene_score": get_histogram_gene_score,
}


def has_histogram(resource: GenomicResource, score: str) -> bool:
    """Check if a resource has a histogram for a score."""
    histogram_getter = HISTOGRAM_GETTERS.get(
        resource.get_type(), get_histogram_not_supported,
    )
    histogram, _details = histogram_getter(resource, score)
    return not isinstance(histogram, NullHistogram)


STARTUP_TIME = timezone.now()


def always_cache(
    *_args: list[Any], **_kwargs: dict[str, Any],
) -> datetime:
    """Function to enable a view to always be cached, due to static data."""
    return STARTUP_TIME


class SingleAnnotation(AsyncAnnotationBaseView):
    """Single annotation view.

    Async (#163): only the two long poles leave the shared ``thread_sensitive``
    thread -- the GRR build wait (awaited via ``aget_pipeline``) and
    ``pipeline.annotate(...)`` (submitted to the dedicated bounded
    ``ANNOTATE_EXECUTOR`` and awaited via ``await_build``). All ORM, auth and
    GRR-metadata access stays on the single ``thread_sensitive=True`` thread via
    ``sync_to_async`` (asgiref default), so connection-safety is preserved and
    no ``async_to_sync`` channel callback ever runs on the event loop.
    """

    throttle_classes: ClassVar = [AnnotateUserRateThrottle]
    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    def generate_annotator_help(
        self,
        annotator: Annotator,
        attribute_info: Attribute,
    ) -> str | None:
        """Generate annotator help for gene scores and genomic scores"""
        if not isinstance(
            annotator, (GeneScoreAnnotator, GenomicScoreAnnotatorBase),
        ):
            return None

        if isinstance(annotator, GenomicScoreAnnotatorBase):
            assert isinstance(annotator, GenomicScoreAnnotatorBase)
            if attribute_info.source == "allele":
                return None
            return annotator.build_attribute_help(attribute_info)

        assert isinstance(annotator, GeneScoreAnnotator)
        if attribute_info.source not in annotator.score.score_definitions:
            return None
        return annotator.score.build_score_help(attribute_info.source)

    async def post(self, request: Request) -> Response:
        """Async view for single annotation.

        The GRR build wait and ``annotate`` run off the shared thread; ORM /
        auth / GRR-metadata access stays on it via ``sync_to_async`` (#163).
        """
        if not isinstance(request.data, dict):
            return non_object_body_response(key="reason")
        if "annotatable" not in request.data:
            return Response(
                {"reason": "Annotatable not provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        annotatable = self._parse_annotatable(request.data["annotatable"])
        if isinstance(annotatable, str):
            return Response(
                {"reason": annotatable},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        if "pipeline_id" not in request.data:
            return Response(
                {"reason": "Pipeline not provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        pipeline_id = request.data["pipeline_id"]
        if not isinstance(pipeline_id, str):
            return Response(
                {"reason": "Invalid pipeline provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        # A save of the same pipeline id can close the pipeline after the
        # get and before the annotate. Get the pipeline again one time; a
        # second close in the same request answers 503.
        try:
            return await self._annotate_with_pipeline(
                request, pipeline_id, annotatable)
        except PipelineClosed:
            logger.warning(
                "pipeline %s was closed during a single-allele "
                "annotation; getting it again", pipeline_id)
        try:
            return await self._annotate_with_pipeline(
                request, pipeline_id, annotatable)
        except PipelineClosed:
            logger.warning(
                "pipeline %s was closed during a single-allele annotation "
                "on both attempts; answering 503", pipeline_id)
        return Response(
            {"reason": PIPELINE_CHANGED_DURING_ANNOTATION},
            status=views.status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    async def _annotate_with_pipeline(
        self, request: Request, pipeline_id: str, annotatable: Annotatable,
    ) -> Response:
        """Get the pipeline, check the quota, annotate and persist.

        Raises ``PipelineClosed`` when the cache closed the pipeline before
        the annotate ran. No quota use is recorded then.
        """
        # Long pole #1: await the GRR pipeline build OFF the shared thread.
        pipeline = await self.aget_pipeline(pipeline_id, request.user)

        attributes_count = sum(
            1 for annotator in pipeline.annotators
            for attr in annotator.attributes
            if not attr.internal
        )

        # ORM / auth on the single thread_sensitive thread.
        is_unlimited = getattr(request.user, "is_unlimited", False)
        quota = await sync_to_async(request.user.get_quota)()
        if (
            not is_unlimited and
            not quota.single_allele_allowed(attributes_count)
        ):
            return Response(
                {"reason": SINGLE_ALLELE_QUOTA_EXCEEDED},
                status=views.status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Long pole #2: run annotate on the dedicated bounded pool, awaited via
        # the same decoupled waiter used for builds (it awaits any Future).
        annotation: dict[str, Any] = await await_build(
            self.ANNOTATE_EXECUTOR.execute(
                self._run_annotate, pipeline=pipeline, annotatable=annotatable,
            ),
        )

        # Response building touches GRR metadata (self.grr.get_resource); the
        # AlleleQuery read/save and quota completion are ORM. Keep them on the
        # single thread_sensitive thread.
        response_data = await sync_to_async(self._build_and_persist)(
            request, pipeline, annotation, annotatable,
            attributes_count, is_unlimited=is_unlimited,
        )
        return Response(response_data)

    @staticmethod
    def _parse_annotatable(annotatable_data: Any) -> Annotatable | str:
        """Build the requested annotatable, or the reason it is refused.

        The value comes straight from an anonymous request body, so it may
        be any JSON value. Anything but an object, and any object the
        builder refuses with ``MalformedRecordError`` -- a field of the
        wrong type, a position below 1, a span ending before it begins --
        is refused as invalid. Needs no pipeline, so a bad allele is
        refused before one is built and before quota is read.

        A DAE-style ``ins(...)`` or ``del(...)`` is well-formed but converts
        only against a reference genome, which the request does not name;
        it is refused by name rather than as malformed
        (iossifovlab/gain#1680).
        """
        if not isinstance(annotatable_data, dict):
            return INVALID_ANNOTATABLE
        try:
            return build_annotatable_from_dict(
                annotatable_data, _NO_REFERENCE_GENOME,
            )
        except _ReferenceGenomeNeededError:
            return DAE_INDEL_NOT_SUPPORTED
        except MalformedRecordError:
            return INVALID_ANNOTATABLE

    @staticmethod
    def _run_annotate(
        pipeline: ThreadSafePipeline, annotatable: Annotatable,
    ) -> dict[str, Any]:
        """Annotate on the interactive-annotate worker pool (#163)."""
        return pipeline.annotate(annotatable, {})

    def _build_and_persist(  # pylint: disable=too-many-arguments
        self,
        request: Request,
        pipeline: ThreadSafePipeline,
        annotation: dict[str, Any],
        annotatable: Annotatable,
        attributes_count: int,
        *,
        is_unlimited: bool,
    ) -> dict[str, Any]:
        """Build the response payload and persist history + quota.

        Runs on the single ``thread_sensitive`` thread (GRR metadata + ORM).
        """
        annotators_data = self._build_annotators_data(pipeline, annotation)

        if (
            request.user.is_authenticated
            and isinstance(request.user, BaseUser)
        ):
            allele = str(annotatable)
            allele_query = AlleleQuery.objects.filter(
                allele=allele,
                owner=cast(User, request.user.as_owner),
            ).first()
            if allele_query is None:
                allele_query = AlleleQuery(
                    allele=allele,
                    owner=cast(User, request.user.as_owner),
                )
            else:
                allele_query.last_used = timezone.now()
            allele_query.save()

        if not is_unlimited:
            request.user.quota_single_allele_complete(attributes_count)

        return {
            "annotatable": annotatable.to_dict(),
            "annotators": annotators_data,
        }

    def _build_annotators_data(
        self, pipeline: ThreadSafePipeline, annotation: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Assemble the per-annotator response payload (touches GRR)."""
        annotators_data = []

        for annotator in pipeline.annotators:
            attributes = []
            annotator_info = annotator.get_info()
            annotator_resources = [
                {
                    "resource_id": resource.resource_id,
                    "resource_url": resource_index_url(resource),
                }
                for resource in annotator_info.resources
            ]
            details = {
                "name": annotator_info.type,
                "description": annotator_info.documentation,
                "resources": annotator_resources,
            }
            for attribute_info in annotator.attributes:
                if attribute_info.internal:
                    continue
                attributes.append(
                    self._build_attribute_description(
                        annotation, annotator,
                        attribute_info),
                )
            if len(attributes) == 0:
                continue
            annotators_data.append(
                {"details": details, "attributes": attributes},
            )
        return annotators_data

    def _build_attribute_description(
            self, result: dict[str, Any], annotator: Annotator,
            attribute_info: Attribute,
    ) -> dict[str, Any]:
        histogram_path = None
        if annotator.resource_ids:
            resource = self.grr.get_resource(
                next(iter(annotator.resource_ids)))
            if has_histogram(resource, attribute_info.source):
                histogram_path = (
                    f"histograms/{resource.resource_id}"
                    f"?score_id={attribute_info.source}"
                )
        value = result[attribute_info.name]

        annotator_help = self.generate_annotator_help(
                    annotator,
                    attribute_info,
                )

        aggregator = attribute_info.aggregator
        # The CLASS, not an accumulator: both things read off it below are
        # class-level, and an attribute carries only the aggregator's name
        # since gain#1133.
        agg_class = (
            Aggregator.resolve_class(aggregator)
            if aggregator is not None else None
        )
        agg_output_type = (
            agg_class.output_value_type if agg_class is not None else None
        )
        # Aggregation ran when the value is a list (list aggregator applied),
        # or when the aggregator declares a fixed non-list output type and a
        # non-None value was produced (e.g. mean collapsing to a float).
        aggregated = isinstance(value, list) or (
            agg_class is not None
            and agg_output_type != "list"
            and value is not None
        )
        effective_type = attribute_info.get_value_type(aggregated=aggregated)

        if (
            effective_type in ["object", "annotatable"]
            and not isinstance(value, (dict, list))
        ):
            value = str(value)
        assert attribute_info.spec is not None
        preserves_domain = (
            agg_class.preserves_domain(
                value_type=attribute_info.spec.value_type,
            )
            if agg_class is not None else True
        )
        return {
            "name": attribute_info.name,
            "description": attribute_info.description,
            "help": annotator_help,
            "source": attribute_info.source,
            "type": effective_type,
            "attribute_type": attribute_info.spec.attribute_type,
            "supports_aggregation": attribute_info.spec.supports_aggregation,
            "aggregator": str(aggregator) if aggregator is not None else None,
            "preserves_domain": preserves_domain,
            "result": {
                "value": value,
                "histogram": histogram_path,
            },
        }


class HistogramView(AnnotationBaseView):
    """View for returning histogram data."""

    @method_decorator(last_modified(always_cache))
    def get(self, request: Request, resource_id: str) -> Response:
        """Return histogram data for a resource and score ID."""
        try:
            resource = self.grr.get_resource(resource_id)
        except (FileNotFoundError, ValueError):
            return Response(status=views.status.HTTP_404_NOT_FOUND)

        score_id = request.query_params.get("score_id")
        if score_id is None:
            return Response(
                {"reason": "Score id not provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        histogram_getter = HISTOGRAM_GETTERS.get(
            resource.get_type(), get_histogram_not_supported,
        )

        histogram, extra_data = histogram_getter(
            resource, score_id,
        )
        if isinstance(histogram, NullHistogram):
            return Response(status=views.status.HTTP_404_NOT_FOUND)

        output = {
            **histogram.to_dict(),
            **extra_data,
        }

        return Response(output)


class AlleleHistory(generics.ListAPIView):
    """View for managing a user's allele annotation history."""

    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    permission_classes: ClassVar = [permissions.IsAuthenticated]
    serializer_class = AlleleSerializer

    def get_queryset(self) -> QuerySet:
        assert isinstance(self.request.user, BaseUser)
        return AlleleQuery.objects.filter(
            owner=cast(User, self.request.user.as_owner),
        ).order_by("-last_used")

    def delete(self, request: Request) -> Response:
        """Delete user allele annotation query from history"""
        query_id = request.query_params.get("id")
        if not query_id:
            return Response(
                {"reason": "Allele query ID must be provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        allele_query = AlleleQuery.objects.filter(
            id=query_id,
            owner=request.user.as_owner,
        )

        if allele_query.count() == 0:
            return Response(
                {"reason": "Allele query id not recognized!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        allele_query.delete()

        return Response(status=views.status.HTTP_204_NO_CONTENT)


def _note_max_length() -> int:
    """Return the longest note, in characters, that a row can store."""
    meta = AlleleQuery._meta  # ruff: ignore[private-member-access] -- Django documents Model._meta as its public Options API; get_field() is the only way to read the max_length of the field
    field = meta.get_field("note")
    assert isinstance(field, CharField)
    assert field.max_length is not None
    return field.max_length


class UpdateAlleleNote(views.APIView):
    """View for updating a user's note on an allele query."""

    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    permission_classes: ClassVar = [permissions.IsAuthenticated]

    def post(self, request: Request) -> Response:
        """Update the note for an allele query."""
        if not isinstance(request.data, dict):
            return non_object_body_response(key="reason")

        allele = request.data.get("allele")
        note = request.data.get("note")

        if not allele:
            return Response(
                {"reason": "Allele must be provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        if note is None:
            return Response(
                {"reason": "Note must be provided!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(note, str):
            return Response(
                {"reason": "Note must be a string!"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        max_length = _note_max_length()
        if len(note) > max_length:
            return Response(
                {"reason": (
                    f"Note is too long! The limit is {max_length} characters."
                )},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        allele_query = AlleleQuery.objects.filter(
            allele=allele,
            owner=request.user.as_owner,
        ).first()

        if allele_query is None:
            return Response(
                {"reason": "Allele not found!"},
                status=views.status.HTTP_404_NOT_FOUND,
            )

        allele_query.note = note
        allele_query.save()

        return Response(status=views.status.HTTP_200_OK)
