# pylint: disable=W0621,C0114,C0116,W0212,W0613,C0415
import pathlib
import textwrap
from typing import Any, cast

import pysam
import pytest
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadWriteProtocol,
    build_fsspec_protocol,
)
from gain.genomic_resources.genomic_position_table import (
    VCFGenomicPositionTable,
)
from gain.genomic_resources.genomic_position_table.record import (
    ALT,
    CHROM,
    PAYLOAD,
    POS_BEGIN,
    POS_END,
    REF,
    Record,
)
from gain.genomic_resources.genomic_position_table.table_vcf import (
    build_vcf_parser,
)
from gain.genomic_resources.genomic_scores import (
    AlleleScore,
    GenomicScore,
    PositionScore,
    build_allele_score_from_resource,
    build_position_score_from_resource_id,
    build_score_from_resource,
    build_score_from_resource_id,
)
from gain.genomic_resources.histogram import (
    CategoricalHistogramConfig,
    NullHistogram,
    NullHistogramConfig,
    NumberHistogram,
    NumberHistogramConfig,
)
from gain.genomic_resources.implementations.genomic_scores_impl import (
    build_score_implementation_from_resource,
)
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import (
    build_filesystem_test_repository,
    build_filesystem_test_resource,
    build_inmemory_test_repository,
    build_inmemory_test_resource,
    convert_to_tab_separated,
    setup_bigwig,
    setup_directories,
    setup_genome,
    setup_tabix,
    setup_vcf,
)
from gain.genomic_resources.testing.table_score_builder import (
    a_position_score,
    an_allele_score,
)
from gain.task_graph.graph import TaskGraph


def build_simple_position_score_resource(
        extra_files: dict[str, str] | None = None) -> GenomicResource:
    base_content = {
        GR_CONF_FILE_NAME: textwrap.dedent("""
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score
                  type: float
                  name: score
        """),
        "data.mem": convert_to_tab_separated("""
            chrom pos_begin pos_end score
            1     10        10      0.1
            1     20        20      0.2
        """),
    }
    if extra_files:
        base_content.update(extra_files)
    return build_inmemory_test_resource(base_content)


@pytest.fixture
def vcf_score(tmp_path: pathlib.Path) -> AlleleScore:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": textwrap.dedent("""
                type: allele_score
                table:
                    filename: data.vcf.gz
                    format: vcf_info
            """),
        })
    setup_vcf(
        tmp_path / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=A,Number=1,Type=Integer,Description="Score A">
##INFO=<ID=B,Number=.,Type=Integer,Description="Score B">
##INFO=<ID=C,Number=R,Type=String,Description="Score C">
##INFO=<ID=D,Number=A,Type=String,Description="Score D">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   2   .  A   .   .    .       A=0;B=01,02,03;C=c01
chr1   5   .  A   T   .    .       A=1;B=11,12,13;C=c11,c12;D=d11
chr1   15   .  A   T,G   .    .       A=2;B=21,22;C=c21,c22,c23;D=d21,d22
chr1   30   .  A   T,G,C   .    .      A=3;B=31;C=c31,c32,c33,c34;D=d31,d32,d33
    """),
    )
    res = build_filesystem_test_resource(tmp_path)
    return build_allele_score_from_resource(res)


def test_default_annotation_pre_normalize_validates() -> None:
    res: GenomicResource = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: """
            type: position_score
            table:
                filename: data.mem
            scores:
              - id: phastCons100way
                type: float
                desc: "The phastCons computed over the tree of 100 \
                       verterbrate species"
                name: s1
            default_annotation:
              attributes:
                - phastCons100way""",
        "data.mem": """
            chrom  pos_begin  s1
            1      10         0.02
            1      11         0.03
            1      15         0.46
            2      8          0.01
            """,
    })
    assert res is not None
    assert res.get_type() == "position_score"


def test_default_annotation_auto_includes_all_scores() -> None:
    res: GenomicResource = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: """
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score1
                  type: float
                  name: score1
                - id: score2
                  type: float
                  name: score2
        """,
        "data.mem": """
            chrom  pos_begin  score1  score2
            1      10         0.1     0.2
        """,
    })

    score = build_score_from_resource(res)
    score.open()

    attributes = score.get_default_annotation_attributes()
    assert attributes == [
        {"source": "score1", "name": "score1"},
        {"source": "score2", "name": "score2"},
    ]


def test_default_annotation_custom_names() -> None:
    res: GenomicResource = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: """
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score1
                  type: float
                  name: score1
                - id: score2
                  type: float
                  name: score2
            default_annotation:
                - source: score1
                  name: primary_score
                - source: score1
                  name: secondary_score
                - source: score2
        """,
        "data.mem": """
            chrom  pos_begin  score1  score2
            1      10         0.1     0.2
        """,
    })

    score = build_score_from_resource(res)
    score.open()

    attributes = score.get_default_annotation_attributes()
    assert attributes == [
        {"source": "score1", "name": "primary_score"},
        {"source": "score1", "name": "secondary_score"},
        {"source": "score2"},
    ]


def test_vcf_tables_autogenerate_scoredefs(vcf_score: AlleleScore) -> None:
    assert isinstance(vcf_score.table, VCFGenomicPositionTable)
    assert set(vcf_score.score_definitions.keys()) == {"A", "B", "C", "D"}
    assert vcf_score.score_definitions["A"].desc == "Score A"
    assert vcf_score.score_definitions["A"].value_parser is None


def test_vcf_tables_can_override_autogenerated_scoredefs(
        tmp_path: pathlib.Path) -> None:
    root_path = tmp_path
    setup_directories(
        root_path / "grr",
        {
            "tmp": {
                "genomic_resource.yaml": textwrap.dedent("""
                    type: allele_score
                    table:
                        filename: data.vcf.gz
                    scores:
                    - id: A
                      name: A
                      type: float
                      desc: Score A, but overriden
                """),
            },
        },
    )
    setup_vcf(
        root_path / "grr" / "tmp" / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=A,Number=1,Type=Integer,Description="Score A">
##INFO=<ID=B,Number=1,Type=Float,Description="Score B">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   5   .  A   T   .    .       A=1;B=2.5
    """))
    proto = build_fsspec_protocol("testing", str(root_path / "grr"))
    score = build_score_from_resource(proto.get_resource("tmp"))
    assert isinstance(score.table, VCFGenomicPositionTable)
    assert set(score.score_definitions.keys()) == {"A"}
    assert score.score_definitions["A"].desc == "Score A, but overriden"
    assert score.score_definitions["A"].value_parser is float


def test_vcf_tables_merge_vcf_scores(tmp_path: pathlib.Path) -> None:
    root_path = tmp_path
    setup_directories(
        root_path / "grr",
        {
            "merge": {
                "genomic_resource.yaml": textwrap.dedent("""
                    type: allele_score
                    merge_vcf_scores: true
                    table:
                        filename: data.vcf.gz
                    scores:
                    - id: A
                      name: A
                      type: float
                      desc: Score A, but overriden
                """),
            },
        },
    )
    setup_vcf(
        root_path / "grr" / "merge" / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=A,Number=1,Type=Integer,Description="Score A">
##INFO=<ID=B,Number=1,Type=Float,Description="Score B">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   5   .  A   T   .    .       A=1;B=2.5
        """),
    )
    proto = build_fsspec_protocol("testing", str(root_path / "grr"))
    score = build_score_from_resource(proto.get_resource("merge"))
    assert isinstance(score.table, VCFGenomicPositionTable)
    assert set(score.score_definitions.keys()) == {"A", "B"}
    assert score.score_definitions["A"].desc == "Score A, but overriden"
    assert score.score_definitions["A"].value_parser is float
    assert score.score_definitions["B"].desc == "Score B"
    assert score.score_definitions["B"].value_parser is None


