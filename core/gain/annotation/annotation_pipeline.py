"""Provides annotation pipeline class."""

from __future__ import annotations

import abc
import itertools
import sys
import traceback
import weakref
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import IO, Any

from gain import logging
from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import (
    AnnotationPreamble,
    AnnotatorInfo,
    Attribute,
    RawPipelineConfig,
)
from gain.annotation.value_transform_eval import compile_value_transform
from gain.genomic_resources.repository import (
    GenomicResource,
    GenomicResourceRepo,
)

logger = logging.getLogger(__name__)

_AnnotationDependencyGraph = dict[
    AnnotatorInfo, list[tuple[AnnotatorInfo, Attribute]],
]


def _build_dependency_graph(
    pipeline: AnnotationPipeline,
) -> _AnnotationDependencyGraph:
    """Make dependency graph for an annotation pipeline."""
    graph: _AnnotationDependencyGraph = {}
    for annotator in pipeline.annotators:
        annotator_info = annotator.get_info()
        graph[annotator_info] = _get_dependencies_for(annotator, pipeline)
    return graph


def _get_dependencies_for(
    annotator: Annotator,
    pipeline: AnnotationPipeline,
) -> list[tuple[AnnotatorInfo, Attribute]]:
    """Get all dependencies for a given annotator."""
    result: list[tuple[AnnotatorInfo, Attribute]] = []
    used_attrs = annotator.used_context_attributes
    for attr in used_attrs:
        attr_info = pipeline.get_attribute_info(attr)
        assert attr_info is not None
        upstream_annotator = \
            pipeline.get_annotator_by_attribute_info(attr_info)
        assert upstream_annotator is not None
        result.append((upstream_annotator.get_info(), attr_info))
        if upstream_annotator.used_context_attributes:
            result.extend(_get_dependencies_for(upstream_annotator, pipeline))
    return result


def _get_rerun_annotators_with_triggers(
    pipeline: AnnotationPipeline,
    annotators_new: Iterable[AnnotatorInfo],
) -> dict[AnnotatorInfo, tuple[AnnotatorInfo, Attribute]]:
    """Map each rerun annotator to the new annotator that triggered it.

    An annotator is forced to rerun either because it consumes a new
    upstream attribute, or because it produces an internal attribute that a
    new (or rerun) downstream annotator depends on. The value is the *new*
    annotator at the root of the trigger together with the specific
    attribute that the dependent actually consumed.
    """
    annotators_new = list(annotators_new)
    result: dict[AnnotatorInfo, tuple[AnnotatorInfo, Attribute]] = {}

    dependency_graph = _build_dependency_graph(pipeline)

    for dependent, dependencies in dependency_graph.items():
        if dependent in annotators_new:
            for dependency, dep_attr in dependencies:
                if dep_attr.internal:
                    result.setdefault(dependency, (dependent, dep_attr))
        else:
            for dependency, dep_attr in dependencies:
                if dependency in annotators_new:
                    result.setdefault(dependent, (dependency, dep_attr))
                    break

    return result


def _get_rerun_annotators(
    pipeline: AnnotationPipeline,
    annotators_new: Iterable[AnnotatorInfo],
) -> set[AnnotatorInfo]:
    """Get all annotators that must be re-run for reannotation."""
    return set(
        _get_rerun_annotators_with_triggers(pipeline, annotators_new))


def _get_deleted_attributes(
    pipeline_current: AnnotationPipeline,
    pipeline_previous: AnnotationPipeline,
    *,
    full_reannotation: bool = False,
) -> list[str]:
    """Get a list of attributes that are deleted in the new annotation."""
    infos_new = pipeline_current.get_info()

    if full_reannotation is True:
        return [
            attr.name
            for annotator in pipeline_previous.annotators
            for attr in annotator.attributes
        ]

    result: list[str] = []
    for annotator in pipeline_previous.annotators:
        if annotator.get_info() not in infos_new:
            result.extend(
                attr.name for attr in annotator.attributes
                if not attr.internal
            )
    return result


FULL_REANNOTATION_REASON = "forced by --full-reannotation"


