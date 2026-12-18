# pylint: disable=redefined-outer-name,C0114,C0116,protected-access,fixme,R0917
from unittest.mock import MagicMock, patch

import pytest
import pytest_mock
from gain.annotation.annotatable import VCFAllele
from gain.annotation.liftover_annotator import (
    AbstractLiftoverAnnotator,
    _liftover_sequence,
    _liftover_snp_simple,
    _liftover_variant,
    basic_liftover_allele,
    bcf_liftover_allele,
    bcf_liftover_variant,
)
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.reference_genome import (
    build_reference_genome_from_resource,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.variant_utils import (
    maximally_extend_variant,
)
from gain.utils.variant_utils import reverse_complement


@pytest.mark.parametrize("chrom,pos,ref,alt,echrom, epos,eref,ealt", [
    ("foo", 6, "C", "G", "chrFoo", 2, "C", "G"),
    ("foo", 5, "A", "C", "chrFoo", 1, "A", "C"),
])
def test_liftover_allele_util(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    echrom: str,
    epos: int,
    eref: str,
    ealt: str,
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None
    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    lresult = bcf_liftover_allele(
        chrom, pos, ref, alt,
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )

    assert lresult is not None
    lchrom, lpos, lref, lalt = lresult

    assert lchrom == echrom
    assert lpos == epos
    assert lref == eref
    assert lalt == ealt


@pytest.mark.parametrize("schrom,spos,sref,tchrom,tpos,tref,strand,qual", [
    ("22", 30, "A", "chr22", 10, "G", "+", 2200),
    ("18", 29, "C", "chr18", 9, "T", "+", 1800),
    ("X", 30, "C", "chrX", 10, "T", "+", 2300),
])
def test_ex4_fixture(
    liftover_ex4_grr: GenomicResourceRepo,
    schrom: str, spos: int, sref: str,
    tchrom: str, tpos: int, tref: str,
    strand: str, qual: int,
) -> None:

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)

    assert target_genome is not None
    assert source_genome is not None
    assert liftover_chain is not None

    liftover_chain.open()
    source_genome.open()
    target_genome.open()

    s_seq = source_genome.get_sequence(schrom, spos, spos)
    assert s_seq == sref
    t_seq = target_genome.get_sequence(tchrom, tpos, tpos)
    assert t_seq == tref

    lo_coordinates = liftover_chain.convert_coordinate(schrom, spos)
    assert lo_coordinates is not None
    assert lo_coordinates == (tchrom, tpos, strand, qual)


def test_ex4d_fixture(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)

    assert target_genome is not None
    assert source_genome is not None
    assert liftover_chain is not None

    liftover_chain.open()
    source_genome.open()
    target_genome.open()

    s_ref = source_genome.get_sequence("21", 30, 30)
    assert s_ref == "C"
    t_ref = target_genome.get_sequence("chr21", 10, 10)
    assert t_ref == "T"

    lo_coordinates = liftover_chain.convert_coordinate("21", 30)
    assert lo_coordinates is None
    lo_start = liftover_chain.convert_coordinate("21", 30 - 1)
    assert lo_start is not None
    lo_end = liftover_chain.convert_coordinate("21", 30 + 1)
    assert lo_end is not None

    chrom, start_pos, strand, qual = lo_start
    assert chrom == "chr21"
    assert start_pos == 9
    assert strand == "+"
    assert qual == 2100

    chrom, end_pos, strand, qual = lo_end
    assert chrom == "chr21"
    assert end_pos == 12
    assert strand == "+"
    assert qual == 2100

    t_ref = target_genome.get_sequence("chr21", start_pos, end_pos)
    assert t_ref == "TTTT"


def test_ex3a_fixture(
    liftover_ex3_grr: GenomicResourceRepo,
) -> None:

    res = liftover_ex3_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)

    res = liftover_ex3_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    res = liftover_ex3_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)

    assert target_genome is not None
    assert source_genome is not None
    assert liftover_chain is not None

    liftover_chain.open()
    source_genome.open()
    target_genome.open()

    assert source_genome.get_sequence("10", 40, 40) == "G"
    assert target_genome.get_sequence("chr10", 19, 19) == "A"

    t_seq = target_genome.get_sequence("chr10", 10, 10 + 6)
    assert t_seq == "AATTATC"
    assert reverse_complement(t_seq) == "GATAATT"

    lo_coordinates = liftover_chain.convert_coordinate("10", 40)
    assert lo_coordinates is not None
    chrom, pos, strand, qual = lo_coordinates
    assert strand == "-"
    assert qual == 1000
    assert chrom == "chr10"
    assert pos == 16

    assert source_genome.get_sequence("10", 40 + 8, 40 + 8) == "T"
    assert target_genome.get_sequence("chr10", 10 + 6, 10 + 6) == "C"

    lo_coordinates = liftover_chain.convert_coordinate("10", 40 + 6)
    assert lo_coordinates is not None
    chrom, pos, strand, qual = lo_coordinates
    assert strand == "-"
    assert qual == 1000
    assert chrom == "chr10"
    assert pos == 10

    t_seq = target_genome.get_sequence("chr10", 10, 16)
    assert t_seq == "AATTATC"
    assert reverse_complement(t_seq) == "GATAATT"


