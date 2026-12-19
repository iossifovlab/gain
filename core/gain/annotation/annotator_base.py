"""Provides base class for annotators."""
from __future__ import annotations

import abc
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import (
    AnnotatorInfo,
    Attribute,
    AttributeConfig,
    ParamsUsageMonitor,
)
from gain.annotation.annotation_pipeline import (
    AnnotationPipeline,
    Annotator,
    AttributeSpec,
)
from gain.genomic_resources.aggregators import validate_aggregator
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.resource_types import reject_retired_resource


# A real ``dict`` subclass, not a ``UserDict``: ``annotate`` promises
# ``dict[str, Any]`` to the pipeline and hands this back as-is, so it has
# to BE a dict to travel that contract.  What is added is the type itself
# -- there is no behaviour here to get wrong, which is the hazard the rule
# guards against.
class AnnotatedValues(dict[str, Any]):  # ruff: ignore[subclass-builtin]
    """The finished answer of a ``_do_annotate``, keyed by ATTRIBUTE NAME.

    The seam's one shape (gain#1130, gain#1134).  The keys are attribute
    names rather than sources because a source exposed twice with two
    aggregators has two different finished values, which a source-keyed
    mapping has nowhere to put.  Nothing checks the type at run time; it
    is a contract stated on ``_do_annotate``'s signature and held by the
    type checker.

    **Read the names when you ANSWER, never in ``__init__``.**  The one
    statement of the rule every annotator building one of these has to
    follow, kept here rather than in each of them.  A pipeline that
    allows repeated attributes renames every attribute whose name
    collides, the first one included, to ``<name>_<annotator_id>`` --
    ``annotation_factory.resolve_repeated_attributes`` -- and it does so
    AFTER every annotator has been constructed.  So an annotator that
    captured ``attr.name`` while building its queries would key its
    answers by names the pipeline has since moved away from, and the
    attributes it renamed would come back empty.  Whatever a query list
    caches, it must not cache names; ``self._attributes`` is walked again
    at annotate time and the names read off it then.
    """


def fold_own_values(
    attributes: Sequence[Attribute], values: Mapping[str, Any],
) -> AnnotatedValues:
    """Answer an annotator's OWN values by attribute, each one folded.

    For the annotators whose values are their own rather than a score's
    record stream -- a gene list, a set intersection, one entry per
    prediction request -- so there is no folding read to move the
    reduction into.  Each attribute takes its source's value, reduced by
    the aggregator it names
    (:meth:`~gain.annotation.annotation_config.Attribute.fold`), under the
    attribute's NAME.

    Only a ``list`` is folded.  A scalar, a ``None``, an absent source
    pass through, as does any attribute naming no aggregator: an
    aggregator says how to reduce MANY values and there is nothing to
    reduce.  That is what the base's own fold did before gain#1133
    retired it.

    This is a function rather than a method for the reason gain#1133
    exists: the BASE does not aggregate; an annotator that reduces calls
    this itself before it answers.
    """
    result = AnnotatedValues()
    for attr in attributes:
        value = values.get(attr.source)
        if attr.aggregator is not None and isinstance(value, list):
            value = attr.fold(value)
        result[attr.name] = value
    return result