@dataclass
class PlanEntry:
    """A single attribute entry in a reannotation/annotation plan."""

    name: str
    internal: bool
    annotator_id: str
    reason: str | None = None


@dataclass
class ReannotationPlan:
    """Structured description of how a reannotation reuses/recomputes data.

    Each bucket is a list of :class:`PlanEntry`:

    - ``copied``: attributes reused unchanged from the input;
    - ``added``: attributes of annotators new to the pipeline;
    - ``computed``: attributes of unchanged annotators forced to recompute
      (``reason`` records the triggering dependency);
    - ``deleted``: attributes present in the previous pipeline but no longer
      produced.
    """

    copied: list[PlanEntry] = field(default_factory=list)
    added: list[PlanEntry] = field(default_factory=list)
    computed: list[PlanEntry] = field(default_factory=list)
    deleted: list[PlanEntry] = field(default_factory=list)


def _attr_label(entry: PlanEntry) -> str:
    return f"{entry.name} (internal)" if entry.internal else entry.name


def _format_plan_line(
    label: str, entries: list[PlanEntry], *, with_reason: bool = False,
) -> str:
    names = ", ".join(_attr_label(entry) for entry in entries)
    suffix = ""
    if entries:
        annotator_ids = {entry.annotator_id for entry in entries}
        if with_reason and len(annotator_ids) == 1:
            annotator_id = next(iter(annotator_ids))
            reason = entries[0].reason
            inner = annotator_id
            if reason:
                inner = f"{annotator_id} <- {reason}" \
                    if "depends on" in (reason or "") else \
                    f"{annotator_id} {reason}"
            suffix = f"   [{inner}]"
        elif with_reason:
            suffix = "   " + " ".join(
                f"[{entry.annotator_id}"
                + (f" {entry.reason}]" if entry.reason else "]")
                for entry in entries
            )
    count = len(entries)
    body = f": {names}" if names else ":"
    return f"  {label:<8} ({count}){body}{suffix}"


def _render_plan(
    plan: ReannotationPlan,
    header: str,
) -> str:
    lines = [
        header,
        _format_plan_line("COPIED", plan.copied),
        _format_plan_line("ADDED", plan.added, with_reason=True),
        _format_plan_line("COMPUTED", plan.computed, with_reason=True),
        _format_plan_line("DELETED", plan.deleted),
    ]
    return "\n".join(lines)


def format_annotation_plan(
    pipeline: AnnotationPipeline,
) -> str:
    """Render a plain annotation pipeline as an all-ADDED plan."""
    plan = ReannotationPlan(
        added=[
            PlanEntry(
                name=attr.name,
                internal=bool(attr.internal),
                annotator_id=annotator.get_info().annotator_id,
            )
            for annotator in pipeline.annotators
            for attr in annotator.attributes
        ],
    )
    return _render_plan(plan, "Annotation plan:")


def print_annotation_plan(
    pipeline: AnnotationPipeline,
    file: IO[str] | None = None,
) -> None:
    """Print a plain annotation pipeline plan."""
    print(format_annotation_plan(pipeline), file=file or sys.stderr)


@dataclass
class AttributeSpec:
    """Describes a single attribute an annotator can produce.

    ``folded_value_type`` is the type of one value that an aggregator
    folds, when it differs from ``value_type``: a gene score attribute is
    an ``object`` (one score per gene), and its scores are ``float``.  An
    aggregator that declares no output type of its own answers this type.
    ``None`` means the folded values have the type ``value_type`` names.
    """

    source: str
    value_type: str
    description: str
    is_default: bool = True
    internal_default: bool = False
    supports_aggregation: bool = True
    attribute_type: str = "attribute"
    folded_value_type: str | None = None

    def __post_init__(self) -> None:
        if self.attribute_type == "annotatable":
            self.supports_aggregation = False

    def as_dict(self) -> dict[str, Any]:
        """Serialize to a response dict."""
        return {
            "source": self.source,
            "type": self.value_type,
            "description": self.description,
            "default": self.is_default,
            "internal": self.internal_default,
            "attribute_type": self.attribute_type,
            "supports_aggregation": self.supports_aggregation,
        }