def test_ex3a_liftover_parts(
    liftover_ex3_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex3_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex3_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex3_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    mchrom, mpos, mref, malts = maximally_extend_variant(
        "10", 40, "GATA", ["G"], source_genome,
    )
    assert mchrom == "10"
    assert mpos == 40
    assert mref == "GATAATAATT"
    assert malts == ["GATAATT"]

    result = bcf_liftover_allele(
        "10", 40, "GATA", "G",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr10"
    assert lpos == 10
    assert lref == "A"
    assert lalt == "AATT"


def test_ex4a_liftover_parts(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    mchrom, mpos, mref, malts = maximally_extend_variant(
        "22", 30, "A", ["G"], source_genome,
    )
    assert mchrom == "22"
    assert mpos == 29
    assert mref == "GAC"
    assert malts == ["GGC"]

    result = bcf_liftover_allele(
        "22", 30, "A", "G",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr22"
    assert lpos == 10
    assert lref == "G"
    assert lalt == "A"


def test_ex4a_liftover_variant(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    result = bcf_liftover_allele(
        "22", 25, "TAA", "T",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr22"
    assert lpos == 5
    assert lref == "TAA"
    assert lalt == "T"

    result = bcf_liftover_allele(
        "22", 25, "T", "G",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr22"
    assert lpos == 5
    assert lref == "T"
    assert lalt == "G"

    # 1:47173530 CCAAA > TCAAA,C
    # 22:25 TAA > CAA,T
    result = bcf_liftover_allele(
        "22", 25, "TAA", "CAA",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr22"
    assert lpos == 5
    assert lref == "T"
    assert lalt == "C"

    result = bcf_liftover_allele(
        "22", 25, "TAA", "C",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr22"
    assert lpos == 5
    assert lref == "TAA"
    assert lalt == "C"

    r_variant = bcf_liftover_variant(
        "22", 25, "TAA", ["CAA", "C"],
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert r_variant is not None

    lchrom, lpos, lref, lalts = r_variant
    assert lchrom == "chr22"
    assert lpos == 5
    assert lref == "TAA"
    assert lalts == ["CAA", "C"]


def test_ex4b_liftover_parts(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    mchrom, mpos, mref, malts = maximally_extend_variant(
        "18", 29, "C", ["T"], source_genome,
    )
    assert mchrom == "18"
    assert mpos == 28
    assert mref == "GCG"
    assert malts == ["GTG"]

    result = bcf_liftover_allele(
        "18", 29, "C", "T",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chr18"
    assert lpos == 9
    assert lref == "T"
    assert lalt == "C"


def test_ex4c_liftover_parts(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    mchrom, mpos, mref, malts = maximally_extend_variant(
        "X", 30, "C", ["T"], source_genome,
    )
    assert mchrom == "X"
    assert mpos == 29
    assert mref == "ACT"
    assert malts == ["ATT"]

    result = bcf_liftover_allele(
        "X", 30, "C", "T",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is not None

    lchrom, lpos, lref, lalt = result
    assert lchrom == "chrX"
    assert lpos == 10
    assert lref == "T"
    assert lalt == "C"


def test_ex4d_liftover_parts(
    liftover_ex4_grr: GenomicResourceRepo,
) -> None:
    res = liftover_ex4_grr.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res)
    source_genome.open()

    res = liftover_ex4_grr.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res)
    target_genome.open()

    res = liftover_ex4_grr.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res)
    liftover_chain.open()

    mchrom, mpos, mref, malts = maximally_extend_variant(
        "21", 30, "C", ["T"], source_genome,
    )
    assert mchrom == "21"
    assert mpos == 29
    assert mref == "TCT"
    assert malts == ["TTT"]

    result = bcf_liftover_allele(
        "21", 30, "C", "T",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome)
    assert result is None


@pytest.mark.parametrize("chrom,pos,ref,alt,echrom, epos,eref,ealt", [
    ("foo", 6, "C", "G", "chrFoo", 2, "C", "G"),
    ("foo", 5, "A", "C", "chrFoo", 1, "A", "C"),
    ("baz", 6, "G", "C", "chrBaz", 94, "C", "G"),
])
def test_basic_liftover_allele(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    echrom: str,
    epos: int,
    eref: str,
    ealt: str,
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    lresult = basic_liftover_allele(
        chrom, pos, ref, alt,
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )

    assert lresult is not None
    lchrom, lpos, lref, lalt = lresult

    assert lchrom == echrom
    assert lpos == epos
    assert lref == eref
    assert lalt == ealt


def test_basic_liftover_allele_missing_chromosome(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    lresult = basic_liftover_allele(
        "foo", 6, "C", "C",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )
    assert lresult is None


def test_basic_liftover_allele_no_target_sequence(
    liftover_grr_fixture_reverse_strand: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture_reverse_strand.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture_reverse_strand.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture_reverse_strand.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    with patch.object(target_genome, "get_sequence", return_value=""):
        lresult = basic_liftover_allele(
            "foo", 6, "A", "A",
            liftover_chain,
            source_genome=source_genome, target_genome=target_genome,
        )
        assert lresult is None


def test_basic_liftover_allele_no_variant(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    lresult = basic_liftover_allele(
        "foo", 6, "A", "C",
        liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )
    assert lresult is None


def test_liftover_allele(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    class TestLiftoverAnnotator(AbstractLiftoverAnnotator):
        def _internal_liftover_allele(
            self, allele: VCFAllele,
        ) -> tuple[str, int, str, str] | None:
            return ("chrFoo", 5678, "T", "C")
    mock_pipeline = MagicMock()
    annotator = TestLiftoverAnnotator(
        pipeline=mock_pipeline,
        info=MagicMock(),
        chain=liftover_chain,
        source_genome=source_genome,
        target_genome=target_genome,
    )

    mock_allele = MagicMock(spec=VCFAllele)
    mock_allele.chrom = "chrFoo"
    mock_allele.position = 1234
    mock_allele.ref = "A"
    mock_allele.alt = "T"

    result = annotator.liftover_allele(mock_allele)

    assert result is not None
    assert isinstance(result, VCFAllele)
    assert result.chrom == "chrFoo"
    assert result.position == 5678
    assert result.ref == "T"
    assert result.alt == "C"


def test_liftover_allele_none_allele(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    class TestLiftoverAnnotatorNone(AbstractLiftoverAnnotator):
        def _internal_liftover_allele(
            self, allele: VCFAllele,
        ) -> tuple[str, int, str, str] | None:
            return None
    mock_pipeline = MagicMock()
    annotator = TestLiftoverAnnotatorNone(
        pipeline=mock_pipeline,
        info=MagicMock(),
        chain=liftover_chain,
        source_genome=source_genome,
        target_genome=target_genome,
    )

    mock_allele = MagicMock(spec=VCFAllele)
    mock_allele.chrom = "chrFoo"
    mock_allele.position = 1234
    mock_allele.ref = "A"
    mock_allele.alt = "T"

    result = annotator.liftover_allele(mock_allele)
    assert result is None


def test_basic_liftover_allele_coordinates_none(
    liftover_grr_fixture: GenomicResourceRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    convert_coordinate = MagicMock(return_value=None)
    monkeypatch.setattr(
        liftover_chain, "convert_coordinate", convert_coordinate)

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alt = "T"

    result = basic_liftover_allele(
        chrom, pos, ref, alt, liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )

    assert result is None
    convert_coordinate.assert_called_once_with(chrom, pos)


def test_liftover_variant_allele_none(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    liftover_allele_func = MagicMock()
    liftover_allele_func.side_effect = [("chrFoo", 1000, "A", "T"), None]

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alts = ["T", "G"]

    result = _liftover_variant(
        chrom, pos, ref, alts, liftover_chain,
        source_genome=source_genome,
        target_genome=target_genome,
        liftover_allele_func=liftover_allele_func,
    )

    assert result is None
    liftover_allele_func.assert_any_call(
        chrom, pos, ref, "T", liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )
    liftover_allele_func.assert_any_call(
        chrom, pos, ref, "G", liftover_chain,
        source_genome=source_genome, target_genome=target_genome,
    )


def test_liftover_variant_different_chromosomes(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    liftover_allele_func = MagicMock()
    liftover_allele_func.side_effect = [
        ("chrFoo", 1000, "A", "T"),
        ("chrBar", 1000, "A", "T"),
    ]

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alts = ["T", "G"]

    result = _liftover_variant(
        chrom, pos, ref, alts, liftover_chain,
        source_genome=source_genome,
        target_genome=target_genome,
        liftover_allele_func=liftover_allele_func,
    )
    assert result is None


def test_liftover_variant_different_positions(
    liftover_grr_fixture: GenomicResourceRepo,
) -> None:
    res = liftover_grr_fixture.get_resource("liftover_chain")
    liftover_chain = build_liftover_chain_from_resource(res).open()
    assert liftover_chain is not None

    res = liftover_grr_fixture.get_resource("source_genome")
    source_genome = build_reference_genome_from_resource(res).open()
    assert source_genome is not None

    res = liftover_grr_fixture.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    liftover_allele_func = MagicMock()
    liftover_allele_func.side_effect = [
        ("chrFoo", 1000, "A", "T"),
        ("chrFoo", 1001, "A", "T"),
    ]

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alts = ["T", "G"]

    result = _liftover_variant(
        chrom, pos, ref, alts, liftover_chain,
        source_genome=source_genome,
        target_genome=target_genome,
        liftover_allele_func=liftover_allele_func,
    )

    assert result is None


def test_liftover_sequence_anchors_none() -> None:
    liftover_chain = MagicMock()
    target_genome = MagicMock()

    liftover_chain.convert_coordinate.return_value = None

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alt = "T"

    result = _liftover_sequence(
        chrom, pos, ref, alt, liftover_chain, target_genome,
    )
    assert result is None
    liftover_chain.convert_coordinate.assert_called()


def test_liftover_sequence_anchors_different_chromosomes() -> None:
    liftover_chain = MagicMock()
    target_genome = MagicMock()

    liftover_chain.convert_coordinate.side_effect = [
        ("chrFoo", 1000, "+"),
        ("chrBar", 1000, "+"),
    ]

    chrom = "chrFoo"
    pos = 1000
    ref = "A"
    alt = "T"

    result = _liftover_sequence(
        chrom, pos, ref, alt, liftover_chain, target_genome,
    )
    assert result is None


def test_liftover_sequence_length_change_too_large() -> None:
    liftover_chain = MagicMock()
    target_genome = MagicMock()

    liftover_chain.convert_coordinate.side_effect = [
        ("chrFoo", 1000, "+"),
        ("chrFoo", 1005, "+"),
    ]

    target_genome.get_sequence.return_value = "G"

    chrom = "chrFoo"
    pos = 1000
    ref = "A" * 10
    alt = "T" * 10

    result = _liftover_sequence(
        chrom, pos, ref, alt, liftover_chain, target_genome,
    )
    assert result is None


def test_liftover_sequence_tseq_equals_alt() -> None:
    liftover_chain = MagicMock()
    target_genome = MagicMock()

    liftover_chain.convert_coordinate.side_effect = [
        ("chrFoo", 1000, "+"),
        ("chrFoo", 1005, "+"),
    ]

    target_genome.get_sequence.return_value = "T" * 10
    chrom = "chrFoo"
    pos = 1000
    ref = "A" * 10
    alt = "T" * 10

    result = _liftover_sequence(
        chrom, pos, ref, alt, liftover_chain, target_genome,
    )
    assert result is not None
    assert result[2] == "T" * 10
    assert result[3] == "A" * 10


def test_liftover_snp_simple(
    mocker: pytest_mock.MockerFixture,
    liftover_grr_fixture_reverse_strand: GenomicResourceRepo,
) -> None:
    target_genome_mock = mocker.Mock()
    mocker.patch.object(
        target_genome_mock,
        "get_sequence",
        return_value="C",
    )
    assert _liftover_snp_simple(
        ("chr1", 145873884, "-", 51897113),
        "G",
        "A",
        target_genome_mock,
    ) == ("chr1", 145873884, "C", "T")

    mocker.patch.object(
        target_genome_mock,
        "get_sequence",
        return_value="G",
    )
    assert _liftover_snp_simple(
        ("chr1", 145873884, "-", 51897113),
        "C",
        "T",
        target_genome_mock,
    ) == ("chr1", 145873884, "G", "A")

    mocker.patch.object(
        target_genome_mock,
        "get_sequence",
        return_value="A",
    )
    assert _liftover_snp_simple(
        ("chr1", 145873884, "-", 51897113),
        "T",
        "C",
        target_genome_mock,
    ) == ("chr1", 145873884, "A", "G")

    res = liftover_grr_fixture_reverse_strand.get_resource("target_genome")
    target_genome = build_reference_genome_from_resource(res).open()
    assert target_genome is not None

    assert _liftover_snp_simple(
        ("chrFoo", 1, "-", 5),
        "A",
        "C",
        target_genome,
    ) is None

    assert _liftover_snp_simple(
        ("chrFoo", 1, "-", 5),
        "A",
        "T",
        target_genome,
    ) == ("chrFoo", 1, "A", "T")
