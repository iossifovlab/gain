# pylint: disable=W0621,C0114,C0116
"""The liftover annotators lift with a chain of either format.

Each comparison runs the annotators on a chain in the ``parquet`` format
and on the same chain in the ``chain`` format, which lifts with
``pyliftover``.
"""
import pathlib
import textwrap
from collections.abc import Callable, Sequence
from typing import Any
from unittest.mock import MagicMock

import duckdb
import pytest
import pytest_mock
from gain.annotation import liftover_annotator
from gain.annotation.annotatable import (
    Annotatable,
    CNVAllele,
    Position,
    Region,
    VCFAllele,
)
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.annotation.liftover_annotator import (
    AbstractLiftoverAnnotator,
    BcfLiftoverAnnotator,
    basic_liftover_variant,
    bcf_liftover_allele,
)
from gain.genomic_resources.liftover_block_table import BlockTableReader
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.reference_genome import (
    ReferenceGenome,
    build_reference_genome_from_resource,
)
from gain.genomic_resources.repository import GenomicResourceRepo

from tests.small.annotation.conftest import (
    setup_liftover_ex3,
    setup_liftover_ex4,
)

SetupGRR = Callable[[pathlib.Path, str], GenomicResourceRepo]

ANNOTATOR_TYPES = [
    "liftover_annotator", "bcf_liftover_annotator",
    "basic_liftover_annotator",
]

#: The retry indel of ex3: the REF-to-ALT try of its maximal extension
#: finds no match on the minus strand, and the ALT-to-REF retry lifts it.
EX3_RETRY_INDEL = VCFAllele("10", 40, "GATA", "G")

#: The batch of each fixture GRR, and the allele whose source reads raise.
BATCHES: dict[str, tuple[SetupGRR, list[Annotatable | None], VCFAllele]] = {
    "ex3": (setup_liftover_ex3, [
        VCFAllele("10", 40, "G", "A"),
        EX3_RETRY_INDEL,
        VCFAllele("10", 42, "T", "TA"),
        Position("10", 44),
        Region("10", 38, 46),
        CNVAllele("10", 38, 46, Annotatable.Type.LARGE_DUPLICATION),
        None,
        VCFAllele("10", 37, "TA", "A"),
    ], VCFAllele("10", 37, "TA", "A")),
    "ex4": (setup_liftover_ex4, [
        VCFAllele("22", 30, "A", "G"),
        VCFAllele("21", 30, "C", "T"),
        VCFAllele("Y", 1, "A", "C"),
        VCFAllele("22", 25, "TAA", "T"),
        Position("22", 30),
        Region("22", 25, 35),
        CNVAllele("22", 25, 35, Annotatable.Type.LARGE_DELETION),
        None,
        VCFAllele("X", 27, "AG", "G"),
    ], VCFAllele("X", 27, "AG", "G")),
}


def open_pipeline(
    repo: GenomicResourceRepo, annotator_type: str, work_dir: pathlib.Path,
) -> AnnotationPipeline:
    pipeline = load_pipeline_from_yaml(textwrap.dedent(f"""
        - {annotator_type}:
            chain: liftover_chain
            source_genome: source_genome
            target_genome: target_genome
        """), repo, work_dir=work_dir)
    return pipeline.open()


def the_annotator(pipeline: AnnotationPipeline) -> AbstractLiftoverAnnotator:
    annotator = pipeline.annotators[0]
    assert isinstance(annotator, AbstractLiftoverAnnotator)
    return annotator


def open_annotator(
    tmp_path: pathlib.Path, setup: SetupGRR, chain_format: str,
    annotator_type: str,
) -> AbstractLiftoverAnnotator:
    """Write a fixture GRR in a chain format and open an annotator on it."""
    repo = setup(tmp_path / f"grr_{chain_format}", chain_format)
    annotator = the_annotator(open_pipeline(
        repo, annotator_type, tmp_path / f"work_{chain_format}"))
    assert annotator.chain.format == chain_format
    return annotator