class Annotator(abc.ABC):
    """An annotator produces a set of attributes for a given annotatable.

    The pipeline drives the lifecycle: :meth:`open` before the first
    :meth:`annotate`, :meth:`close` once at the end.  An annotator may
    assume it is open when asked to annotate, and does not open itself
    on demand.  Implementations extend
    :class:`~gain.annotation.annotator_base.AnnotatorBase`, which
    handles configuration and the ``None`` annotatable, rather than
    this class directly.
    """

    BASE_DOC_URL = "https://iossifovlab.com/gaindocs/annotation_infrastructure.html"

    def __init__(self, pipeline: AnnotationPipeline | None,
                 info: AnnotatorInfo):
        self.pipeline = pipeline
        self._info = info
        self._is_open = False

    @property
    def pipeline(self) -> AnnotationPipeline | None:
        """The pipeline of this annotator, or ``None``.

        The annotator holds its pipeline by weak reference, so this is
        ``None`` for an annotator outside a pipeline and also after the
        program drops the pipeline.
        """
        if self._pipeline_ref is None:
            return None
        return self._pipeline_ref()

    @pipeline.setter
    def pipeline(self, pipeline: AnnotationPipeline | None) -> None:
        # A strong reference makes a cycle with the pipeline's annotators.
        # The cycle keeps the gene models and chains of a dropped pipeline
        # in memory until a garbage collection (ADR 0036).
        self._pipeline_ref = None if pipeline is None \
            else weakref.ref(pipeline)

    def __getstate__(self) -> dict[str, Any]:
        # A weak reference does not pickle, and a deep copy shares it. The
        # state holds the pipeline itself, so a copied pipeline gets
        # annotators that point at the copy.
        state = self.__dict__.copy()
        del state["_pipeline_ref"]
        state["pipeline"] = self.pipeline
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        state = state.copy()
        self.pipeline = state.pop("pipeline")
        self.__dict__.update(state)

    def get_info(self) -> AnnotatorInfo:
        """The annotator info this annotator was built from.

        An :class:`~gain.annotation.annotation_config.AnnotatorInfo`: its
        type, id, configured attributes, parameters and resources.
        """
        return self._info

    @abc.abstractmethod
    def annotate(
        self, annotatable: Annotatable | None, context: dict[str, Any],
    ) -> dict[str, Any]:
        """Produce this annotator's attributes for one annotatable.

        Returns a mapping from attribute *name* (not source) to value,
        with every attribute in :attr:`attributes` present.
        ``annotatable`` is ``None`` when the input row has none -- an
        unparsable variant, a liftover that found nothing -- and the
        answer is then every attribute set to ``None``, never an
        exception.  ``context`` holds the attributes of the annotators
        before this one: read what :attr:`used_context_attributes`
        declares and do not write to it -- the pipeline merges the
        returned mapping into it.  May assume :meth:`open` has run.
        An annotator that only works in batches raises
        ``NotImplementedError`` here and overrides :meth:`batch_annotate`.
        """

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,  # ruff: ignore[unused-method-argument]
    ) -> Iterable[dict[str, Any]]:
        """Annotate many annotatables: one result per input, in order.

        The default calls :meth:`annotate` once per pair, lazily, and is
        correct for every annotator.  Override it only when the backend
        has a genuinely batched path -- an external tool run once over a
        file, say -- and keep the same contract: exactly one result per
        annotatable, in input order; the empty result for a ``None``
        annotatable; ``contexts`` read, not written.  ``batch_work_dir``
        is a scratch directory the caller may offer, ``None`` when it
        does not; the default ignores it.
        """
        return itertools.starmap(
            self.annotate, zip(annotatables, contexts, strict=True),
        )

    def close(self) -> None:
        """Release what :meth:`open` acquired and mark the annotator closed.

        Safe on an annotator never opened, and safe twice; overrides
        keep it so and call the base.  The pipeline calls it once per
        annotator and logs, rather than propagates, what it raises.
        """
        self._is_open = False

    def open(self) -> Annotator:
        """Acquire resources and mark the annotator open; returns ``self``.

        The base only flips the flag.  Overrides open the resources
        they query, call the base and return ``self``.  Opening an
        already-open annotator must be harmless.
        """
        self._is_open = True
        return self

    def is_open(self) -> bool:
        """Whether :meth:`open` has run and :meth:`close` has not since."""
        return self._is_open

    @property
    def resources(self) -> list[GenomicResource]:
        """The genomic resources this annotator was configured with."""
        return self._info.resources

    @property
    def resource_ids(self) -> set[str]:
        """The ids of :attr:`resources`, as a set."""
        return {resource.get_id() for resource in self._info.resources}

    @property
    @abc.abstractmethod
    def attributes(self) -> list[Attribute]:
        """The attributes this annotator produces, in output order.

        Configured attributes: names, sources, aggregators and
        parameters already resolved against :meth:`get_attribute_specs`.
        """

    @property
    def used_context_attributes(self) -> tuple[str, ...]:
        """Names of upstream attributes this annotator reads from ``context``.

        Empty by default.  An annotator that reads an attribute another
        annotator produced -- a gene list, say -- names it here: the
        pipeline builds its dependency graph from this tuple, and a
        reannotation reruns this annotator when a named attribute's
        producer changes.  Every name must be an attribute of an
        earlier annotator in the same pipeline.
        """
        return ()

    @abc.abstractmethod
    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        """Every attribute this annotator *can* produce, keyed by source.

        The catalogue the configuration is checked against: a
        configured attribute whose source is not a key here is refused.
        Independent of the configuration and of :meth:`open`.
        :class:`~gain.annotation.annotator_base.AnnotatorBase` calls it
        from its constructor, so it may
        use only what the subclass set before delegating there.
        """


