# pylint: disable=W0621,C0114,C0116
"""The liftover annotators lift with the block table of a repaired chain.

Each test compares the annotators on a repaired chain with the same
annotators on an unrepaired copy of the chain, which lift with
``pyliftover``.
"""
import pathlib
import textwrap
from collections.abc import Callable, Sequence
from typing import Any
from unittest.mock import MagicMock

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
    basic_liftover_variant,
    bcf_liftover_allele,
)
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.reference_genome import (
    ReferenceGenome,
    build_reference_genome_from_resource,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing import build_filesystem_test_repository

from tests.small.annotation.conftest import (
    setup_liftover_ex3,
    setup_liftover_ex4,
)

SetupGRR = Callable[[pathlib.Path], GenomicResourceRepo]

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


def repaired_and_unrepaired(
    tmp_path: pathlib.Path, setup: SetupGRR,
) -> tuple[GenomicResourceRepo, GenomicResourceRepo]:
    """Write a fixture GRR twice and repair the first copy."""
    setup(tmp_path / "repaired")
    cli_manage(["repo-repair", "-R", str(tmp_path / "repaired"), "-j", "1"])
    repaired = build_filesystem_test_repository(tmp_path / "repaired")
    return repaired, setup(tmp_path / "unrepaired")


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
def test_the_table_lifts_a_batch_as_pyliftover_does(
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    annotator_type: str,
    grr: str,
) -> None:
    setup, batch, raising = BATCHES[grr]
    repaired, unrepaired = repaired_and_unrepaired(tmp_path, setup)
    table = the_annotator(open_pipeline(
        repaired, annotator_type, tmp_path / "table"))
    pyliftover = the_annotator(open_pipeline(
        unrepaired, annotator_type, tmp_path / "pyliftover"))
    assert pyliftover.annotate(raising, {})["liftover_annotatable"] \
        is not None
    raise_on_source_reads(mocker, table.source_genome, raising)
    raise_on_source_reads(mocker, pyliftover.source_genome, raising)
    contexts: list[dict[str, Any]] = [{} for _ in batch]
    expected = [
        pyliftover.annotate(annotatable, {})["liftover_annotatable"]
        for annotatable in batch]
    lookups = mocker.spy(table.chain, "lookup_coordinates")
    converts = mocker.spy(table.chain, "convert_coordinate")
    single_lookups = mocker.spy(table.chain, "lookup_coordinate")

    batch_result = lifted(table.batch_annotate(batch, contexts))

    assert batch_result == expected
    assert lookups.call_count == 1
    assert converts.call_count == 0
    assert single_lookups.call_count == 0
    assert expected[batch.index(raising)] is None
    assert any(isinstance(lift, VCFAllele) for lift in expected)
    for annotatable, lift in zip(batch, expected, strict=True):
        lookups.reset_mock()
        assert table.annotate(annotatable, {})["liftover_annotatable"] \
            == lift
        assert lookups.call_count <= 1
        assert converts.call_count == 0
        assert single_lookups.call_count == 0


@pytest.mark.parametrize("grr", BATCHES.keys())
def test_the_bcf_retry_lifts_the_snvs_and_the_indel_of_the_batch(
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    grr: str,
) -> None:
    setup, batch, raising = BATCHES[grr]
    repaired, _ = repaired_and_unrepaired(tmp_path, setup)
    table = the_annotator(open_pipeline(
        repaired, "bcf_liftover_annotator", tmp_path / "table"))
    raise_on_source_reads(mocker, table.source_genome, raising)
    sequences = mocker.spy(liftover_annotator, "_liftover_sequence")

    result = dict(zip(
        map(str, batch),
        lifted(table.batch_annotate(batch, [{} for _ in batch])),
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
def test_an_annotator_on_a_repaired_chain_never_loads_pyliftover(
    tmp_path: pathlib.Path, annotator_type: str,
) -> None:
    repaired, _ = repaired_and_unrepaired(tmp_path, setup_liftover_ex4)
    pipeline = open_pipeline(repaired, annotator_type, tmp_path / "work")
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
def test_the_public_lift_helpers_use_the_table_of_a_repaired_chain(
    tmp_path: pathlib.Path, annotator_type: str,
) -> None:
    repaired, unrepaired = repaired_and_unrepaired(
        tmp_path, setup_liftover_ex4)
    table = the_annotator(open_pipeline(
        repaired, annotator_type, tmp_path / "table"))
    pyliftover = the_annotator(open_pipeline(
        unrepaired, annotator_type, tmp_path / "pyliftover"))
    allele = VCFAllele("22", 25, "TAA", "T")
    position = Position("22", 30)
    region = Region("22", 25, 35)
    cnv = CNVAllele("22", 25, 35, Annotatable.Type.LARGE_DELETION)

    lifts = [
        table.liftover_allele(allele),
        table.liftover_position(position),
        table.liftover_region(region),
        table.liftover_cnv(cnv),
    ]

    assert lifts == [
        pyliftover.liftover_allele(allele),
        pyliftover.liftover_position(position),
        pyliftover.liftover_region(region),
        pyliftover.liftover_cnv(cnv),
    ]
    assert lifts[1] == Position("chr22", 10)
    assert all(lift is not None for lift in lifts)
    assert table.chain.liftover is None


@pytest.mark.parametrize("annotator_type", ANNOTATOR_TYPES)
def test_an_annotator_on_an_unrepaired_chain_lifts_with_pyliftover(
    tmp_path: pathlib.Path, annotator_type: str,
) -> None:
    repo = setup_liftover_ex4(tmp_path / "grr")
    pipeline = open_pipeline(repo, annotator_type, tmp_path / "work")
    allele = VCFAllele("22", 25, "TAA", "T")

    one = pipeline.annotate(allele)
    many = pipeline.batch_annotate([allele, Position("22", 30), None])

    assert the_annotator(pipeline).chain.liftover is not None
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
    tmp_path: pathlib.Path,
) -> None:
    repaired, _ = repaired_and_unrepaired(tmp_path, setup_liftover_ex4)
    annotator = _build_annotator(_ChainLiftAnnotator, repaired)
    annotator.open()
    allele = VCFAllele("22", 25, "TAA", "T")

    result = annotator.liftover_allele(allele)

    assert annotator.chain.has_block_table()
    assert annotator.chain.liftover is not None
    assert result == VCFAllele("chr22", 5, "TAA", "T")