def raise_on_source_reads(
    mocker: pytest_mock.MockerFixture,
    genome: ReferenceGenome,
    raising: VCFAllele,
) -> None:
    """Make the source genome raise for two kinds of reads.

    The normalization of ``raising`` reads the base before it, and each
    read that covers that base raises. A read before the first base of a
    contig raises too, as some genomes refuse that read.
    """
    get_sequence = genome.get_sequence

    def reads(chrom: str, start: int, stop: int) -> str:
        if start < 1:
            raise ValueError(f"no base before {chrom}:1")
        if chrom == raising.chrom and start <= raising.pos - 1 <= stop:
            raise ValueError(f"unreadable {chrom}:{start}-{stop}")
        return get_sequence(chrom, start, stop)

    mocker.patch.object(genome, "get_sequence", side_effect=reads)


def lifted(results: Sequence[dict[str, Any]]) -> list[Any]:
    return [result["liftover_annotatable"] for result in results]


@pytest.mark.parametrize("annotator_type", [
    "bcf_liftover_annotator", "basic_liftover_annotator"])
@pytest.mark.parametrize("grr", BATCHES.keys())
def test_a_batch_lifts_with_one_query_as_pyliftover_does(
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    annotator_type: str,
    grr: str,
) -> None:
    setup, batch, raising = BATCHES[grr]
    parquet = open_annotator(tmp_path, setup, "parquet", annotator_type)
    chain = open_annotator(tmp_path, setup, "chain", annotator_type)
    assert chain.annotate(raising, {})["liftover_annotatable"] is not None
    raise_on_source_reads(mocker, parquet.source_genome, raising)
    raise_on_source_reads(mocker, chain.source_genome, raising)
    contexts: list[dict[str, Any]] = [{} for _ in batch]
    expected = [
        chain.annotate(annotatable, {})["liftover_annotatable"]
        for annotatable in batch]
    queries = mocker.spy(BlockTableReader, "lookup")
    point_queries = mocker.spy(BlockTableReader, "lookup_one")

    batch_result = lifted(parquet.batch_annotate(batch, contexts))

    assert batch_result == expected
    assert queries.call_count == 1
    assert point_queries.call_count == 0
    assert expected[batch.index(raising)] is None
    assert any(isinstance(lift, VCFAllele) for lift in expected)
    for annotatable, lift in zip(batch, expected, strict=True):
        queries.reset_mock()
        assert parquet.annotate(annotatable, {})["liftover_annotatable"] \
            == lift
        assert queries.call_count <= 1
    assert point_queries.call_count == 0


@pytest.mark.parametrize("chain_format", ["chain", "parquet"])
@pytest.mark.parametrize("grr", BATCHES.keys())
def test_the_bcf_retry_lifts_the_snvs_and_the_indel_of_the_batch(
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    grr: str,
    chain_format: str,
) -> None:
    setup, batch, raising = BATCHES[grr]
    annotator = open_annotator(
        tmp_path, setup, chain_format, "bcf_liftover_annotator")
    raise_on_source_reads(mocker, annotator.source_genome, raising)
    sequences = mocker.spy(liftover_annotator, "_liftover_sequence")

    result = dict(zip(
        map(str, batch),
        lifted(annotator.batch_annotate(batch, [{} for _ in batch])),
        strict=True))

    if grr == "ex3":
        assert result[str(EX3_RETRY_INDEL)] is not None
        # The maximal extension of the indel starts at 10:40.
        retry_lifts = [
            (call.args[:4], lift) for call, lift in zip(
                sequences.call_args_list, sequences.spy_return_list,
                strict=True)
            if call.args[:2] == ("10", 40)]
        assert retry_lifts == [
            (("10", 40, "GATAATAATT", "GATAATT"), None),
            (("10", 40, "GATAATT", "GATAATAATT"),
             ("chr10", 10, "AATTATC", "AATTATTATC")),
        ]
    else:
        assert result[str(VCFAllele("22", 30, "A", "G"))] is not None
        assert result[str(VCFAllele("21", 30, "C", "T"))] is None
        assert result[str(VCFAllele("Y", 1, "A", "C"))] == \
            VCFAllele("chrY", 1, "A", "C")


