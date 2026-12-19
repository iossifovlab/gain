"""Provides a lift over annotator and helpers."""
import textwrap
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from gain import logging
from gain.annotation.annotation_config import AnnotatorInfo
from gain.annotation.annotation_pipeline import (
    AnnotationPipeline,
    Annotator,
)
from gain.annotation.utils import configured_resource_id
from gain.genomic_resources.liftover_chain import (
    LiftoverChain,
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.reference_genome import (
    ReferenceGenome,
    build_reference_genome_from_resource,
)
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.variant_utils import (
    maximally_extend_variant,
    normalize_variant,
)
from gain.utils.variant_utils import reverse_complement

from .annotatable import Annotatable, CNVAllele, Position, Region, VCFAllele
from .annotation_pipeline import AttributeSpec
from .annotator_base import AnnotatedValues, AnnotatorBase

logger = logging.getLogger(__name__)


def build_liftover_annotator(pipeline: AnnotationPipeline,
                             info: AnnotatorInfo) -> Annotator:
    """Create a liftover annotator."""
    chain_resource_id = configured_resource_id(info, "chain")
    if chain_resource_id is None:
        raise ValueError(f"The {info} requires a 'chain' parameter.")
    chain_resource = _get_resource(pipeline, info, chain_resource_id)
    chain = build_liftover_chain_from_resource(chain_resource)

    target_genome = _build_genome(
        pipeline, info, "target_genome", chain.target_genome_id)
    source_genome = _build_genome(
        pipeline, info, "source_genome", chain.source_genome_id)
    if info.type in {"liftover_annotator", "bcf_liftover_annotator"}:
        return BcfLiftoverAnnotator(
            pipeline, info, chain, source_genome, target_genome,
        )
    if info.type == "basic_liftover_annotator":
        return BasicLiftoverAnnotator(
            pipeline, info, chain, source_genome, target_genome,
        )

    raise ValueError(f"Unsupported liftover annotator type: {info.type}")


def _get_resource(
    pipeline: AnnotationPipeline,
    info: AnnotatorInfo,
    resource_id: str,
) -> GenomicResource:
    resource = pipeline.repository.get_resource(resource_id)
    if resource is None:
        raise ValueError(f"The {info} points to a resource "
                         f"{resource_id} that is unavailable.")
    return resource


def _build_genome(
    pipeline: AnnotationPipeline,
    info: AnnotatorInfo,
    parameter: str,
    default_resource_id: str | None,
) -> ReferenceGenome:
    resource_id = configured_resource_id(info, parameter) or \
        default_resource_id
    if resource_id is None:
        raise ValueError(
            f"The {info} requires a '{parameter}' parameter.")
    resource = _get_resource(pipeline, info, resource_id)
    return build_reference_genome_from_resource(resource)


LiftedCoordinate = tuple[str, int, str, int]
SourceCoordinate = tuple[str, int]


class CoordinateConverter(Protocol):
    """Lift over one source coordinate.

    A :class:`LiftoverChain` is a converter. So is the result of one
    block table lookup for a batch of coordinates.
    """

    def convert_coordinate(
        self, chrom: str, pos: int,
    ) -> LiftedCoordinate | None:
        """Return the target chrom, position, strand and score, or None."""


class _LookedUpCoordinates:
    """Converter that answers from one block table lookup of a batch."""

    def __init__(
        self, chain: LiftoverChain,
        coordinates: Sequence[SourceCoordinate],
    ) -> None:
        self._chain = chain
        unique = list(dict.fromkeys(coordinates))
        lifted = chain.lookup_coordinates(unique) if unique else []
        self._lifted: dict[SourceCoordinate, LiftedCoordinate | None] = \
            dict(zip(unique, lifted, strict=True))

    def convert_coordinate(
        self, chrom: str, pos: int,
    ) -> LiftedCoordinate | None:
        """Return the looked up lift of the coordinate.

        A coordinate that the batch did not name gets a lookup of its own.
        """
        key = (chrom, pos)
        if key not in self._lifted:
            logger.debug("liftover coordinate %s:%d not in the batch", *key)
            self._lifted[key] = self._chain.lookup_coordinate(chrom, pos)
        return self._lifted[key]


class AbstractLiftoverAnnotator(AnnotatorBase):
    """Liftovver annotator class."""

    def __init__(
        self, pipeline: AnnotationPipeline,
        info: AnnotatorInfo,
        chain: LiftoverChain,
        source_genome: ReferenceGenome,
        target_genome: ReferenceGenome,
    ):
        if not self._overrides_internal_lift() and \
                not self._overrides_lift_allele():
            raise TypeError(
                f"{type(self).__name__} overrides neither "
                "_lift_allele nor _internal_liftover_allele")

        info.documentation += textwrap.dedent(f"""

Annotator to lift over a variant from one reference genome to another.

<a href="{self.BASE_DOC_URL}#liftover-annotator" target="_blank">More info</a>

""")
        info.resources += [
            chain.resource, source_genome.resource, target_genome.resource]
        super().__init__(pipeline, info)
        self.chain = chain
        self.source_genome = source_genome
        self.target_genome = target_genome
        self._use_block_table = False

    def close(self) -> None:
        self.target_genome.close()
        self.chain.close()
        super().close()

    def open(self) -> Annotator:
        """Open the genomes, and the chain when it has no block table.

        A chain with a block table lifts with block table lookups, so the
        annotator does not load the chain file. A subclass that overrides
        `_internal_liftover_allele` can convert with the chain itself, so
        the annotator opens the chain for it on every chain.
        """
        self.source_genome.open()
        self.target_genome.open()
        self._use_block_table = self.chain.has_block_table()
        if not self._use_block_table or self._overrides_internal_lift():
            self.chain.open()
        return super().open()

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return {
            "liftover_annotatable": AttributeSpec(
                source="liftover_annotatable",
                value_type="annotatable",
                description="The lifted over annotatable",
                internal_default=True,
                is_default=True,
                attribute_type="annotatable",
            ),
        }

    def _do_annotate(
        self, annotatable: Annotatable,
        context: dict[str, Any],
    ) -> AnnotatedValues:
        assert annotatable is not None
        if self._use_block_table:
            return self._do_batch_annotate([annotatable], [context])[0]
        return self._every(self._lift(annotatable, self.chain))

    def _do_batch_annotate(
        self,
        annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,
    ) -> list[AnnotatedValues]:
        """Lift a batch with one block table lookup when the chain has one.

        The lookup covers the candidate source positions of every
        annotatable of the batch. The lift logic then reads the results
        of that lookup.
        """
        if not self._use_block_table:
            return super()._do_batch_annotate(
                annotatables, contexts, batch_work_dir)
        converter = self._converter_for(annotatables)
        return [
            self._empty_result() if annotatable is None
            else self._every(self._lift(annotatable, converter))
            for annotatable in annotatables
        ]

    def _converter_for(
        self, annotatables: Sequence[Annotatable | None],
    ) -> CoordinateConverter:
        """Return the converter that lifts the annotatables.

        A chain with a block table gives one lookup of the candidate
        source positions of every annotatable. A chain without one
        converts each coordinate itself.
        """
        if not self._use_block_table:
            return self.chain
        positions: list[SourceCoordinate] = []
        for annotatable in annotatables:
            if annotatable is not None:
                positions.extend(self._candidate_positions(annotatable))
        return _LookedUpCoordinates(self.chain, positions)

    def _candidate_positions(
        self, annotatable: Annotatable,
    ) -> list[SourceCoordinate]:
        """Return the source positions that the lift can convert."""
        if annotatable.type == Annotatable.Type.POSITION:
            return [(annotatable.chrom, annotatable.position)]
        if annotatable.type in {
                Annotatable.Type.REGION,
                Annotatable.Type.LARGE_DELETION,
                Annotatable.Type.LARGE_DUPLICATION}:
            return [
                (annotatable.chrom, annotatable.position),
                (annotatable.chrom, annotatable.end_position)]
        if not isinstance(annotatable, VCFAllele):
            return []
        try:
            return self._allele_source_positions(annotatable)
        except Exception as ex:  # ruff: ignore[blind-except]
            # The lift of the allele fails the same way and logs it.
            logger.debug(
                "no liftover positions for %s: %s", annotatable, ex)
            return []

    def _lift(
        self, annotatable: Annotatable, converter: CoordinateConverter,
    ) -> Annotatable | None:
        if annotatable.type == Annotatable.Type.POSITION:
            value = self._liftover_position(annotatable, converter)
        elif annotatable.type == Annotatable.Type.REGION:
            value = self._liftover_region(annotatable, converter)
        elif annotatable.type in {
                Annotatable.Type.LARGE_DELETION,
                Annotatable.Type.LARGE_DUPLICATION}:
            value = self._liftover_cnv(annotatable, converter)
        else:
            assert isinstance(annotatable, VCFAllele)
            value = self._checked_liftover_allele(
                annotatable,
                lambda allele: self._lift_vcf_allele(allele, converter))

        if value is None:
            logger.debug("unable to liftover allele: %s", annotatable)
        return value

    def liftover_allele(self, allele: VCFAllele) -> VCFAllele | None:
        """Liftover an allele."""
        return self._checked_liftover_allele(
            allele,
            lambda one: self._lift_vcf_allele(
                one, self._converter_for([one])))

    @staticmethod
    def _checked_liftover_allele(
        allele: VCFAllele,
        lift: Callable[[VCFAllele], tuple[str, int, str, str] | None],
    ) -> VCFAllele | None:
        """Lift an allele, and give None when the lift raises."""
        if not isinstance(allele, VCFAllele):
            return None

        try:
            lo_allele = lift(allele)
            if lo_allele is None:
                return None

            lo_chrom, lo_pos, lo_ref, lo_alt = lo_allele
            result = VCFAllele(lo_chrom, lo_pos, lo_ref, lo_alt)

        except BaseException as ex:
            logger.warning(
                "problem in variant %s liftover: %s",
                allele, ex, exc_info=True)
            return None

        return result

    def _lift_vcf_allele(
        self, allele: VCFAllele,
        converter: CoordinateConverter,
    ) -> tuple[str, int, str, str] | None:
        """Liftover an allele with the chain or with a block table lookup.

        A lift with the chain goes through `_internal_liftover_allele`. A
        subclass that overrides that method lifts with it on every chain,
        with a block table or without one. `open` opens the chain for such
        a subclass, so its override can call `convert_coordinate`.
        """
        if converter is self.chain or self._overrides_internal_lift():
            return self._internal_liftover_allele(allele)
        return self._lift_allele(allele, converter)

    @classmethod
    def _overrides_internal_lift(cls) -> bool:
        """Return True when the class overrides `_internal_liftover_allele`."""
        return cls._internal_liftover_allele is not \
            AbstractLiftoverAnnotator._internal_liftover_allele

    @classmethod
    def _overrides_lift_allele(cls) -> bool:
        """Return True when the class overrides `_lift_allele`."""
        return cls._lift_allele is not AbstractLiftoverAnnotator._lift_allele

    def _internal_liftover_allele(
        self, allele: VCFAllele,
    ) -> tuple[str, int, str, str] | None:
        """Liftover an allele with the chain or its block table."""
        return self._lift_allele(allele, self._converter_for([allele]))

    def _lift_allele(
        self, allele: VCFAllele,
        converter: CoordinateConverter,
    ) -> tuple[str, int, str, str] | None:
        """Liftover an allele with the converter."""
        raise NotImplementedError

    def _allele_source_positions(
        self, allele: VCFAllele,
    ) -> list[SourceCoordinate]:
        """Return the source positions that the lift of the allele reads."""
        raise NotImplementedError

    def liftover_position(
        self, position: Annotatable,
    ) -> Annotatable | None:
        """Liftover position annotatable."""
        return self._liftover_position(
            position, self._converter_for([position]))

    @staticmethod
    def _liftover_position(
        position: Annotatable, converter: CoordinateConverter,
    ) -> Annotatable | None:
        assert isinstance(position, Position)
        lo_coord = converter.convert_coordinate(
            position.chrom, position.position,
        )
        if lo_coord is None:
            return None
        return Position(lo_coord[0], lo_coord[1])

    @staticmethod
    def _do_liftover_region(
        region: Annotatable, converter: CoordinateConverter,
    ) -> Region | None:
        """Liftover region annotatable."""
        assert isinstance(region, (Region, CNVAllele))
        lo_start = converter.convert_coordinate(
            region.chrom, region.position,
        )
        lo_end = converter.convert_coordinate(
            region.chrom, region.end_position,
        )

        if lo_start is None or lo_end is None:
            logger.error(
                "unable to liftover start or end of the region: %s", region)
            return None

        if lo_start[0] != lo_end[0]:
            logger.error(
                "lifted over region spans multiple chroms: %s -> (%s, %s)",
                region, lo_start[0], lo_end[0])
            return None

        return Region(
            lo_start[0],
            min(lo_start[1], lo_end[1]),
            max(lo_start[1], lo_end[1]))

    def liftover_region(self, region: Annotatable) -> Annotatable | None:
        """Liftover region annotatable."""
        return self._liftover_region(
            region, self._converter_for([region]))

    def _liftover_region(
        self, region: Annotatable, converter: CoordinateConverter,
    ) -> Annotatable | None:
        assert isinstance(region, Region)
        return self._do_liftover_region(region, converter)

    def liftover_cnv(self, cnv_allele: Annotatable) -> Annotatable | None:
        """Liftover CNV allele annotatable."""
        return self._liftover_cnv(
            cnv_allele, self._converter_for([cnv_allele]))

    def _liftover_cnv(
        self, cnv_allele: Annotatable, converter: CoordinateConverter,
    ) -> Annotatable | None:
        assert isinstance(cnv_allele, CNVAllele)
        region = self._do_liftover_region(cnv_allele, converter)
        if region is None:
            return None
        return CNVAllele(
            region.chrom, region.pos, region.pos_end, cnv_allele.type)


def _liftover_snp_simple(
    lo_coordinates: tuple[str, int, str, int],
    nref: str,
    nalt: str,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, str] | None:
    tchrom, tpos, tstrand, _ = lo_coordinates
    tseq = target_genome.get_sequence(tchrom, tpos, tpos)
    if tstrand == "-":
        nref = reverse_complement(nref)
        nalt = reverse_complement(nalt)
    if tseq == nref:
        tref = tseq
        talt = nalt
    elif tseq == nalt:
        tref = tseq
        talt = nref
    else:
        return None
    nchrom, npos, nref, nalts = normalize_variant(
        tchrom, tpos, tref, [talt], target_genome)
    return nchrom, npos, nref, nalts[0]


_LO_LENGTH_CHANGE_CUTOFF = 10


def _liftover_sequence(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    liftover_chain: CoordinateConverter,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, str] | None:
    slen = len(ref)
    anchor_5prime = pos
    anchor_3prime = pos + slen - 1
    lo_anchor_5prime = liftover_chain.convert_coordinate(chrom, anchor_5prime)
    lo_anchor_3prime = liftover_chain.convert_coordinate(chrom, anchor_3prime)
    if lo_anchor_5prime is None or lo_anchor_3prime is None:
        logger.debug(
            "liftover anchors not found: %s:%d-%d",
            chrom, anchor_5prime, anchor_3prime,
        )
        return None

    # check if the anchors are on the same chromosome and strand
    if lo_anchor_5prime[0] != lo_anchor_3prime[0] or \
            lo_anchor_5prime[2] != lo_anchor_3prime[2]:
        logger.debug(
            "liftover anchors are on different chromosomes or strands: "
            "%s:%d-%d %s:%d %s:%d", chrom, anchor_5prime, anchor_3prime,
            lo_anchor_5prime[0], lo_anchor_5prime[1],
            lo_anchor_3prime[0], lo_anchor_3prime[1],
        )
        return None
    tchrom = lo_anchor_5prime[0]
    tpos = min(lo_anchor_5prime[1], lo_anchor_3prime[1])
    tend = max(lo_anchor_5prime[1], lo_anchor_3prime[1])

    if lo_anchor_5prime[2] == "-":
        assert lo_anchor_3prime[2] == "-"
        ref = reverse_complement(ref)
        alt = reverse_complement(alt)
    tlen = tend - tpos + 1
    if tlen > _LO_LENGTH_CHANGE_CUTOFF * slen:
        logger.debug(
            "liftover allele length changed too much: %s:%d %s>%s; "
            "source length: %d, target length: %d",
            chrom, pos, ref, alt, slen, tlen)
        return None

    tseq = target_genome.get_sequence(tchrom, tpos, tend)

    if tseq == ref:
        tref = ref
        talt = alt
        return tchrom, tpos, tref, talt
    if tseq == alt:
        tref = tseq
        talt = ref
        return tchrom, tpos, tref, talt

    return None


def bcf_liftover_allele(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    liftover_chain: CoordinateConverter, *,
    source_genome: ReferenceGenome,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, str] | None:
    """Liftover a variant."""
    nchrom, npos, nref, nalts = normalize_variant(
        chrom, pos, ref, [alt], source_genome)
    assert len(nalts) == 1

    if len(nref) == 1 and len(nalts[0]) == 1:
        # liftover substitution
        lo_coordinates = liftover_chain.convert_coordinate(nchrom, npos)
        if lo_coordinates is not None:
            return _liftover_snp_simple(
                lo_coordinates, nref, nalts[0], target_genome)

    mchrom, mpos, mref, malts = maximally_extend_variant(
        nchrom, npos, nref, nalts, source_genome)
    malt = malts[0]

    lo_variant = _liftover_sequence(
        mchrom, mpos, mref, malt, liftover_chain, target_genome)
    if lo_variant is None:
        lo_variant = _liftover_sequence(
            mchrom, mpos, malt, mref, liftover_chain, target_genome)
        if lo_variant is None:
            return None
    tchrom, tpos, tref, talt = lo_variant
    nchrom, npos, nref, nalts = normalize_variant(
        tchrom, tpos, tref, [talt], target_genome)
    return nchrom, npos, nref, nalts[0]


def _bcf_source_positions(
    chrom: str, pos: int, ref: str, alt: str,
    source_genome: ReferenceGenome,
) -> list[SourceCoordinate]:
    """Return the source positions that `bcf_liftover_allele` can convert.

    A substitution converts its normalized position. When that lift
    fails, the allele converts the anchors of its maximal extension: the
    anchors of the REF to ALT try and of the ALT to REF retry.
    """
    nchrom, npos, nref, nalts = normalize_variant(
        chrom, pos, ref, [alt], source_genome)
    positions = []
    if len(nref) == 1 and len(nalts[0]) == 1:
        positions.append((nchrom, npos))
    try:
        mchrom, mpos, mref, malts = maximally_extend_variant(
            nchrom, npos, nref, nalts, source_genome)
    except Exception as ex:  # ruff: ignore[blind-except]
        # A substitution that lifts never extends, so its lift does not
        # fail here. The lift of any other allele fails the same way.
        logger.debug(
            "no extension for %s:%d %s>%s: %s", chrom, pos, ref, alt, ex)
        return positions
    for length in (len(mref), len(malts[0])):
        positions.extend([(mchrom, mpos), (mchrom, mpos + length - 1)])
    return positions


def _basic_source_positions(
    chrom: str, pos: int, ref: str, alt: str,
    source_genome: ReferenceGenome,
) -> list[SourceCoordinate]:
    """Return the source position that `basic_liftover_allele` converts."""
    nchrom, npos, _, _ = normalize_variant(
        chrom, pos, ref, [alt], source_genome)
    return [(nchrom, npos)]


def basic_liftover_allele(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    liftover_chain: CoordinateConverter, *,
    source_genome: ReferenceGenome,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, str] | None:
    """Basic liftover an allele."""

    nchrom, npos, nref, nalts = normalize_variant(
        chrom, pos, ref, [alt], source_genome)
    nalt = nalts[0]

    lo_coordinates = liftover_chain.convert_coordinate(
        nchrom, npos,
    )

    if lo_coordinates is None:
        return None

    lo_chrom, lo_pos, lo_strand, _ = lo_coordinates

    if lo_strand == "-":
        lo_pos -= len(nref)

    lo_ref = target_genome.get_sequence(
        lo_chrom, lo_pos, lo_pos + len(ref) - 1)
    if lo_ref == "":
        logger.warning(
            "can't find genomic sequence for %s:%s", lo_chrom, lo_pos)
        return None

    lo_alt = nalt
    if lo_strand == "-":
        lo_alt = reverse_complement(nalt)

    if lo_ref == lo_alt:
        logger.warning(
            "allele %s:%d %s>%s mapped to no variant: %s:%d %s>%s",
            chrom, pos, ref, alt,
            lo_chrom, lo_pos, lo_ref, lo_alt)
        return None

    nchrom, npos, nref, nalts = normalize_variant(
        lo_chrom, lo_pos, lo_ref, [lo_alt], target_genome)

    return nchrom, npos, nref, nalts[0]


class LiftoverFunction(Protocol):
    """Protocol for liftover function."""

    def __call__(
        self,
        chrom: str,
        pos: int,
        ref: str,
        alt: str,
        liftover_chain: LiftoverChain, *,
        source_genome: ReferenceGenome,
        target_genome: ReferenceGenome,
    ) -> tuple[str, int, str, str] | None:
        ...


def _liftover_variant(
    chrom: str,
    pos: int,
    ref: str,
    alts: list[str],
    liftover_chain: LiftoverChain, *,
    source_genome: ReferenceGenome,
    target_genome: ReferenceGenome,
    liftover_allele_func: LiftoverFunction,
) -> tuple[str, int, str, list[str]] | None:
    """Liftover a variant."""
    lo_alleles: list[tuple[str, int, str, str]] = []
    for alt in alts:
        lo_allele = liftover_allele_func(
            chrom, pos, ref, alt,
            liftover_chain,
            source_genome=source_genome, target_genome=target_genome,
        )
        if lo_allele is None:
            return None
        lo_alleles.append(lo_allele)
    if not all(
            chrom == lo_alleles[0][0] for chrom, _, _, _ in lo_alleles):
        return None

    if not all(
            pos == lo_alleles[0][1] for _, pos, _, _ in lo_alleles):
        return None

    max_ref = max(len(ref) for _, _, ref, _ in lo_alleles)
    r_alleles: list[tuple[str, int, str, str]] = []
    for allele in lo_alleles:
        if len(allele[2]) == max_ref:
            r_alleles.append(allele)
            continue
        chrom, pos, ref, alt = allele
        fill_start = pos + len(ref)
        fill_end = pos + max_ref - 1
        fill_seq = target_genome.get_sequence(chrom, fill_start, fill_end)
        fill_ref = f"{ref}{fill_seq}"
        fill_alt = f"{alt}{fill_seq}"
        assert len(fill_ref) == max_ref
        r_alleles.append((chrom, pos, fill_ref, fill_alt))
    assert all(ref == r_alleles[0][2] for _, _, ref, _ in r_alleles)
    chrom, pos, ref, _ = r_alleles[0]
    return chrom, pos, ref, [alt for _, _, _, alt in r_alleles]


def bcf_liftover_variant(
    chrom: str,
    pos: int,
    ref: str,
    alts: list[str],
    liftover_chain: LiftoverChain, *,
    source_genome: ReferenceGenome,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, list[str]] | None:
    """BCF liftover variant utility function."""
    return _liftover_variant(
        chrom, pos, ref, alts,
        liftover_chain=liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
        liftover_allele_func=bcf_liftover_allele,
    )


def basic_liftover_variant(
    chrom: str,
    pos: int,
    ref: str,
    alts: list[str],
    liftover_chain: LiftoverChain, *,
    source_genome: ReferenceGenome,
    target_genome: ReferenceGenome,
) -> tuple[str, int, str, list[str]] | None:
    """Basic liftover variant utility function."""
    return _liftover_variant(
        chrom, pos, ref, alts,
        liftover_chain=liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
        liftover_allele_func=basic_liftover_allele,
    )


class BasicLiftoverAnnotator(AbstractLiftoverAnnotator):
    """Basic liftover annotator class."""

    def _lift_allele(
        self, allele: VCFAllele,
        converter: CoordinateConverter,
    ) -> tuple[str, int, str, str] | None:
        """Liftover an allele with the converter."""
        return basic_liftover_allele(
            allele.chrom, allele.position, allele.ref, allele.alt,
            converter,
            source_genome=self.source_genome, target_genome=self.target_genome,
        )

    def _allele_source_positions(
        self, allele: VCFAllele,
    ) -> list[SourceCoordinate]:
        return _basic_source_positions(
            allele.chrom, allele.position, allele.ref, allele.alt,
            self.source_genome)


class BcfLiftoverAnnotator(AbstractLiftoverAnnotator):
    """BCF tools liftover re-implementation annotator class."""

    def _lift_allele(
        self, allele: VCFAllele,
        converter: CoordinateConverter,
    ) -> tuple[str, int, str, str] | None:
        """Liftover an allele with the converter."""
        return bcf_liftover_allele(
            allele.chrom, allele.position, allele.ref, allele.alt,
            converter,
            source_genome=self.source_genome, target_genome=self.target_genome,
        )

    def _allele_source_positions(
        self, allele: VCFAllele,
    ) -> list[SourceCoordinate]:
        return _bcf_source_positions(
            allele.chrom, allele.position, allele.ref, allele.alt,
            self.source_genome)