class AnnotationPipeline:
    """Provides annotation pipeline abstraction."""

    def __init__(self, repository: GenomicResourceRepo):
        self.repository: GenomicResourceRepo = repository
        self.annotators: list[Annotator] = []
        self.preamble: AnnotationPreamble | None = None
        self.raw: RawPipelineConfig = []
        self._is_open = False

    def get_info(self) -> list[AnnotatorInfo]:
        """The annotator info of every annotator, in pipeline order.

        One :class:`~gain.annotation.annotation_config.AnnotatorInfo` per
        annotator, as each was built from.
        """
        return [annotator.get_info() for annotator in self.annotators]

    def get_attributes(self) -> list[Attribute]:
        """Every attribute every annotator produces, in pipeline order."""
        return [attribute_info for annotator in self.annotators for
                attribute_info in annotator.attributes]

    def get_attribute_info(
            self, attribute_name: str) -> Attribute | None:
        """The attribute named ``attribute_name``, or ``None``.

        The first match in pipeline order, so a later annotator that
        reuses a name is shadowed here.
        """
        for annotator in self.annotators:
            for attribute_info in annotator.attributes:
                if attribute_info.name == attribute_name:
                    return attribute_info
        return None

    def resolve_attribute_parameter(
        self, info: AnnotatorInfo, parameter: str, *,
        expected_attribute_type: str,
    ) -> str:
        """Resolve ``info``'s ``parameter`` to the name of one of my attributes.

        The parameter names an upstream attribute the annotator reads.
        Refused, as a ``ValueError``, when ``info`` has no such
        parameter, when no annotator in the pipeline produces an
        attribute of that name, or when the attribute's
        :attr:`AttributeSpec.attribute_type` is not
        ``expected_attribute_type``.

        One implementation rather than one per caller because the copies
        it replaces had drifted apart -- a typo fixed twice (gain#1170), a
        misspelling fixed in one copy and left in the other (gain#1280),
        and the listing of available attributes in the refusal present in
        one copy and absent from the others (gain#1490).
        """
        attribute_name: str | None = info.parameters.get(parameter)
        if attribute_name is None:
            raise ValueError(
                f"The {info} must have an '{parameter}' parameter")
        attribute = self.get_attribute_info(attribute_name)
        if attribute is None:
            available_attributes = ",".join([
                f"'{att.name}' [{att.spec.attribute_type if att.spec else '?'}]"
                for att in self.get_attributes()
            ])
            raise ValueError(
                f"The attribute '{attribute_name}' has not been defined "
                "before its use. The available attributes are: "
                f"{available_attributes}")
        if attribute.spec is None \
                or attribute.spec.attribute_type != expected_attribute_type:
            raise ValueError(
                f"The attribute '{attribute_name}' is expected to be of "
                f"type {expected_attribute_type}.")
        return attribute_name

    def get_resource_ids(self) -> set[str]:
        """The ids of every resource any annotator uses, as one set."""
        return {r_id for annotator in self.annotators
                for r_id in annotator.resource_ids}

    def get_annotator_by_attribute_info(
        self, attribute_info: Attribute,
    ) -> Annotator | None:
        """The annotator producing ``attribute_info``, or ``None``.

        Matched by attribute equality, so pass an attribute obtained
        from this pipeline -- :meth:`get_attribute_info`'s answer, say.
        """
        for annotator in self.annotators:
            if attribute_info in annotator.attributes:
                return annotator
        return None

    def add_annotator(self, annotator: Annotator) -> None:
        """Append an annotator; it runs after every annotator already added.

        Adding to an open pipeline does not open the annotator: the
        pipeline opens its annotators only in :meth:`open`.
        """
        assert isinstance(annotator, Annotator)
        self.annotators.append(annotator)

    def annotate(
        self, annotatable: Annotatable | None,
        context: dict | None = None,
    ) -> dict:
        """Apply all annotators to an annotatable."""
        if not self._is_open:
            self.open()

        if context is None:
            context = {}

        for annotator in self.annotators:
            attributes = annotator.annotate(annotatable, context)
            context.update(attributes)

        return context

    def get_attributes_by_type(
        self, attribute_type: str,
    ) -> list[Attribute]:
        """The attributes of one ``attribute_type``, in pipeline order.

        Attributes without a spec are skipped.
        """
        return [
            attribute_info for attribute_info in self.get_attributes()
            if attribute_info.spec is not None
            and attribute_info.spec.attribute_type == attribute_type
        ]

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],
        contexts: list[dict] | None = None,
        batch_work_dir: str | None = None,
    ) -> list[dict]:
        """Apply all annotators to a list of annotatables."""
        if not self._is_open:
            self.open()

        if contexts is None:
            contexts = [{} for _ in annotatables]

        for annotator in self.annotators:
            attributes_list = annotator.batch_annotate(
                annotatables, contexts,
                batch_work_dir=batch_work_dir,
            )
            for context, attributes in zip(
                contexts, attributes_list, strict=True,
            ):
                context.update(attributes)

        return contexts

    def open(self) -> AnnotationPipeline:
        """Open all annotators in the pipeline and mark it as open."""
        if self._is_open:
            logger.warning("annotation pipeline is already open")
            return self

        assert not self._is_open

        for annotator in self.annotators:
            annotator.open()

        self._is_open = True
        return self

    def close(self) -> None:
        """Close the annotation pipeline."""
        logger.info("closing annotation pipeline")
        for annotator in self.annotators:
            try:
                annotator.close()
            except Exception:  # pylint: disable=broad-except
                logger.exception(
                    "exception while closing annotator %s",
                    annotator.get_info())
        self._is_open = False

    def print(self) -> None:
        """Print the annotation pipeline."""
        print("NEW ATTRIBUTES -")
        for anno in self.annotators:
            for attr in anno.attributes:
                print("    +", attr.name)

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
                exc_type, exc_value, traceback.format_tb(exc_tb))
        self.close()
        return exc_type is None