# Not every subclass defers resource I/O to open(): the gene score and
# gene set annotators read resource files while they are built. A cache
# or download argument must count those build-time reads too.
# Subclassed outside core too: spliceai_annotator, vep_annotator,
# demo_annotator and docs/source/files/adapter.py. Grep the whole repo
# before changing a hook; each plugin runs its own mypy in CI.
class AnnotatorBase(Annotator):
    """Base implementation of the `Annotator` class.

    The class every in-tree annotator extends.  Its constructor checks
    the configured attributes against
    :meth:`~gain.annotation.annotation_pipeline.Annotator.get_attribute_specs`,
    resolves each one's name, aggregator and parameters (consulting
    :meth:`get_attribute_defaults`), and requires a ``work_dir``
    parameter.  A subclass implements ``get_attribute_specs`` and
    :meth:`_do_annotate`; overrides :meth:`_do_batch_annotate` when it
    has a batched path; and overrides :meth:`get_attribute_defaults`,
    :meth:`open` and
    :meth:`~gain.annotation.annotation_pipeline.Annotator.close` when it
    has defaults or resources.  :meth:`annotate` and
    :meth:`batch_annotate` are left alone, except by a batch-only
    annotator, which makes :meth:`annotate` refuse.
    """

    #: The resource types this annotator's ``resource_id`` may name.
    #:
    #: An annotator that consumes a typed genomic resource states them
    #: here, and resolves its resource through :meth:`resolve_resource`.
    #: Before gain#1329 the same fact was written once per annotator in
    #: whatever shape that annotator happened to use -- a literal at a
    #: call site, a constant, or nothing at all with the check left to
    #: whichever constructor met the resource first -- and the refusal a
    #: reader got for the wrong resource type differed accordingly.
    #:
    #: This is the ANNOTATOR's copy, not the only one: the wildcard
    #: expansion in ``annotation_config`` keys the same fact on annotator
    #: NAME rather than class (gain#1266), and the web editor states it
    #: again per configuration field.  What is gone is the five different
    #: shapes it took inside the annotators.  The wildcard map stays a
    #: separate statement on purpose -- whether a name expands a wildcard
    #: is the annotation layer's policy, not a property of the annotator
    #: (``docs/adr/0029-wildcard-expandability-is-parser-policy.md``,
    #: gain#1334) -- and a test pins the two against each other.
    #:
    #: **The first element is the preferred spelling.**  A tuple rather
    #: than a set for that reason, as
    #: :data:`~gain.genomic_resources.resource_types.FRAGMENT_SCORE_TYPES`
    #: is one: the order is rendered into the refusal, and
    #: ``AnnotationConfigParser.WILDCARD_RESOURCE_TYPES`` is pinned
    #: against element zero rather than against membership (why, in ADR
    #: 0029).  So an annotator that comes to accept a further spelling
    #: APPENDS it.
    #:
    #: Two annotators accept two spellings; each warns from the
    #: constructor that opens the resource, which still runs after this
    #: check passes the spelling through.
    #:
    #: Empty means the annotator does not constrain its resource type --
    #: the default, because most annotators (``effect_annotator``,
    #: ``liftover_annotator``, ``chrom_mapping``, ...) have no single
    #: typed resource to constrain.  Those never call
    #: :meth:`resolve_resource`, which refuses an empty declaration
    #: rather than rejecting every type in turn.
    ACCEPTED_RESOURCE_TYPES: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def resolve_resource(
        cls, pipeline: AnnotationPipeline, info: AnnotatorInfo,
    ) -> GenomicResource:
        """Resolve this annotator's ``resource_id`` to a resource it takes.

        A classmethod because two of the five callers -- the gene-score
        and gene-set builders -- resolve the resource to hand to a
        constructor that has not run yet; the other three call it as
        ``self.resolve_resource(...)`` from ``__init__``.

        Lives on :class:`AnnotatorBase` rather than on the genomic SCORE
        base the free function it replaces used to sit beside: two of
        those callers are not score annotators, and importing the score
        machinery to reach a type check would be the wrong dependency.
        """
        if not cls.ACCEPTED_RESOURCE_TYPES:
            # The annotator's mistake, not the config's, so it is not
            # phrased as one: an empty declaration would otherwise sail
            # into the membership test below and refuse every resource in
            # the world for naming a type absent from an empty list.
            raise ValueError(
                f"{cls.__name__} resolves a 'resource_id' but declares no "
                f"ACCEPTED_RESOURCE_TYPES; an annotator that consumes a "
                f"typed resource must state the types it accepts.")
        # Blank counts as absent, not as the name of a resource: resolving
        # "" reaches the repository and raises FileNotFoundError -- a
        # different exception CLASS from every other configuration fault
        # here, and a message naming a resource nobody wrote.
        resource_id = info.parameters.get("resource_id")
        if not resource_id:
            raise ValueError(
                f"The {info} needs a 'resource_id' parameter naming the "
                f"resource the annotator reads.")
        resource = pipeline.repository.get_resource(resource_id)
        # Before the membership test: a retired spelling is a type GAIn
        # used to accept, and the generic message below would only say the
        # annotator wants something else -- true, and no help to someone
        # holding a resource that worked last release (gain#920).
        reject_retired_resource(resource)
        if resource.get_type() not in cls.ACCEPTED_RESOURCE_TYPES:
            accepted_text = ", ".join(
                f"'{resource_type}'"
                for resource_type in cls.ACCEPTED_RESOURCE_TYPES)
            raise ValueError(
                f"The {info} requires 'resource_id' to point to a "
                f"resource of type {accepted_text}; "
                f"resource of type <{resource.get_type()}> found.")
        return resource

    @staticmethod
    def resolve_input_gene_list(
        pipeline: AnnotationPipeline, info: AnnotatorInfo,
    ) -> str:
        """Resolve this annotator's ``input_gene_list`` to an attribute name.

        The name of an upstream attribute holding the genes the annotator
        reads, checked to exist in ``pipeline`` and to be marked
        ``gene_list`` -- the attribute type every gene list the effect
        annotators produce carries, and the one the web editor offers for
        this parameter.  A bare ``object`` attribute is not enough:
        ``object`` is what any structured attribute is stored as.

        Beside :meth:`resolve_resource` for the same reason it is a
        method here at all: its two callers, the gene-score and gene-set
        builders, resolve the name to hand to a constructor that has not
        run yet.  The lookup itself is
        :meth:`AnnotationPipeline.resolve_attribute_parameter`, shared
        with the ``input_annotatable`` decorator -- see there for why.
        """
        return pipeline.resolve_attribute_parameter(
            info, "input_gene_list", expected_attribute_type="gene_list")

    def __init__(
        self, pipeline: AnnotationPipeline | None,
        info: AnnotatorInfo,
    ):
        self.attribute_specs: dict[str, AttributeSpec] = \
            _checked_attribute_specs(self.get_attribute_specs(), info)

        if not info.attributes:
            _add_default_attributes(
                info, self.attribute_specs, self.get_attribute_defaults)

        self._attributes: list[Attribute] = []
        for attr_config in info.attributes:
            self._attributes.append(_build_attribute(
                attr_config, info, self.attribute_specs,
                self.get_attribute_defaults, self._aggregator_value_type))

        self.work_dir: Path = _work_dir(info)
        super().__init__(pipeline, info)

    @property
    def attributes(self) -> list[Attribute]:
        """The configured attributes, in configuration order.

        With no attributes configured, every spec marked ``is_default``
        stands in, under its source name.
        """
        return self._attributes

    def _aggregator_value_type(self, attr: Attribute) -> str | None:
        return attr.spec.value_type if attr.spec else None

    def get_attribute_defaults(
        self, spec: AttributeSpec,  # ruff: ignore[unused-method-argument]
    ) -> dict[str, Any]:
        """Defaults for ``spec``: an ``aggregator`` and parameters.

        Empty by default.  The constructor consults it for every
        attribute: the ``aggregator`` key becomes the aggregator when
        the configuration names none, and every other key becomes a
        parameter that the configuration's own parameters override.
        Override it when defaults live somewhere other than the spec --
        a score resource declares its own, for instance.
        """
        return {}

    def open(self) -> Annotator:
        """Create ``work_dir`` and mark the annotator open; returns ``self``.

        Overrides that open resources call this and return ``self``.
        """
        super().open()
        os.makedirs(self.work_dir, exist_ok=True)
        return self

    def _every(self, value: Any) -> AnnotatedValues:
        """``value`` under every attribute's name.

        For the annotators with one thing to say -- a lifted-over
        annotatable, a renamed chromosome -- however many attributes
        expose it.  The names are read here, at answer time, for the
        reason :class:`AnnotatedValues` states.
        """
        return AnnotatedValues({attr.name: value for attr in self._attributes})

    def _from_sources(self, values: Mapping[str, Any]) -> AnnotatedValues:
        """Source-keyed ``values`` answered by attribute name, nothing folded.

        The rename the base used to do to every result, kept as something
        an annotator asks for.  The non-folding twin of
        :func:`fold_own_values`: for values that are final as they stand
        -- a point read's one value per score, a tool's output row, a
        value the annotator has already folded -- where a ``list`` is the
        answer and must not be reduced.  An attribute whose source is
        absent answers ``None``.
        """
        return AnnotatedValues({
            attr.name: values.get(attr.source) for attr in self._attributes})

    def _empty_result(self) -> AnnotatedValues:
        """``None`` under every attribute name.

        The answer for a ``None`` annotatable, and what annotators return
        when a guard fires -- a chromosome the resource does not have, a
        region past the length cutoff.
        """
        return self._every(None)

    @abc.abstractmethod
    def _do_annotate(self, annotatable: Annotatable, context: dict[str, Any]) \
            -> AnnotatedValues:
        """Annotate the annotatable.

        Answers an :class:`AnnotatedValues`: keyed by attribute NAME,
        every value finished.  The base hands it back as-is (gain#1134);
        nothing is reduced or renamed on an annotator's behalf.

        An annotator that folds does it in its score's own read and
        pairs the answers back with :meth:`_pair_aggregated`, or -- when
        the values are its own rather than a record stream -- through
        :func:`fold_own_values`.  One with nothing to fold answers through
        :meth:`_from_sources` or :meth:`_every`.
        """

    def _pair_aggregated(
        self,
        values: Sequence[Any],
        query_count: int,
        *,
        resource_id: str,
        reduced: Callable[[Attribute], bool],
        otherwise: Callable[[Attribute], Any],
    ) -> AnnotatedValues:
        """Pair a score's reduced ``values`` back onto the attributes, by ORDER.

        The one statement of how an annotator turns what its score's
        folding read answered into an :class:`AnnotatedValues`.  The
        read's tuple is parallel to the queries the annotator built over
        ``self._attributes`` in attribute order, so the attributes are
        walked again here and each one for which ``reduced`` holds takes
        the next value; every other attribute takes ``otherwise(attr)`` --
        the fragment count, the allele keys -- whatever that kind answers
        beside its reductions.  The names are read HERE, never cached
        beside the queries, for the reason :class:`AnnotatedValues`
        states.

        One value per query, so as many as there are queries: checked
        rather than assumed, because the pairing is POSITIONAL and a read
        that answered a different number would otherwise slide every
        attribute onto its neighbour's value.  A length compare, not a
        ``zip(strict=True)``: the strict zip needs a second list of names
        to zip against, and building one costs about three times what the
        whole annotate call costs (measured, gain#1124).

        A read that answers one value per attribute and nothing else
        pairs through :meth:`_pair_all` instead.
        """
        self._refuse_count_mismatch(values, query_count, resource_id)
        answers = iter(values)
        return AnnotatedValues(
            (attr.name, next(answers) if reduced(attr) else otherwise(attr))
            for attr in self._attributes)

    def _pair_all(
        self, values: Sequence[Any], *, resource_id: str,
    ) -> AnnotatedValues:
        """Pair one value per attribute back onto the attributes, by ORDER.

        The all-reduced case of :meth:`_pair_aggregated`: for a read that
        answers exactly one value per attribute, in attribute order, and
        nothing beside them.  Same count check, for the same reason; the
        pairing itself is one zip over the two lists.
        """
        self._refuse_count_mismatch(values, len(self._attributes), resource_id)
        # ``strict`` cannot fire after the check; it is the linter's
        # spelling of a plain zip.
        return AnnotatedValues({
            attr.name: value
            for attr, value in zip(self._attributes, values, strict=True)})

    def _refuse_count_mismatch(
        self, values: Sequence[Any], expected: int, resource_id: str,
    ) -> None:
        """Refuse a read that answered other than ``expected`` values.

        The pairings are POSITIONAL, so a read that answered a different
        number would otherwise slide every attribute onto its neighbour's
        value.
        """
        if len(values) != expected:
            raise ValueError(
                f"{self.get_info().type} asked {expected} queries of "
                f"resource '{resource_id}' and got {len(values)} values "
                f"back")

    def annotate(
        self, annotatable: Annotatable | None, context: dict[str, Any],
    ) -> dict[str, Any]:
        """Answer through ``_do_annotate``; the empty result for ``None``.

        Subclasses implement ``_do_annotate`` instead of overriding
        this: the ``None`` annotatable is handled here, so
        ``_do_annotate`` never sees one.  A batch-only annotator
        overrides it to raise ``NotImplementedError``.
        """
        if annotatable is None:
            return self._empty_result()
        return self._do_annotate(annotatable, context)

    def _do_batch_annotate(
        self,
        annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,  # ruff: ignore[unused-method-argument]
    ) -> list[AnnotatedValues]:
        """Annotate a batch of annotatables.

        One :class:`AnnotatedValues` per annotatable, in order, on the
        same contract as :meth:`_do_annotate`.
        """
        return [
            self._empty_result() if annotatable is None
            else self._do_annotate(annotatable, context)
            for annotatable, context in zip(annotatables, contexts, strict=True)
        ]

    def batch_annotate(
        self,
        annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,
    ) -> Sequence[dict[str, Any]]:
        """Answer through ``_do_batch_annotate``: one result per annotatable.

        Subclasses with a batched backend override ``_do_batch_annotate``
        instead, whose default loops ``_do_annotate`` and handles the
        ``None`` annotatables itself.
        """
        return self._do_batch_annotate(
            annotatables, contexts, batch_work_dir=batch_work_dir,
        )