def test_score_definition_via_index_headerless_tabix(
        tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                  header_mode: none
                  chrom:
                    index: 0
                  pos_begin:
                    index: 1
                  pos_end:
                    index: 2
                scores:
                - id: piscore
                  index: 3
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        "1     10        12       3.14",
        seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    score = build_score_from_resource(res)
    score.open()
    score_line = next(score.fetch_records("1", 10, 12))
    assert len(score.score_definitions) == 1
    assert "piscore" in score.score_definitions
    assert tuple(score.get_all_scores()) == ("piscore",)
    assert score.get_score_value_from_record(score_line, "piscore") == 3.14


def test_score_definition_list_header_tabix(tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: allele_score
                table:
                    filename: data.txt.gz
                    format: tabix
                    header_mode: list
                    header:
                    - chrom
                    - start
                    - stop
                    - reference
                    - alt
                    - score
                    pos_begin:
                      name: start
                    pos_end:
                      name: stop
                    reference:
                      name: reference
                    alternative:
                      name: alt
                scores:
                - id: piscore
                  name: score
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        "1     10        12         A         G     3.14",
        seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    score = build_score_from_resource(res)
    score.open()
    score_line = next(score.fetch_records("1", 10, 12))
    assert len(score.score_definitions) == 1
    assert "piscore" in score.score_definitions
    assert tuple(score.get_all_scores()) == ("piscore",)
    assert score_line[CHROM] == "1"
    assert score_line[POS_BEGIN] == 10
    assert score_line[POS_END] == 12
    assert score_line[REF] == "A"
    assert score_line[ALT] == "G"
    assert score.get_score_value_from_record(score_line, "piscore") == 3.14


@pytest.mark.parametrize("spelling", ["name", "column_name"])
def test_forbid_column_names_in_scores_when_no_header_configured(
    spelling: str,
) -> None:
    """A table declaring no header has no names to address a column by, so
    a score naming one is a configuration error -- refused by name, for the
    modern spelling as for the legacy one (gain#1498).
    """
    repo = build_inmemory_test_repository({"headerless": {
        "genomic_resource.yaml": f"""
            type: position_score
            table:
                header_mode: none
                filename: data.mem
                chrom:
                    index: 0
                pos_begin:
                    index: 1
            scores:
            - id: c2
              {spelling}: this_doesnt_make_sense
              type: float""",
        "data.mem": convert_to_tab_separated("""
            1   10  12  3.14
        """),
    }})

    with pytest.raises(MalformedResourceError, match="header_mode") as excinfo:
        build_score_from_resource(repo.get_resource("headerless")).open()

    message = str(excinfo.value)
    assert "headerless" in message
    assert "'c2'" in message
    assert "this_doesnt_make_sense" in message


def test_raise_error_when_missing_column_name_in_header() -> None:
    res = build_inmemory_test_resource({
        "genomic_resource.yaml": """
            type: position_score
            table:
                filename: data.mem
                pos_begin:
                    name: pos2
            scores:
            - id: c2
              name: this_doesnt_exist_in_header
              type: float""",
        "data.mem": convert_to_tab_separated(
            """
            chrom pos pos2 c2
            1     10  12   3.14
            """),
    })
    with pytest.raises(
        MalformedResourceError, match="this_doesnt_exist_in_header",
    ):
        build_score_from_resource(res).open()


def test_raise_error_when_missing_column_name_in_header_as_list() -> None:
    res = build_inmemory_test_resource({
        "genomic_resource.yaml": """
            type: position_score
            table:
                header_mode: list
                header: ["chrom", "pos", "pos2", "score"]
                filename: data.mem
                pos_begin:
                    name: pos2
            scores:
            - id: c2
              name: this_doesnt_exist_in_header
              type: float""",
        "data.mem": convert_to_tab_separated("""
            1   10  12  3.14
        """),
    })
    with pytest.raises(
        MalformedResourceError, match="this_doesnt_exist_in_header",
    ):
        build_score_from_resource(res).open()


def test_line_score_value_parsing(tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                scores:
                - id: c2
                  name: c2
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        """
        #chrom  pos_begin  pos_end    c2
        1     10        12       3.14
        1     15        20       4.14
        1     21        30       5.14
        """, seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    score = build_score_from_resource(res)
    score.open()
    result = [
        score.get_score_value_from_record(line, "c2")
        for line in score.fetch_records("1", 10, 30)]
    assert result == [3.14, 4.14, 5.14]


def test_genomic_score_chrom_mapping(tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  chrom_mapping:
                    add_prefix: chr
                  format: tabix
                scores:
                - id: c2
                  name: c2
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        """
        #chrom  pos_begin  pos_end    c2
        1     10        12       3.14
        1     15        20       4.14
        1     21        30       5.14
        """, seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    impl = build_score_implementation_from_resource(res)
    score = impl.score
    score.open()
    result = impl._get_chrom_regions(1_000_000)
    assert result[0].chrom == "chr1"


def test_genomic_score_chrom_mapping_with_genome(
        tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "one": {
                "genomic_resource.yaml": """
                    type: position_score
                    table:
                      filename: data.txt.gz
                      chrom_mapping:
                        add_prefix: chr
                      format: tabix
                    scores:
                    - id: c2
                      name: c2
                      type: float
                    meta:
                      labels:
                        reference_genome: two
                """,
            },
            "two": {
                "genomic_resource.yaml": "{type: genome, filename: chr.fa}",
            },
        })
    setup_tabix(
        tmp_path / "one" / "data.txt.gz",
        """
        #chrom  pos_begin  pos_end    c2
        1     10        12       3.14
        1     15        20       4.14
        1     21        30       5.14
        """, seq_col=0, start_col=1, end_col=2)
    setup_genome(tmp_path / "two" / "chr.fa", textwrap.dedent("""
            >chr1
            NNACCCAAAC
            GGGCCTTCCN
            GGGCCTTCCN
            GGGCCTTCCN
            GGGCCTTCCN
    """))
    repo = build_filesystem_test_repository(tmp_path)
    res = repo.get_resource("one")
    impl = build_score_implementation_from_resource(res)
    score = impl.score
    score.open()
    result = impl._get_chrom_regions(1_000_000)
    assert result[0].chrom == "chr1"


def test_line_score_na_values(tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                scores:
                - id: c2
                  name: c2
                  type: float
                  na_values:
                  - "4.14"
                  - "5.14"
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        """
        #chrom  pos_begin  pos_end    c2
        1     10        12       3.14
        1     15        20       4.14
        1     21        30       5.14
        """, seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)

    score = build_score_from_resource(res)
    score.open()
    result = [
        score.get_score_value_from_record(line, "c2")
        for line in score.fetch_records("1", 10, 30)]
    assert result == [3.14, None, None]


def test_score_lists_its_available_score_columns(
    vcf_score: AlleleScore,
) -> None:
    vcf_score.open()
    assert set(vcf_score.get_all_scores()) == {"A", "B", "C", "D"}


def test_vcf_tuple_scores_autoconcat_to_string(vcf_score: AlleleScore) -> None:
    vcf_score.open()
    results = tuple(
        (r[CHROM], r[POS_BEGIN], r[POS_END],
         vcf_score.get_score_value_from_record(r, "B"))
        for r in vcf_score.fetch_records("chr1", 2, 30)
    )
    assert results == (
        ("chr1", 2, 2, "1|2|3"),
        ("chr1", 5, 5, "11|12|13"),
        ("chr1", 15, 15, "21|22"),
        ("chr1", 15, 15, "21|22"),
        ("chr1", 30, 30, "31"),
        ("chr1", 30, 30, "31"),
        ("chr1", 30, 30, "31"),
    )


class _CountingHeaderMetadata:
    """The header's INFO metadata, counting the per-KEY lookups made on it.

    ``metadata.get(key)`` is not free either: it builds a fresh pysam
    ``VariantMetadata`` for the key.  Unlike the two proxies above that cost is
    per-SCORE, not per-line, so it is the one a wide table pays most often --
    which makes *whether a score reads it at all* worth pinning.
    """

    def __init__(self, meta: pysam.VariantHeaderMetadata) -> None:
        self._meta = meta
        self.gets = 0

    def get(self, key: str) -> Any:
        self.gets += 1
        return self._meta.get(key)


class _CountingHeader:
    """A variant header whose INFO metadata counts its lookups."""

    def __init__(self, header: pysam.VariantHeader) -> None:
        self.info = _CountingHeaderMetadata(header.info)


class _CountingVariant:
    """A pysam variant record that counts the proxy reads made through it.

    ``variant.info`` and ``variant.header`` do not return a cached attribute:
    pysam builds a **fresh** proxy object on every access (``v.info is v.info``
    is ``False``, ~85ns each).  So the number of times a score line touches
    them is a per-line cost that is otherwise invisible -- this proxy makes it
    observable, over a real variant record with real INFO data behind it.

    The header it hands back counts one level deeper: how many *keys* were
    looked up in its INFO metadata (``meta_gets``).
    """

    def __init__(self, variant: pysam.VariantRecord) -> None:
        self._variant = variant
        self._header = _CountingHeader(variant.header)
        self.info_reads = 0
        self.header_reads = 0

    # The parser reads these to build a record's decoded slots; they are
    # passthroughs, and deliberately not counted -- the counts this class
    # exists for are the two PROXY reads.
    @property
    def contig(self) -> str:
        return self._variant.contig

    @property
    def pos(self) -> int:
        return self._variant.pos

    @property
    def stop(self) -> int:
        return self._variant.stop

    @property
    def ref(self) -> str | None:
        return self._variant.ref

    @property
    def alts(self) -> tuple[str, ...] | None:
        return self._variant.alts

    @property
    def info(self) -> pysam.VariantRecordInfo:
        self.info_reads += 1
        return self._variant.info

    @property
    def header(self) -> _CountingHeader:
        self.header_reads += 1
        return self._header

    @property
    def meta_gets(self) -> int:
        return self._header.info.gets


def _count_record(record: Record) -> tuple[Record, _CountingVariant]:
    """Rebuild a VCF record over a counting stand-in for its variant.

    Built through the real parser, so the proxy reads counted are exactly the
    ones the backend makes when it constructs a record.
    """
    variant, allele_index, _info, _meta = record[PAYLOAD]
    counting = _CountingVariant(variant)
    parser = build_vcf_parser(None)
    # The stand-in quacks like the pysam record it wraps.
    rebuilt = parser(cast(pysam.VariantRecord, counting), allele_index)
    assert rebuilt is not None
    return rebuilt, counting


def test_vcf_reads_the_pysam_proxies_once_per_record(
    vcf_score: AlleleScore,
) -> None:
    """The INFO proxy and its header metadata are read ONCE per record.

    Both ``variant.info`` and ``variant.header.info`` allocate a fresh pysam
    proxy on every access, so obtaining them per *score* would put ~170ns of
    pure re-allocation on every score of every line -- a per-line cost that
    grows with the width of the table.  Measured, the un-hoisted version was
    *slower than pre-#237 master* from 20 scores on; with the hoist the
    migration wins at every width.  They are properties of the LINE, not of a
    score, so they are obtained once and reused for every score read.

    They used to be memoised on the score line, resolved on its first score
    read.  With the score lines gone the value read is a pure function of the
    record, so the proxies are resolved by the BACKEND, once, when it builds
    the record, and carried in the payload.  The trade is that the resolution
    is now eager -- a record whose scores are never read pays for them anyway
    -- and this test therefore pins the count at record construction rather
    than at first read.
    """
    with vcf_score.open():
        # A real, multi-allelic line -- the record whose INFO the counting
        # proxy stands in front of is the genuine pysam one.
        record = next(iter(vcf_score.fetch_records("chr1", 30, 30)))
        counted, counting = _count_record(record)

        # Building the record reads each proxy exactly once...
        assert (counting.info_reads, counting.header_reads) == (1, 1)

        score_defs = list(vcf_score.score_definitions.values())
        assert len(score_defs) == 4
        values = vcf_score.get_score_values_from_record(counted, score_defs)

        # ...and reading all four scores off it reads them no more: the
        # extractor takes them from the payload, it does not go to the variant.
        assert counting.info_reads == 1
        assert counting.header_reads == 1

        # The values are the ones the real record reads: moving the proxies
        # into the payload is a cost change, not a semantic one.
        assert values == vcf_score.get_score_values_from_record(
            record, score_defs)
        assert values == [3, "31", "c32", "d31"]


def test_vcf_reads_the_info_metadata_only_for_a_tuple_value(
    vcf_score: AlleleScore,
) -> None:
    """The INFO metadata is looked up ONLY when the value is a tuple.

    ``self._info_meta.get(key)`` builds a fresh pysam ``VariantMetadata`` for
    the key, and unlike the two per-line proxies that cost is paid per SCORE --
    so a 50-score table pays it 50 times a line.  The only thing the metadata is
    ever used for is deciding, for a **tuple** value, which element of it this
    allele reads (Number=A / Number=R / Number='.').  A ``Number=1`` field --
    the shape of essentially every score-bearing INFO field -- decodes to a
    scalar, so its metadata is allocated and thrown away unread.

    So the lookup belongs *inside* the tuple branch, and this test says so in
    the only terms that survive a refactor: how many keys the line looks up in
    the header metadata.  (Measured over a 3000-row VCF: 0.80x at 20 scores,
    0.78x at 50.)  This is a cost change only -- what each number case returns
    is pinned by the three tests below, unchanged.
    """
    with vcf_score.open():
        line = next(iter(vcf_score.fetch_records("chr1", 30, 30)))
        counted_line, counting = _count_record(line)

        # A -- Number=1, so the value is a scalar and its number cannot
        # change which value this allele reads.  The metadata is never asked.
        assert vcf_score.get_score_value_from_record(counted_line, "A") == 3
        assert counting.meta_gets == 0

        # C -- Number=R, a tuple: the number is what says the reference sits
        # at offset 0, so the metadata IS read, once, for this key.
        assert vcf_score.get_score_value_from_record(counted_line, "C") == "c32"
        assert counting.meta_gets == 1

    # An absent key still answers None -- and does so without touching the
    # metadata and without raising.  (The no-ALT record at chr1:2 carries no
    # D at all.)
    with vcf_score.open():
        absent = next(iter(vcf_score.fetch_records("chr1", 2, 2)))
        absent_line, absent_counting = _count_record(absent)

        assert vcf_score.get_score_value_from_record(absent_line, "D") is None
        assert absent_counting.meta_gets == 0


class _HeaderlessVariant:
    """A variant whose INFO reads fine but whose header raises.

    The cheapest thing that can fail *half way through* resolving a VCF score
    line's per-line state: ``variant.info`` hands a value back, ``variant.header
    .info`` does not.  A real one of these is a corrupt or truncated VCF; here
    it only has to raise where pysam would.
    """

    def __init__(self, info: dict[str, Any]) -> None:
        self.info = info

    @property
    def header(self) -> pysam.VariantHeader:
        raise RuntimeError("no header on this variant")


def test_vcf_selects_info_values_by_allele_index(
    vcf_score: AlleleScore,
) -> None:
    """The INFO lookup, per allele -- the whole reason VCF has a score line.

    A VCF score is an INFO field, and which value of it a record reads depends
    on the field's declared **number** and on the record's allele index:

    * ``D`` is **Number=A** -- one value per ALT allele: each record reads the
      value at its own allele index.  The variant at chr1:2 has no ALT at all
      and no D in its INFO -- an absent key yields ``None``, it does not raise.
    * ``C`` is **Number=R** -- one value per allele *including the reference*,
      at offset 0: an ALT allele reads at ``allele_index + 1``, and the
      no-ALT record at chr1:2 (null allele index) reads the **reference** value.
    * ``A`` is Number=1 -- one value for the whole variant, allele or not.

    Every allele of a multi-allelic variant appears, one record each.
    """
    vcf_score.open()
    with vcf_score:
        lines = list(vcf_score.fetch_records("chr1", 2, 30))
        assert all(type(rec) is tuple for rec in lines)

        results = [
            (line[CHROM], line[POS_BEGIN], line[ALT],
             vcf_score.get_score_value_from_record(line, "A"),
             vcf_score.get_score_value_from_record(line, "C"),
             vcf_score.get_score_value_from_record(line, "D"))
            for line in lines
        ]

        # chrom pos alt A(Number=1) C(Number=R) D(Number=A)
        assert results == [
            # no ALT -> null allele index -> C reads the REFERENCE value, and
            # the absent D yields None rather than raising
            ("chr1", 2, None, 0, "c01", None),
            ("chr1", 5, "T", 1, "c12", "d11"),
            ("chr1", 15, "T", 2, "c22", "d21"),
            ("chr1", 15, "G", 2, "c23", "d22"),
            ("chr1", 30, "T", 3, "c32", "d31"),
            ("chr1", 30, "G", 3, "c33", "d32"),
            ("chr1", 30, "C", 3, "c34", "d33"),
        ]


def test_vcf_yields_null_for_a_number_a_field_when_alt_is_absent(
    tmp_path: pathlib.Path,
) -> None:
    """A **Number=A** field on a record with no ALT yields a NULL score.

    A record whose ALT is absent ('.') yields one record with a **null** allele
    index -- there is no ALT allele to index by.  A Number=A field declares one
    value *per ALT allele*, so on such a record there is no applicable value to
    select: under the VCF spec a record with ``ALT=.`` has **zero** ALT alleles,
    and so a Number=A field on it carries zero values.  ``D=d01`` on such a row
    is itself malformed.  The lookup therefore answers ``None`` -- a null score
    -- which is already what an absent INFO key yields.

    **This decision was made here** (#256), and the alternative was rejected on
    the record: handing back the sole value (``"d01"``) would have to *invent* a
    value the record does not have, and has no defensible answer to the
    multi-value row ``D=d01,d02`` -- which of the two?  A null answers both with
    one rule and no special case: no ALT allele -> no applicable value -> None.
    (The multi-value row is pinned separately, by the sibling test below.)

    Before #256 the raw pysam tuple fell through untouched here, so a configured
    ``str`` score read the tuple's ``repr``, ``"('d01',)"``.  That was preserved
    bug-for-bug across the #237 record migration -- a cost change, not a
    semantic one -- which is what deferred the decision to here.

    The sibling **Number=R** branch does deliberately handle the ALT-absent case
    (falling back to offset 0, the reference value), and that precedent does
    *not* transfer: Number=R includes the reference, so offset 0 is a real slot;
    Number=A is ALT-only and has no such slot.  The asymmetry is correct.

    The branch this pins is also a **crash guard**.  The null allele index must
    never reach the tuple: index a tuple with ``None`` and the read dies with
    ``TypeError: tuple indices must be integers or slices, not NoneType``.  A
    future simplification of the branch that reintroduced that crash would fail
    here.  Nothing else in the suite covers it: the ``vcf_score`` fixture's own
    no-ALT row happens to omit its Number=A field, so this path is never taken
    there.

    The score is *configured* (``type: str``) rather than autogenerated for
    the same reason as the Number='.' case pinned by
    ``test_vcf_score_line_joins_an_unbounded_string_info_field``: an
    autogenerated def would parse through a converter and could mask what the
    lookup actually returned.  The autogenerated def is pinned separately --
    it used to leak the raw ``tuple`` itself as a score value, and that is a
    distinct regression.
    """
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": textwrap.dedent("""
                type: allele_score
                table:
                    filename: data.vcf.gz
                    format: vcf_info
                scores:
                - id: D
                  name: D
                  type: str
            """),
        })
    setup_vcf(
        tmp_path / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=D,Number=A,Type=String,Description="Score D">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   2   .  A   .   .    .       D=d01
chr1   5   .  A   T   .    .       D=d11
    """),
    )
    res = build_filesystem_test_resource(tmp_path)
    score = build_allele_score_from_resource(res)

    with score.open():
        lines = list(score.fetch_records("chr1", 1, 30))
        assert all(type(rec) is tuple for rec in lines)

        results = [
            (line[POS_BEGIN], line[ALT],
             score.get_score_value_from_record(line, "D")) for line in lines
        ]

    assert results == [
        # no ALT -> null allele index -> no applicable per-ALT value -> None
        (2, None, None),
        # a real ALT allele -> the value AT that allele index, unchanged
        (5, "T", "d11"),
    ]


def test_vcf_number_a_null_reaches_an_autogenerated_def_too(
    tmp_path: pathlib.Path,
) -> None:
    """The ALT-less **Number=A** null holds through an *autogenerated* def.

    A distinct regression from the configured-``str`` case next door, and the
    reason it is worth its own test: an autogenerated def does not stringify.
    ``_parse_vcf_scoredefs`` leaves ``value_parser`` as ``None`` for an
    autogenerated def whose number is 1, 'A' or 'R' -- pysam has already decoded
    the value to its declared type -- and ``_extract_value`` hands a raw value
    back untouched when there is no parser.  So before #256 this route did not
    merely *look* odd, it returned the pysam ``tuple`` **itself** as the score
    value, violating the declared ``ScoreValue = str | int | float | None``.
    The configured-``str`` test cannot catch that: ``str`` stringifies the tuple
    to a legal (if wrong) ``str``, hiding the type violation behind a value bug.

    Returning the null from the INFO lookup fixes both at once, because
    ``_extract_value`` short-circuits on a null raw value *before* it consults
    ``value_parser``.  This pins the type, not just the value.
    """
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": textwrap.dedent("""
                type: allele_score
                table:
                    filename: data.vcf.gz
                    format: vcf_info
            """),
        })
    setup_vcf(
        tmp_path / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=D,Number=A,Type=String,Description="Score D">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   2   .  A   .   .    .       D=d01
chr1   5   .  A   T   .    .       D=d11
    """),
    )
    score = build_allele_score_from_resource(
        build_filesystem_test_resource(tmp_path))

    with score.open():
        # The def really is autogenerated and really has no parser -- otherwise
        # this test would be pinning the configured route a second time.
        assert score.score_definitions["D"].value_parser is None

        values = [
            score.get_score_value_from_record(line, "D")
            for line in score.fetch_records("chr1", 1, 30)
        ]

    assert values == [None, "d11"]
    # Not a tuple: the raw pysam value must not escape as a score value.
    assert not isinstance(values[0], tuple)