@pytest.mark.parametrize("annotator_type", ANNOTATOR_TYPES)
def test_an_annotator_on_a_parquet_chain_never_loads_pyliftover(
    tmp_path: pathlib.Path, annotator_type: str,
) -> None:
    repo = setup_liftover_ex4(tmp_path / "grr", "parquet")
    pipeline = open_pipeline(repo, annotator_type, tmp_path / "work")
    chain = the_annotator(pipeline).chain
    allele = VCFAllele("22", 25, "TAA", "T")

    assert chain.liftover is None
    one = pipeline.annotate(allele)
    assert chain.liftover is None
    many = pipeline.batch_annotate([allele, Position("22", 30)])
    assert chain.liftover is None

    assert one["liftover_annotatable"] is not None
    assert many[0]["liftover_annotatable"] is not None


@pytest.mark.parametrize("annotator_type", ANNOTATOR_TYPES)
def test_the_public_lift_helpers_agree_on_both_formats(
    tmp_path: pathlib.Path, annotator_type: str,
) -> None:
    parquet = open_annotator(
        tmp_path, setup_liftover_ex4, "parquet", annotator_type)
    chain = open_annotator(
        tmp_path, setup_liftover_ex4, "chain", annotator_type)
    allele = VCFAllele("22", 25, "TAA", "T")
    position = Position("22", 30)
    region = Region("22", 25, 35)
    cnv = CNVAllele("22", 25, 35, Annotatable.Type.LARGE_DELETION)

    lifts = [
        parquet.liftover_allele(allele),
        parquet.liftover_position(position),
        parquet.liftover_region(region),
        parquet.liftover_cnv(cnv),
    ]

    assert lifts == [
        chain.liftover_allele(allele),
        chain.liftover_position(position),
        chain.liftover_region(region),
        chain.liftover_cnv(cnv),
    ]
    assert lifts[1] == Position("chr22", 10)
    assert all(lift is not None for lift in lifts)
    assert parquet.chain.liftover is None


@pytest.mark.parametrize("annotator_type", ANNOTATOR_TYPES)
def test_an_annotator_on_a_chain_file_lifts_with_pyliftover(
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    annotator_type: str,
) -> None:
    connect = mocker.spy(duckdb, "connect")
    repo = setup_liftover_ex4(tmp_path / "grr")
    pipeline = open_pipeline(repo, annotator_type, tmp_path / "work")
    allele = VCFAllele("22", 25, "TAA", "T")

    one = pipeline.annotate(allele)
    many = pipeline.batch_annotate([allele, Position("22", 30), None])

    assert the_annotator(pipeline).chain.liftover is not None
    assert connect.call_count == 0
    assert one["liftover_annotatable"] == VCFAllele("chr22", 5, "TAA", "T")
    assert lifted(many) == [
        VCFAllele("chr22", 5, "TAA", "T"), Position("chr22", 10), None]