class ReannotationPipeline(AnnotationPipeline):
    """Provides functionality for reannotation."""

    def __init__(
        self,
        pipeline_new: AnnotationPipeline,
        pipeline_previous: AnnotationPipeline,
        *,
        full_reannotation: bool = False,
    ):
        super().__init__(pipeline_new.repository)

        self.pipeline_new = pipeline_new
        self.pipeline_previous = pipeline_previous
        self.full_reannotation = full_reannotation

        self.annotators: list[Annotator] = []

        self.infos_new: set[AnnotatorInfo] = set()
        self.infos_rerun: set[AnnotatorInfo] = set()
        self.rerun_triggers: \
            dict[AnnotatorInfo, tuple[AnnotatorInfo, Attribute]] = {}

        if full_reannotation:
            # Recompute everything, reuse nothing: every new-pipeline
            # annotator must run, otherwise its attribute is marked
            # deleted (see ``_get_deleted_attributes``) but never
            # recomputed, leaving a stale/not-recomputed value (#108).
            self.annotators = list(pipeline_new.annotators)
        else:
            infos_current = pipeline_new.get_info()
            infos_previous = pipeline_previous.get_info()

            self.infos_new = {
                i for i in infos_current
                if i not in infos_previous
            }

            self.rerun_triggers = _get_rerun_annotators_with_triggers(
                pipeline_new, self.infos_new)
            self.infos_rerun = set(self.rerun_triggers)

            for annotator in pipeline_new.annotators:
                info = annotator.get_info()
                if info in self.infos_new or info in self.infos_rerun:
                    self.annotators.append(annotator)

        self.deleted_attributes = _get_deleted_attributes(
            pipeline_new, pipeline_previous,
            full_reannotation=full_reannotation)

        self.plan = self._build_plan()

    def get_attributes(self) -> list[Attribute]:
        return self.pipeline_new.get_attributes()

    @staticmethod
    def _trigger_description(consumed: Attribute) -> str:
        """Human-readable name of the attribute that forced a rerun.

        Names the specific new attribute the dependent actually consumed.
        """
        return f"depends on new {consumed.name}"

    def _build_plan(self) -> ReannotationPlan:
        plan = ReannotationPlan()

        # DELETED: derive the producing annotator from the previous pipeline.
        # Internal attributes appear here only under full reannotation; the
        # incremental path filters them out. This asymmetry is intentional
        # and mirrors ``_get_deleted_attributes``.
        deleted_set = set(self.deleted_attributes)
        for annotator in self.pipeline_previous.annotators:
            annotator_id = annotator.get_info().annotator_id
            for attr in annotator.attributes:
                if attr.name in deleted_set:
                    plan.deleted.append(PlanEntry(
                        name=attr.name,
                        internal=bool(attr.internal),
                        annotator_id=annotator_id,
                    ))

        for annotator in self.pipeline_new.annotators:
            info = annotator.get_info()
            annotator_id = info.annotator_id
            for attr in annotator.attributes:
                name = attr.name
                internal = bool(attr.internal)
                if self.full_reannotation:
                    plan.computed.append(PlanEntry(
                        name, internal, annotator_id,
                        reason=FULL_REANNOTATION_REASON))
                elif info in self.infos_new:
                    plan.added.append(PlanEntry(
                        name, internal, annotator_id))
                elif info in self.infos_rerun:
                    _, consumed = self.rerun_triggers[info]
                    plan.computed.append(PlanEntry(
                        name, internal, annotator_id,
                        reason=self._trigger_description(consumed)))
                else:
                    plan.copied.append(PlanEntry(
                        name, internal, annotator_id))

        return plan

    def format_plan(self, reference: str | None = None) -> str:
        """Render the reannotation plan as human-readable text."""
        prefix = "Reannotation plan"
        if self.full_reannotation:
            prefix += " [full reannotation]"
        if reference is not None:
            prefix += f" (vs {reference})"
        header = f"{prefix}:"
        return _render_plan(self.plan, header)

    def print_plan(
        self,
        reference: str | None = None,
        file: IO[str] | None = None,
    ) -> None:
        """Print the reannotation plan."""
        print(self.format_plan(reference), file=file or sys.stderr)