def test_vcf_number_a_null_holds_for_a_multi_value_field(
    tmp_path: pathlib.Path,
) -> None:
    """The ALT-less **Number=A** null does not depend on the value COUNT.

    ``D=d01,d02`` on a record with no ALT is doubly malformed -- a Number=A
    field on a zero-ALT record should carry zero values, and this one carries
    two -- but the backend does not reject it, so it must answer something.  It
    answers the same ``None`` as the single-value row, by the same rule and with
    no special case: no ALT allele -> no applicable value.

    This is the case that decided #256.  Handing back the sole value on the
    single-value row (the rejected alternative) has no defensible answer here --
    ``d01``?  ``d02``?  both? -- and would need a special case to invent one.
    The null needs none, and that is the argument for it.

    Read through a configured ``str`` score, which is what makes the assertion
    bite: before #256 this row read as the tuple's repr, ``"('d01', 'd02')"``.
    """
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": textwrap.dedent("""
                type: allele_score
                table:
                    filename: data.vcf.gz
                    format: vcf_info
                scores:
                - id: D
                  name: D
                  type: str
            """),
        })
    setup_vcf(
        tmp_path / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=D,Number=A,Type=String,Description="Score D">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   2   .  A   .     .    .       D=d01,d02
chr1   5   .  A   T,G   .    .       D=d11,d12
    """),
    )
    score = build_allele_score_from_resource(
        build_filesystem_test_resource(tmp_path))

    with score.open():
        results = [
            (line[POS_BEGIN], line[ALT],
             score.get_score_value_from_record(line, "D"))
            for line in score.fetch_records("chr1", 1, 30)
        ]

    assert results == [
        # two values, no ALT allele to pick between them -> None
        (2, None, None),
        # two ALT alleles -> one record each, each reading its own value
        (5, "T", "d11"),
        (5, "G", "d12"),
    ]