def test_basic_liftover_variant_lifts_with_an_opened_chain(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    chain = build_liftover_chain_from_resource(
        liftover_ex4_grr.get_resource("liftover_chain")).open()
    source_genome = build_reference_genome_from_resource(
        liftover_ex4_grr.get_resource("source_genome")).open()
    target_genome = build_reference_genome_from_resource(
        liftover_ex4_grr.get_resource("target_genome")).open()

    result = basic_liftover_variant(
        "22", 25, "TAA", ["T"], chain,
        source_genome=source_genome, target_genome=target_genome)

    assert result == ("chr22", 5, "TAA", ["T"])


class _ChainLiftAnnotator(AbstractLiftoverAnnotator):  # pylint: disable=W0223
    """Overrides only `_internal_liftover_allele` and converts with the chain.

    The override calls ``bcf_liftover_allele`` with ``self.chain``, so
    each conversion goes through ``convert_coordinate``.
    """

    def _internal_liftover_allele(
        self, allele: VCFAllele,
    ) -> tuple[str, int, str, str] | None:
        return bcf_liftover_allele(
            allele.chrom, allele.pos, allele.ref, allele.alt, self.chain,
            source_genome=self.source_genome,
            target_genome=self.target_genome)


def _build_annotator(
    klass: type[AbstractLiftoverAnnotator], repo: GenomicResourceRepo,
) -> AbstractLiftoverAnnotator:
    return klass(
        pipeline=MagicMock(),
        info=MagicMock(),
        chain=build_liftover_chain_from_resource(
            repo.get_resource("liftover_chain")),
        source_genome=build_reference_genome_from_resource(
            repo.get_resource("source_genome")),
        target_genome=build_reference_genome_from_resource(
            repo.get_resource("target_genome")),
    )


def test_a_subclass_that_overrides_no_lift_is_refused(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    class NoLift(AbstractLiftoverAnnotator):  # pylint: disable=W0223
        pass

    with pytest.raises(TypeError, match="overrides neither"):
        _build_annotator(NoLift, liftover_ex4_grr)


def test_a_subclass_that_overrides_the_internal_lift_uses_its_chain(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    annotator = _build_annotator(_ChainLiftAnnotator, liftover_ex4_grr)
    annotator.open()
    allele = VCFAllele("22", 25, "TAA", "T")

    result = annotator.liftover_allele(allele)

    assert result == VCFAllele("chr22", 5, "TAA", "T")


@pytest.mark.parametrize("chain_format", ["chain", "parquet"])
def test_an_annotation_uses_the_internal_lift_of_a_subclass(
    tmp_path: pathlib.Path, chain_format: str,
) -> None:
    donor = open_annotator(
        tmp_path, setup_liftover_ex4, chain_format, "bcf_liftover_annotator")
    annotator = _ChainLiftAnnotator(
        MagicMock(), donor.get_info(), donor.chain,
        donor.source_genome, donor.target_genome)
    annotator.open()
    allele = VCFAllele("22", 25, "TAA", "T")

    one = annotator.annotate(allele, {})
    many = annotator.batch_annotate([allele, None], [{}, {}])

    lift = VCFAllele("chr22", 5, "TAA", "T")
    assert one["liftover_annotatable"] == lift
    assert lifted(many) == [lift, None]


class _DelegatingLiftAnnotator(BcfLiftoverAnnotator):
    """Adjusts the result of the base `_internal_liftover_allele`."""

    def _internal_liftover_allele(
        self, allele: VCFAllele,
    ) -> tuple[str, int, str, str] | None:
        lift = super()._internal_liftover_allele(allele)
        if lift is None:
            return None
        return (lift[0].removeprefix("chr"), *lift[1:])


def test_an_override_that_delegates_makes_one_query_for_each_allele(
    tmp_path: pathlib.Path, mocker: pytest_mock.MockerFixture,
) -> None:
    donor = open_annotator(
        tmp_path, setup_liftover_ex4, "parquet", "bcf_liftover_annotator")
    annotator = _DelegatingLiftAnnotator(
        MagicMock(), donor.get_info(), donor.chain,
        donor.source_genome, donor.target_genome)
    annotator.open()
    alleles = [VCFAllele("22", 25, "TAA", "T"), VCFAllele("22", 30, "A", "G")]
    others = [Position("22", 30), Region("22", 25, 35)]
    queries = mocker.spy(BlockTableReader, "lookup")
    point_queries = mocker.spy(BlockTableReader, "lookup_one")

    result = lifted(annotator.batch_annotate(
        [*alleles, *others], [{}, {}, {}, {}]))

    assert result[0] == VCFAllele("22", 5, "TAA", "T")
    assert result[1] is not None
    assert result[2:] == [Position("chr22", 10), Region("chr22", 5, 15)]
    # One query for each allele, and one for the position and the region.
    assert queries.call_count == len(alleles) + 1
    assert point_queries.call_count == 0