def _checked_attribute_specs(
    specs: Mapping[str, Any], info: AnnotatorInfo,
) -> dict[str, AttributeSpec]:
    """Refuse a spec that is not an :class:`AttributeSpec`."""
    checked: dict[str, AttributeSpec] = {}
    for source, spec in specs.items():
        if not isinstance(spec, AttributeSpec):
            raise TypeError(
                f"Invalid attribute spec for source '{source}'"
                f" in annotator {info.type}")
        checked[source] = spec
    return checked


def _add_default_attributes(
    info: AnnotatorInfo,
    attribute_specs: Mapping[str, AttributeSpec],
    get_attribute_defaults: Callable[[AttributeSpec], dict[str, Any]],
) -> None:
    """Append an attribute to ``info`` for each default spec, in place."""
    for source, spec in attribute_specs.items():
        if spec.is_default:
            defaults = get_attribute_defaults(spec)
            info.attributes.append(AttributeConfig(
                name=source,
                source=source,
                internal=None,
                aggregator=defaults.get("aggregator"),
                parameters={
                    k: v for k, v in defaults.items()
                    if k != "aggregator"
                },
            ))


def _build_attribute(
    attr_config: AttributeConfig,
    info: AnnotatorInfo,
    attribute_specs: Mapping[str, AttributeSpec],
    get_attribute_defaults: Callable[[AttributeSpec], dict[str, Any]],
    aggregator_value_type: Callable[[Attribute], str | None],
) -> Attribute:
    """Resolve one configured attribute against its spec and defaults."""
    if attr_config.source not in attribute_specs:
        raise ValueError(
            f"The attribute source '{attr_config.source}'"
            " is not supported for the annotator"
            f" {info.type}")
    spec = attribute_specs[attr_config.source]
    internal = (
        attr_config.internal
        if attr_config.internal is not None
        else spec.internal_default
    )
    defaults = get_attribute_defaults(spec)
    default_aggregator = defaults.get("aggregator")
    parameters = ParamsUsageMonitor({
        **{k: v for k, v in defaults.items() if k != "aggregator"},
        **attr_config.parameters,
    })
    aggregator = (
        attr_config.aggregator
        if attr_config.aggregator is not None
        else default_aggregator
    )
    attr = Attribute(
        name=attr_config.name,
        source=attr_config.source,
        internal=internal,
        aggregator=aggregator,
        spec=spec,
        parameters=parameters,
    )
    if aggregator is not None:
        if spec is not None and not spec.supports_aggregation:
            raise ValueError(
                f"Attribute '{attr.source}' in annotator"
                f" {info.type} does not support aggregation.")
        validate_aggregator(aggregator, aggregator_value_type(attr))
    return attr


def _work_dir(info: AnnotatorInfo) -> Path:
    """The ``work_dir`` parameter of ``info``; refuse a missing one."""
    work_dir = info.parameters.get("work_dir")
    if work_dir is None:
        raise ValueError(
            f"Missing a 'work_dir' parameter in annotator {info}.")
    return Path(work_dir)