def _unbounded_string_score(
    tmp_path: pathlib.Path, *, na_values: str = "",
) -> AlleleScore:
    """A ``Number=.``/``Type=String`` score typed ``str`` by its config.

    Shared by the two tests below, which are a matched pair -- one pins the
    joined value, the other pins where the join happens -- so their fixture
    has to stay identical for the pairing to mean anything.
    """
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": textwrap.dedent("""
                type: allele_score
                table:
                    filename: data.vcf.gz
                    format: vcf_info
                scores:
                - id: S
                  name: S
                  type: str
            """) + na_values,
        })
    setup_vcf(
        tmp_path / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=S,Number=.,Type=String,Description="strings">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   5   .  A   T   .    .       S=c11,c12
chr1   9   .  A   T   .    .       S=solo
    """),
    )
    return build_allele_score_from_resource(
        build_filesystem_test_resource(tmp_path))


def test_vcf_joins_an_unbounded_string_info_field(
    tmp_path: pathlib.Path,
) -> None:
    """An unbounded string INFO field (Number=., Type=String) joins on '|'.

    This join is **VCF-local** -- it happens in the INFO lookup, on the raw
    value, before any score parser sees it.  That it happens THERE is pinned
    by :func:`test_vcf_joins_an_unbounded_string_field_before_the_na_test`;
    this test pins the joined value itself, for a multi-element field and a
    single-element one.
    """
    score = _unbounded_string_score(tmp_path)

    with score.open():
        assert [
            score.get_score_value_from_record(line, "S")
            for line in score.fetch_records("chr1", 5, 9)
        ] == ["c11|c12", "solo"]