# Each concrete decorator implements annotate().
class AnnotatorDecorator(Annotator):  # pylint: disable=abstract-method
    """Defines annotator decorator base class."""

    def __init__(self, child: Annotator):
        super().__init__(child.pipeline, child.get_info())
        self.child = child

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return self.child.get_attribute_specs()

    @property
    def attributes(self) -> list[Attribute]:
        return self.child.attributes

    def close(self) -> None:
        self.child.close()

    def open(self) -> Annotator:
        return self.child.open()

    def is_open(self) -> bool:
        return self.child.is_open()

    @property
    def used_context_attributes(self) -> tuple[str, ...]:
        return self.child.used_context_attributes

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,
    ) -> Iterable[dict[str, Any]]:
        """Hand the whole batch to the child in one call."""
        return self.child.batch_annotate(
            annotatables, contexts, batch_work_dir=batch_work_dir)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.child, name)


class InputAnnotableAnnotatorDecorator(AnnotatorDecorator):
    """Defines annotator decorator to use input annotatable if defined."""

    @staticmethod
    def decorate(child: Annotator) -> Annotator:
        if "input_annotatable" in child.get_info().parameters:
            return InputAnnotableAnnotatorDecorator(child)
        return child

    def __init__(self, child: Annotator):
        super().__init__(child)

        if not self.pipeline:
            raise ValueError(
                "InputAnnotableAnnotatorDecorator can only work "
                "within a pipeline")
        self.input_annotatable_name = self.pipeline.resolve_attribute_parameter(
            self._info, "input_annotatable",
            expected_attribute_type="annotatable")
        self.child._info.documentation += (  # ruff: ignore[private-member-access]
            f"\n* **input_annotatable**: `{self.input_annotatable_name}`"
        )

    @property
    def used_context_attributes(self) -> tuple[str, ...]:
        return (*self.child.used_context_attributes,
                self.input_annotatable_name)

    def annotate(
        self, annotatable: Annotatable | None,  # ruff: ignore[unused-method-argument]
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return self.child.annotate(self._input_annotatable(context), context)

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],  # ruff: ignore[unused-method-argument]
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,
    ) -> Iterable[dict[str, Any]]:
        """Hand the child the input annotatables of the whole batch."""
        return self.child.batch_annotate(
            [self._input_annotatable(context) for context in contexts],
            contexts, batch_work_dir=batch_work_dir)

    def _input_annotatable(
        self, context: dict[str, Any],
    ) -> Annotatable | None:
        input_annotatable = context[self.input_annotatable_name]
        if input_annotatable is None or \
           isinstance(input_annotatable, Annotatable):
            return input_annotatable
        raise ValueError(
            f"The object with a key {input_annotatable} in the "
            f"annotation context {context} is not an Annotatable.",
        )


