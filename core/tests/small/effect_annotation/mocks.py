# pylint: disable=W0621,C0114,C0115,C0116,W0212,W0613,R0917
from typing import ClassVar, override

from gain.genomic_resources.gene_models import Exon, TranscriptModel
from gain.genomic_resources.reference_genome import ReferenceGenome
from gain.utils.regions import BedRegion


class TranscriptModelMock(TranscriptModel):
    def __init__(
        self, strand: str,
        cds_start: int, cds_end: int,
        exons: list[Exon],
        coding: list[Exon] | None = None,
        is_coding: bool = True,  # ruff: ignore[boolean-type-hint-positional-argument, boolean-default-value-positional-argument]
    ):
        super().__init__(
            "B", "123", "123", "1", strand,
            tx=(cds_start, cds_end),
            cds=(cds_start, cds_end),
            exons=exons,
        )
        self.coding = exons if coding is None else coding
        self._is_coding = is_coding

    @override
    def cds_regions(self, ss_extend: int = 0) -> list[BedRegion]:
        return [
            BedRegion(self.chrom, exon.start, exon.stop)
            for exon in self.coding
        ]

    @override
    def is_coding(self) -> bool:
        return self._is_coding

    @override
    def all_regions(
        self, ss_extend: int = 0, prom: int = 0,
    ) -> list[BedRegion]:
        return [
            BedRegion(self.chrom, exon.start, exon.stop)
            for exon in self.exons
        ]


class ReferenceGenomeMock:

    def get_sequence(
        self, chromosome: str, pos: int, pos_last: int,
    ) -> str:
        print(("get", chromosome, pos, pos_last))
        return "".join([chr(i) for i in range(pos, pos_last + 1)])


class CodeMock:
    # pylint: disable=too-few-public-methods
    startCodons: ClassVar[list[str]] = ["ABC", "DEF"]
    CodonsAaKeys: ClassVar[dict] = {}


class AnnotatorMock:
    # pylint: disable=too-few-public-methods

    def __init__(self, reference_genome: ReferenceGenome):
        self.reference_genome = reference_genome
        self.code = CodeMock()
        self.promoter_len = 0