def test_vcf_joins_an_unbounded_string_field_before_the_na_test(
    tmp_path: pathlib.Path,
) -> None:
    """The ``Number=.``/``Type=String`` join runs in the INFO lookup.

    WHERE that join happens is observable without reaching for the parser
    object, because ``parse_value`` tests its NA sentinels BEFORE it parses:
    a sentinel spelling the JOINED text can only match if the value was
    already joined when ``parse_value`` received it.  So this field reads as
    no value at all -- and would read ``'c11|c12'`` if the lookup handed the
    raw tuple over and left the joining to the ``|``-joining converter, which
    runs after the NA test.

    That is the guarantee the sibling test above used to get from asserting
    the parser was bare ``str``: a configured ``type: str`` took the config's
    parser then, so a lost join surfaced there as ``"('c11', 'c12')"``.
    Since gain#1233 a field the header declares multi-valued keeps the
    header's ``|``-joining converter whatever ``type:`` says, and that
    converter would join what the lookup did not -- masking the loss.  So the
    guarantee needs an anchor that does not name a parser.
    """
    score = _unbounded_string_score(
        tmp_path, na_values='  na_values: "c11|c12"\n')

    with score.open():
        values = [
            score.get_score_value_from_record(line, "S")
            for line in score.fetch_records("chr1", 5, 5)
        ]

    assert values == [None]