class ValueTransformAnnotatorDecorator(AnnotatorDecorator):
    """Define value transformer annotator decorator."""

    @staticmethod
    def decorate(child: Annotator) -> Annotator:
        """Apply value transform decorator to an annotator."""
        value_transformers: dict[str, Callable[[Any], Any]] = {}
        for attr in child.attributes:
            if "value_transform" in attr.parameters:
                transform_str = attr.parameters["value_transform"]
                value_transformers[attr.name] = compile_value_transform(
                    transform_str)
                # pylint: disable=protected-access
                attr._documentation = (  # ruff: ignore[private-member-access]
                    f"{attr.documentation}\n\n"
                    f"**value_transform:** {transform_str}"
                )
        if value_transformers:
            return ValueTransformAnnotatorDecorator(child, value_transformers)
        return child

    def __init__(self, child: Annotator,
                 value_transformers: dict[str, Callable[[Any], Any]]):
        super().__init__(child)
        self.value_transformers = value_transformers

    def annotate(
        self, annotatable: Annotatable | None, context: dict[str, Any],
    ) -> dict[str, Any]:
        return self._transform(self.child.annotate(annotatable, context))

    def batch_annotate(
        self, annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,
    ) -> Iterable[dict[str, Any]]:
        """Transform each result of one batch call to the child."""
        return map(self._transform, self.child.batch_annotate(
            annotatables, contexts, batch_work_dir=batch_work_dir))

    def _transform(self, result: dict[str, Any]) -> dict[str, Any]:
        return {k: (self.value_transformers[k](v)
                    if k in self.value_transformers else v)
                for k, v in result.items()}