def test_vcf_tables_can_select_subset_of_autogenerated_scoredefs(
    tmp_path: pathlib.Path,
) -> None:
    root_path = tmp_path
    setup_directories(
        root_path / "grr",
        {
            "tmp": {
                "genomic_resource.yaml": textwrap.dedent("""
                    type: allele_score
                    table:
                        filename: data.vcf.gz
                    scores:
                    - id: A
                    - id: C
                """),
            },
        },
    )
    setup_vcf(
        root_path / "grr" / "tmp" / "data.vcf.gz",
        textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=A,Number=1,Type=Integer,Description="Score A">
##INFO=<ID=B,Number=1,Type=Integer,Description="Score B">
##INFO=<ID=C,Number=.,Type=String,Description="Score C">
##INFO=<ID=D,Number=.,Type=String,Description="Score D">
#CHROM POS ID REF ALT QUAL FILTER  INFO
chr1   5   .  A   T   .    .       A=1;C=c11,c12;D=d11
    """))
    proto = build_fsspec_protocol("testing", str(root_path / "grr"))
    score = build_score_from_resource(proto.get_resource("tmp"))
    assert isinstance(score.table, VCFGenomicPositionTable)
    assert set(score.score_definitions.keys()) == {"A", "C"}
    assert score.score_definitions["A"].desc == "Score A"
    assert score.score_definitions["A"].value_type == "int"
    assert score.score_definitions["C"].desc == "Score C"
    assert score.score_definitions["C"].value_type == "str"


def test_score_definition_new_configuration_fields(
    tmp_path: pathlib.Path,
) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                  header_mode: list
                  header: ["chrom", "pos", "pos2", "score", "score2"]
                  chrom:
                    column_index: 0
                  pos_begin:
                    column_index: 1
                  pos_end:
                    column_name: pos2
                scores:
                - id: piscore
                  column_index: 3
                  type: float
                - id: 2piscore
                  column_name: score2
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        "1     10        12       3.14  6.28",
        seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    score = build_score_from_resource(res)
    score.open()
    assert len(score.score_definitions) == 2
    assert "piscore" in score.score_definitions
    assert "2piscore" in score.score_definitions

    score_line = next(score.fetch_records("1", 10, 12))
    assert tuple(score.get_all_scores()) == ("piscore", "2piscore")
    assert score.get_score_value_from_record(score_line, "piscore") == 3.14
    assert score.get_score_value_from_record(score_line, "2piscore") == 6.28


def test_score_definition_histograms(
    tmp_path: pathlib.Path,
) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                  header_mode: list
                  header: ["chrom", "pos", "score1", "score2"]
                  chrom:
                    column_index: 0
                  pos_begin:
                    column_index: 1
                  pos_end:
                    column_index: 1
                scores:
                - id: score1
                  column_index: 2
                  type: str
                - id: score2
                  column_index: 3
                  type: str
                  histogram:
                    type: categorical
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        "1  10  aaa  bbb",
        seq_col=0, start_col=1, end_col=1)
    res = build_filesystem_test_resource(tmp_path)
    score = build_score_from_resource(res)
    score.open()
    assert len(score.score_definitions) == 2
    assert "score1" in score.score_definitions
    assert "score2" in score.score_definitions

    score_line = next(score.fetch_records("1", 10, 10))
    assert tuple(score.get_all_scores()) == ("score1", "score2")
    assert score.get_score_value_from_record(score_line, "score1") == "aaa"
    assert score.get_score_value_from_record(score_line, "score2") == "bbb"

    score1_def = score.score_definitions["score1"]
    assert score1_def.hist_conf is None

    score2_def = score.score_definitions["score2"]
    assert score2_def.hist_conf is not None
    assert isinstance(score2_def.hist_conf, CategoricalHistogramConfig)
    assert score2_def.hist_conf.enforce_type


def test_build_genomic_score_from_resource_id() -> None:
    grr = build_inmemory_test_repository({
        "example_score": {
            GR_CONF_FILE_NAME: """
                type: position_score
                table:
                  filename: data.mem
                scores:
                  - id: s1
                    type: float
                    name: s1
            """,
            "data.mem": """
                chrom  pos_begin  s1
                1      10         0.02
            """,
        }})
    score = build_score_from_resource_id("example_score", grr)
    score.open()
    assert score is not None
    assert list(score.fetch_region_segments_scores("1", 10, None, ["s1"])) == [
        (10, 10, [0.02])]


def test_statistics_build_tasks(tmp_path: pathlib.Path) -> None:
    setup_directories(
        tmp_path, {
            "genomic_resource.yaml": """
                type: position_score
                table:
                  filename: data.txt.gz
                  format: tabix
                scores:
                - id: dummy
                  name: dummy
                  type: float
            """,
        })
    setup_tabix(
        tmp_path / "data.txt.gz",
        """
        #chrom  pos_begin  pos_end  dummy
        chr1     1         20       3.14
        chr1    21         40       3.15
        chr1    41         60       3.16
        chr2    10         20       4.14
        chr3    10         20       5.14
        """, seq_col=0, start_col=1, end_col=2)
    res = build_filesystem_test_resource(tmp_path)
    impl = build_score_implementation_from_resource(res)

    task_graph = TaskGraph()
    tasks = impl.create_statistics_build_tasks()
    assert len(tasks) == 8
    task_graph.add_tasks(tasks)

    save_task = tasks[-1]
    merge_task = task_graph.get_task_desc(save_task.deps[0])
    calc_tasks = merge_task.deps
    assert len(calc_tasks) == 1  # merge_min_max task

    task_graph = TaskGraph()
    tasks = impl.create_statistics_build_tasks(region_size=20)
    assert len(tasks) == 20

    task_graph.add_tasks(tasks)
    save_task = tasks[-1]
    merge_task = task_graph.get_task_desc(save_task.deps[0])
    calc_tasks = merge_task.deps
    assert len(calc_tasks) == 1  # merge_min_max task

    tasks = impl.create_statistics_build_tasks(region_size=0)
    assert len(tasks) == 1  # merge_min_max task
    noregion_task = tasks[0]
    assert not noregion_task.deps


def test_get_score_range_reads_histogram() -> None:
    histogram = NumberHistogram(NumberHistogramConfig((0.0, 1.0)))
    histogram.min_value = 0.25
    histogram.max_value = 0.75

    res = build_simple_position_score_resource({
        "statistics/histogram_score.json": histogram.serialize(),
    })

    score = build_score_from_resource(res)
    score.open()

    assert score.get_score_range("score") == (0.25, 0.75)


def test_get_score_range_returns_none_for_null_histogram() -> None:
    null_hist = NullHistogram(NullHistogramConfig("disabled"))
    res = build_simple_position_score_resource({
        "statistics/histogram_score.json": null_hist.serialize(),
    })

    score = build_score_from_resource(res)
    score.open()

    assert score.get_score_range("score") is None


def test_get_score_range_unknown_score_raises() -> None:
    score = build_score_from_resource(build_simple_position_score_resource())
    score.open()

    with pytest.raises(
            ValueError,
            match="score 'missing' is not defined by resource"):
        score.get_score_range("missing")


def test_get_histogram_filename_unknown_score_raises() -> None:
    score = build_score_from_resource(build_simple_position_score_resource())
    score.open()

    with pytest.raises(
            ValueError,
            match="score 'missing' is not defined by resource"):
        score.get_histogram_filename("missing")


def test_get_histogram_filename_prefers_yaml_from_manifest() -> None:
    manifest_content = textwrap.dedent(
        """
        - name: genomic_resource.yaml
          size: 0
          md5: ""
        - name: statistics/histogram_score.yaml
          size: 0
          md5: ""
        """)
    yaml_hist = textwrap.dedent(
        """
        config:
          type: null
          reason: disabled
        """)
    res = build_simple_position_score_resource(
        {
            ".MANIFEST": manifest_content,
            "statistics/histogram_score.yaml": yaml_hist,
        },
    )
    score = build_score_from_resource(res)

    assert score.get_histogram_filename("score") == \
        "statistics/histogram_score.yaml"


# The shape a statistics build leaves behind, which the address tests want.
A_DRAWN_IMAGE = {"statistics/histogram_score.png": "drawn"}


def test_get_histogram_image_filename_and_url() -> None:
    score = build_score_from_resource(
        build_simple_position_score_resource(A_DRAWN_IMAGE))

    assert score.get_histogram_image_filename("score") == \
        "statistics/histogram_score.png"
    url = score.get_histogram_image_url("score")
    assert url is not None
    assert url.endswith("/statistics/histogram_score.png")


def test_get_histogram_image_public_url() -> None:
    res = build_simple_position_score_resource(A_DRAWN_IMAGE)
    proto = cast(FsspecReadWriteProtocol, res.proto)
    proto.public_url = "https://grr.example.com"
    score = build_score_from_resource(res)

    url = score.get_histogram_image_public_url("score")
    assert url is not None
    # built from the resource's public URL, not the local repo URL
    assert url == (
        f"{res.get_public_url()}/statistics/histogram_score.png"
    )
    assert url.startswith("https://grr.example.com")
    assert url != score.get_histogram_image_url("score")


def test_fetch_region_segments_scores_requires_open() -> None:
    score = build_score_from_resource(build_simple_position_score_resource())

    with pytest.raises(ValueError, match="is not open"):
        score.fetch_region_segments_scores("1", 10, 10)


def test_fetch_region_segments_scores_checks_available_chromosomes() -> None:
    score = build_score_from_resource(build_simple_position_score_resource())
    score.open()

    with pytest.raises(ValueError, match="not among the available"):
        score.fetch_region_segments_scores("2", 10, 10)


def test_segment_path_refuses_a_backwards_record(
    tmp_path: pathlib.Path,
) -> None:
    # The same refusal, at the seam that performs it in the hot loop.  The
    # segment loop used to reach it only by calling a helper that returned
    # the chrom it threw away; it now reads the two position slots itself
    # (gain#823), so the check has to be pinned HERE -- otherwise dropping it
    # from the loop leaves a green suite while a backwards record streams out
    # as an inverted span, whose width as a weight is negative.
    #
    # The WHOLE message, not just "has a region": the refusal is built from
    # five positional arguments now (ADR 0027), so a begin/end transposition
    # at this call site type-checks and still reads plausibly.
    #
    # A zero-based row is how a backwards record is authored: the zero-based
    # adjustment bumps end only when begin == end, so an end < begin row is
    # left unrepaired and reaches the score layer as POS_END < POS_BEGIN.
    score = PositionScore(
        a_position_score()
        .with_score("v", "float")
        .with_zero_based()
        .with_data("""
            chrom  pos_begin  pos_end  v
            1      5          3        0.5
        """)
        .build_resource(tmp_path),
    ).open()

    with pytest.raises(OSError) as excinfo:
        list(score.fetch_region_segments_scores("1", 1, 100))
    assert str(excinfo.value) == (
        "The resource record 1:6-3 has a region with end 3 smaller than the "
        "beginning 6.")


def test_allele_point_path_refuses_a_backwards_record(
    tmp_path: pathlib.Path,
) -> None:
    # An allele score collapses each record to the single point it sits at, so
    # it reads POS_BEGIN and would never look at POS_END for the value it
    # yields.  It checks the ordering anyway, and must keep checking it: a
    # record whose end precedes its begin is a resource no reader can proceed
    # past, and this path is the only one that sees an allele record.
    score = AlleleScore(
        an_allele_score()
        .with_score("s", "float")
        .with_zero_based()
        .with_data("""
            chrom  pos_begin  pos_end  reference  alternative  s
            1      5          3        A          G            0.5
        """)
        .build_resource(tmp_path),
    ).open()

    # The whole message here too, and for the same reason -- this site passes
    # the allele nucleotides as well, so it has five chances to transpose.
    with pytest.raises(OSError) as excinfo:
        list(score.fetch_region_segments_scores("1", 1, 100))
    assert str(excinfo.value) == (
        "The resource record 1:6-3 A->G has a region with end 3 smaller than "
        "the beginning 6.")


def test_default_annotation_requires_list() -> None:
    res = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: textwrap.dedent("""
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score
                  type: float
                  name: score
            default_annotation:
                attributes:
                    - score
        """),
        "data.mem": convert_to_tab_separated("""
            chrom pos_begin pos_end score
            1     10        10      0.1
        """),
    })
    score = build_score_from_resource(res)
    score.open()

    with pytest.raises(TypeError, match="default_annotation"):
        score.get_default_annotation_attributes()


_BIGWIG_DATA = textwrap.dedent("""
    chr1  0   10   0.1
    chr1  10  20   0.2
    chr1  20  30   0.3
    chr2  0   10   0.4
    chr2  10  20   0.5
""")
_BIGWIG_CHROM_LENS = {"chr1": 1000, "chr2": 2000}


def _build_bigwig_score_dir(root_path: pathlib.Path) -> None:
    setup_directories(
        root_path,
        {
            "grr.yaml": textwrap.dedent(f"""
                id: test_grr
                type: directory
                directory: {root_path!s}
            """),
            "bw_score": {
                "genomic_resource.yaml": textwrap.dedent("""
                    type: position_score
                    table:
                        filename: data.bw
                    scores:
                    - id: score
                      type: float
                      index: 3
                """),
            },
        },
    )
    setup_bigwig(
        root_path / "bw_score" / "data.bw", _BIGWIG_DATA, _BIGWIG_CHROM_LENS)


@pytest.fixture(scope="module")
def bigwig_position_score(
    tmp_path_factory: pytest.TempPathFactory,
) -> PositionScore:
    root_path = tmp_path_factory.mktemp("bigwig_score")
    _build_bigwig_score_dir(root_path)
    grr = build_filesystem_test_repository(root_path)
    score = build_position_score_from_resource_id("bw_score", grr)
    score.open()
    return score


def test_bigwig_position_score_opens_without_header_mode(
    tmp_path: pathlib.Path,
) -> None:
    # Regression: BigWig score must open even when header_mode is not set.
    _build_bigwig_score_dir(tmp_path)
    grr = build_filesystem_test_repository(tmp_path)
    score = build_score_from_resource(grr.get_resource("bw_score"))
    score.open()
    score.close()


def test_bigwig_position_score_get_all_chromosomes(
    bigwig_position_score: GenomicScore,
) -> None:
    assert bigwig_position_score.get_all_chromosomes() == ["chr1", "chr2"]


def test_a_score_screens_a_contig_by_the_list_it_reports(
    bigwig_position_score: GenomicScore,
) -> None:
    """``has_chromosome`` answers exactly what ``get_all_chromosomes`` holds.

    The score-plane half of the predicate gain#1304 adds: the read path
    screens contigs through the score, not through the table, so the score
    needs the yes/no accessor too rather than making every screen reach for
    the ordered list and walk it.

    Both accessors are asked in the same test and against each other,
    because the pair's only interesting property is that they agree -- a
    screen that answered differently from the list the same score reports
    would make a read report no data on a contig it plainly lists.  The
    table-level agreement is pinned per backend in
    genomic_position_table/test_chromosome_membership.py; this is the
    delegation above it.
    """
    listed = bigwig_position_score.get_all_chromosomes()

    assert listed, "fixture score reports no chromosomes"
    for chrom in listed:
        assert bigwig_position_score.has_chromosome(chrom)
    assert not bigwig_position_score.has_chromosome("chr3")


def test_a_closed_score_refuses_the_contig_screen(
    tmp_path: pathlib.Path,
) -> None:
    """The screen refuses a closed score, as the list accessor does.

    Not a detail: the screens this predicate replaces got their closed-score
    refusal for free, because ``get_all_chromosomes`` checks ``is_open``
    before it answers.  A predicate that answered ``False`` on a closed score
    instead would turn every one of those refusals into a silent "this score
    does not carry that contig" -- the annotator would return empty results
    for a whole run rather than say the score was never opened.

    Builds a score of its own rather than taking the module-scoped fixture:
    this is the one test here that closes what it is given, and the fixture
    is shared with every test below it.
    """
    _build_bigwig_score_dir(tmp_path)
    grr = build_filesystem_test_repository(tmp_path)
    score = build_position_score_from_resource_id("bw_score", grr)

    with score.open():
        assert score.has_chromosome("chr1")

    with pytest.raises(ValueError, match="is not open"):
        score.has_chromosome("chr1")


def test_bigwig_position_score_get_all_scores(
    bigwig_position_score: GenomicScore,
) -> None:
    assert bigwig_position_score.get_all_scores() == ["score"]


def test_bigwig_position_score_fetch_records(
    bigwig_position_score: GenomicScore,
) -> None:
    # BigWig [0,10) → GAIn [1,10]; [10,20) → [11,20]
    lines = list(bigwig_position_score.fetch_records("chr1", 1, 15))
    assert len(lines) == 2
    assert bigwig_position_score.get_score_value_from_record(
        lines[0], "score") == pytest.approx(0.1)
    assert bigwig_position_score.get_score_value_from_record(
        lines[1], "score") == pytest.approx(0.2)


def test_bigwig_position_score_fetch_region_segments_scores(
    bigwig_position_score: GenomicScore,
) -> None:
    result = list(
        bigwig_position_score.fetch_region_segments_scores(
            "chr1", 1, 20, ["score"]),
    )
    assert len(result) == 2
    assert result[0][2][0] == pytest.approx(0.1)
    assert result[1][2][0] == pytest.approx(0.2)


def test_bigwig_position_score_fetch_scores_at_position(
    bigwig_position_score: PositionScore,
) -> None:
    ps = bigwig_position_score
    result = ps.get_scores_at_position("chr1", 5)
    assert result[0] == pytest.approx(0.1)

    result = ps.get_scores_at_position("chr1", 15)
    assert result[0] == pytest.approx(0.2)


def test_bigwig_position_score_multi_chrom(
    bigwig_position_score: GenomicScore,
) -> None:
    lines_chr2 = list(bigwig_position_score.fetch_records("chr2", 1, 20))
    assert len(lines_chr2) == 2
    assert bigwig_position_score.get_score_value_from_record(
        lines_chr2[0], "score") == pytest.approx(0.4)
    assert bigwig_position_score.get_score_value_from_record(
        lines_chr2[1], "score") == pytest.approx(0.5)


def test_genomic_score_misspelled_histogram_type_fails_validation() -> None:
    # A typo in the histogram type must fail validation naming the resource,
    # rather than being silently swallowed into a null histogram.
    res = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: textwrap.dedent("""
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score
                  type: float
                  name: score
                  histogram:
                    type: nubmer
        """),
        "data.mem": convert_to_tab_separated("""
            chrom pos_begin pos_end score
            1     10        10      0.1
        """),
    })
    with pytest.raises(ValueError, match="Invalid configuration"):
        build_score_from_resource(res)


def test_genomic_score_histogram_without_type_fails_validation() -> None:
    # A histogram block with no type key must fail validation rather than
    # raising a bare KeyError out of build_histogram_config.
    res = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: textwrap.dedent("""
            type: position_score
            table:
                filename: data.mem
            scores:
                - id: score
                  type: float
                  name: score
                  histogram: {}
        """),
        "data.mem": convert_to_tab_separated("""
            chrom pos_begin pos_end score
            1     10        10      0.1
        """),
    })
    with pytest.raises(ValueError, match="Invalid configuration"):
        build_score_from_resource(res)


@pytest.mark.parametrize("histogram", [
    pytest.param("{}", id="no-type"),
    pytest.param("{type: bogus}", id="unknown-type"),
])
def test_fragment_score_inherits_histogram_type_constraint(
    histogram: str,
) -> None:
    # A fragment score shares the score entry of the other genomic scores,
    # so a histogram needs one of the three histogram types there too.
    res = build_inmemory_test_resource({
        GR_CONF_FILE_NAME: textwrap.dedent(f"""
            type: fragment_score
            table:
                filename: data.mem
            scores:
                - id: score
                  type: float
                  name: score
                  histogram: {histogram}
        """),
        "data.mem": convert_to_tab_separated("""
            chrom pos_begin pos_end score
            1     10        20      0.1
        """),
    })
    with pytest.raises(ValueError, match="Invalid configuration"):
        build_score_from_resource(res)


#: The score's id, deep enough to look like a real one and distinctive
#: enough that finding it in a refusal means something (a single-resource
#: fixture would give it an EMPTY id, which every message matches).
A_SCORE_GROUP, A_SCORE_NAME = "scores", "score1567"
A_SCORE_ID = f"{A_SCORE_GROUP}/{A_SCORE_NAME}"

#: A config block that satisfies the schema, for the rows that break the
#: other one.
A_VALID_TABLE_BLOCK = "table:\n    filename: data.tsv\n"
A_VALID_SCORES_BLOCK = (
    "scores:\n"
    "    - id: score\n"
    "      type: float\n"
    "      name: score\n"
)


#: The score kinds that share the genomic score config.  Each validates
#: with a resource config model (gain#2573, gain#2574).
KINDS_WITH_A_MODEL = ("position_score", "allele_score", "fragment_score")


@pytest.mark.parametrize("score_type", KINDS_WITH_A_MODEL)
@pytest.mark.parametrize(
    ("table_block", "scores_block", "expected_error"), [
    # A `table` block with no `filename`: the one key in it the table
    # builder cannot do without.
    pytest.param(
        "table:\n    format: tsv\n",
        A_VALID_SCORES_BLOCK,
        "table.filename: Field required",
        id="no-filename-under-table"),
    # No `table` block at all -- a case of its own, since a config with
    # no block cannot prove the rule for the key inside it.
    pytest.param(
        "",
        A_VALID_SCORES_BLOCK,
        "table: Field required",
        id="no-table-block"),
    # A `scores` entry with no `id`, which the score definitions are keyed
    # by.
    pytest.param(
        A_VALID_TABLE_BLOCK,
        "scores:\n"
        "    - type: float\n"
        "      column_name: score\n",
        "scores.0.id: Field required",
        id="no-score-id"),
])
def test_a_score_config_outside_its_schema_is_refused(
    score_type: str, table_block: str, scores_block: str,
    expected_error: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A score without the keys the runtime reads unconditionally is refused
    at construction, naming the resource, rather than failing on first use
    with a bare KeyError naming nothing."""
    resource = build_inmemory_test_repository({
        A_SCORE_GROUP: {A_SCORE_NAME: {GR_CONF_FILE_NAME: (
            f"type: {score_type}\n"
            f"{table_block}"
            f"{scores_block}"
        )}},
    }).get_resource(A_SCORE_ID)

    with pytest.raises(MalformedResourceError, match=A_SCORE_ID):
        build_score_from_resource(resource)

    # The key is named where the refusal is explained: in the log record.
    assert expected_error in caplog.text
