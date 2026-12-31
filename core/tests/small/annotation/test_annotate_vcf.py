# pylint: disable=W0621,C0114,C0116,W0212,W0613
import math
import os
import pathlib
import textwrap
from typing import Any

import gain.annotation.annotate_vcf
import numpy as np
import pysam
import pytest
import pytest_mock
from gain.annotation.annotatable import Annotatable, VCFAllele
from gain.annotation.annotate_utils import (
    produce_partfile_paths,
)
from gain.annotation.annotate_vcf import (
    _add_tasks_tabixed,
    _annotate_vcf,
    _coerce_info_value,
    _count_vcf_records,
    _VCFBatchSource,
    _VCFSource,
    _VCFWriter,
    annotate_vcf,
    cli,
)
from gain.annotation.annotation_config import AnnotatorInfo, Attribute
from gain.annotation.annotation_factory import (
    build_annotation_pipeline,
)
from gain.annotation.annotation_pipeline import (
    AnnotationPipeline,
    AttributeSpec,
    ReannotationPipeline,
)
from gain.annotation.annotator_base import AnnotatedValues, AnnotatorBase
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)
from gain.genomic_resources.testing import (
    build_http_test_protocol,
    build_inmemory_test_repository,
    convert_to_tab_separated,
    setup_denovo,
    setup_directories,
    setup_tabix,
    setup_vcf,
)
from gain.task_graph.cli_tools import TaskGraphCli
from gain.task_graph.graph import TaskGraph
from gain.testing.acgt_import import acgt_grr
from gain.utils.regions import Region

pytestmark = pytest.mark.usefixtures("clean_genomic_context")


@pytest.fixture
def acgt_annotate_grr(tmp_path: pathlib.Path) -> GenomicResourceRepo:
    score_dir = tmp_path / "acgt_gpf" / "sample_score"
    setup_denovo(
        score_dir / "data.txt",
        textwrap.dedent("""
            chrom  pos_begin  score
            chr1   10         0.1
            chr2   20         0.2
            chr3   30         0.3
        """))
    (score_dir / "genomic_resource.yaml").write_text(textwrap.dedent(
        """
        type: position_score
        table:
            filename: data.txt
        scores:
            - id: score
              type: float
              name: score
        """))
    return acgt_grr(tmp_path)


def test_count_vcf_records_counts_records(sample_vcf: pathlib.Path) -> None:
    assert _count_vcf_records(str(sample_vcf), 100) == 3


def test_count_vcf_records_caps_at_limit(sample_vcf: pathlib.Path) -> None:
    assert _count_vcf_records(str(sample_vcf), 2) == 2


def _write_vcf(path: pathlib.Path, n_records: int) -> None:
    header = textwrap.dedent("""\
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT s1
        """)
    rows = "".join(f"chr1 {10 + i} . C T . . . GT 0/1\n" for i in range(
        n_records))
    setup_vcf(path, header + rows)


@pytest.mark.grr_http
def test_annotate_vcf_aborts_on_large_input_over_http_grr(
    tmp_path: pathlib.Path,
    request: pytest.FixtureRequest,
) -> None:
    if not request.config.getoption("enable_http"):
        pytest.skip("HTTP testing not enabled (use --enable-http-testing)")

    repo_path = tmp_path / "grr_repo"
    setup_directories(repo_path, {
        "score_one": {
            "genomic_resource.yaml": textwrap.dedent("""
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
                - id: score
                  index: 3
                  type: float
            """),
        },
    })
    setup_tabix(
        repo_path / "score_one" / "data.txt.gz",
        textwrap.dedent("""
        chr1   10   10   0.1
        chr1   11   11   0.2
        """).strip(),
        seq_col=0, start_col=1, end_col=2)

    annotation_file = tmp_path / "annotation.yaml"
    annotation_file.write_text("- position_score: score_one\n")

    big_input = tmp_path / "big.vcf"
    _write_vcf(big_input, 5001)  # trips the hard limit
    small_input = tmp_path / "small.vcf"
    _write_vcf(small_input, 2)

    with build_http_test_protocol(repo_path) as http_proto:
        grr_file = tmp_path / "grr.yaml"
        grr_file.write_text(f"type: http\nurl: {http_proto.url}\n")

        # 5001 records trip the hard limit; the guard must fire before any
        # annotation work against the remote resource.
        with pytest.raises(ValueError, match=r"score_one \(http\)"):
            cli([
                str(big_input), str(annotation_file), "--grr", str(grr_file),
                "-o", str(tmp_path / "out.vcf"), "-w", str(tmp_path / "work"),
                "-j", "1",
            ])

        # --allow-remote-resources skips the guard; a small input keeps the
        # override leg from issuing thousands of network lookups.
        cli([
            str(small_input), str(annotation_file), "--grr", str(grr_file),
            "-o", str(tmp_path / "out2.vcf"), "-w", str(tmp_path / "work2"),
            "-j", "1", "--allow-remote-resources",
        ])
        assert (tmp_path / "out2.vcf").exists()


@pytest.fixture
def sample_vcf(tmp_path: pathlib.Path) -> pathlib.Path:
    filepath = tmp_path / "sample.vcf"
    setup_vcf(filepath, textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        ##contig=<ID=chr2>
        ##contig=<ID=chr3>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT mom dad prb
        chr1   10  .  C   T   .    .      .    GT     0/0 0/0 0/1
        chr2   20  .  C   T   .    .      .    GT     0/1 0/0 0/1
        chr3   30  .  C   T   .    .      .    GT     0/1 0/1 0/1
    """))
    return filepath


def test_annotate_vcf_simple(
    tmp_path: pathlib.Path,
    acgt_annotate_grr: GenomicResourceRepo,
    sample_vcf: pathlib.Path,
) -> None:
    out_path = tmp_path / "out.vcf"
    work_dir = tmp_path / "work_dir"
    pipeline_config = [
        {"position_score": "sample_score"},
    ]

    _annotate_vcf(
        str(out_path),
        pipeline_config,
        acgt_annotate_grr.definition,
        None,
        {
            "input": str(sample_vcf),
            "reannotate": "",
            "work_dir": str(work_dir),
            "batch_size": 0,
            "region_size": 1,
            "allow_repeated_attributes": False,
            "full_reannotation": False,
            "keep_parts": False,
        },
    )

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_path)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2", "0.3"]


def test_annotate_vcf_simple_batch(
    tmp_path: pathlib.Path,
    acgt_annotate_grr: GenomicResourceRepo,
    sample_vcf: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    out_path = tmp_path / "out.vcf"
    work_dir = tmp_path / "work_dir"
    pipeline_config = [
        {"position_score": "sample_score"},
    ]

    spy = mocker.spy(_VCFBatchSource, "__init__")

    _annotate_vcf(
        str(out_path),
        pipeline_config,
        acgt_annotate_grr.definition,
        None,
        {
            "input": str(sample_vcf),
            "reannotate": "",
            "work_dir": str(work_dir),
            "batch_size": 1,
            "region_size": 3_000_000,
            "allow_repeated_attributes": False,
            "full_reannotation": False,
            "keep_parts": False,
        },
    )

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_path)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2", "0.3"]

    # assert correct batch size was actually passed to the reader
    assert len(spy.call_args.args) == 2
    assert spy.call_args.kwargs["batch_size"] == 1


def test_basic_vcf(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def test_annotate_vcf_non_splittable_forces_sequential(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"  # plaintext, no tabix index -> no split
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    process_graph = mocker.patch(
        "gain.task_graph.cli_tools.TaskGraphCli.process_graph")

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 5,  # must be overridden to 1 because input can't be split
        ]
    ])

    process_graph.assert_called_once()
    assert process_graph.call_args.kwargs["jobs"] == 1


def test_annotate_vcf_cli_runs_in_work_dir_and_restores_cwd(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "work"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    real_process_graph = TaskGraphCli.process_graph
    captured_cwd: dict[str, str] = {}

    def _spy(task_graph: Any, **kwargs: Any) -> bool:
        captured_cwd["value"] = os.getcwd()
        return real_process_graph(task_graph, **kwargs)

    mocker.patch.object(TaskGraphCli, "process_graph", side_effect=_spy)

    cwd_before = os.getcwd()
    cli([
        str(a) for a in [
            in_file, annotation_file, "--grr", grr_file, "-o", out_file,
            "-w", work_dir, "-j", 1,
        ]
    ])

    assert os.path.realpath(captured_cwd["value"]) == \
        os.path.realpath(work_dir)
    assert os.getcwd() == cwd_before


def test_annotate_vcf_splittable_keeps_jobs(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"  # tabixed -> splittable
    out_file = tmp_path / "out.vcf.gz"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    process_graph = mocker.patch(
        "gain.task_graph.cli_tools.TaskGraphCli.process_graph")

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 5,  # splittable input must keep the user's -j untouched
        ]
    ])

    process_graph.assert_called_once()
    assert process_graph.call_args.kwargs["jobs"] == 5


def test_annotate_vcf_cli_preserves_bgz_output(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """`-o out.bgz` produces a .bgz VCF output, not .gz (regression for #54)."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.bgz"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"
    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file, annotation_file, "--grr", grr_file,
            "-o", out_file, "-w", tmp_path / "work", "-j", 1,
        ]
    ])

    assert out_file.exists()
    assert (tmp_path / "out.vcf.bgz.tbi").exists()
    assert not (tmp_path / "out.vcf.gz").exists()
    with pysam.VariantFile(str(out_file)) as vcf:
        assert len(list(vcf.fetch())) == 2


def test_annotate_vcf_cli_removes_uncompressed_working_file(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """A compressed output leaves no uncompressed working file (#61).

    The task-graph framework does not auto-delete intermediate files, so
    _tabix_compress must remove the uncompressed working file (out.vcf)
    after producing out.vcf.bgz, mirroring annotate_tabular.
    """
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.bgz"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"
    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file, annotation_file, "--grr", grr_file,
            "-o", out_file, "-w", tmp_path / "work", "-j", 1,
        ]
    ])

    assert out_file.exists()
    assert not (tmp_path / "out.vcf").exists()


def test_batch(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        ##contig=<ID=chr2>
        ##contig=<ID=chr3>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr2   33  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr2   34  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr3   43  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr3   44  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--batch-size", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2", "0.3", "0.4", "0.5", "0.6"]


def _run_vcf_cli(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    *extra_args: str,
) -> list[str]:
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    setup_vcf(in_file, textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """))
    cli([
        str(in_file),
        str(annotate_directory_fixture / "annotation.yaml"),
        "--grr", str(annotate_directory_fixture / "grr.yaml"),
        "-o", str(out_file),
        "-w", str(tmp_path / "work"),
        "-j", "1",
        *extra_args,
    ])
    with pysam.VariantFile(str(out_file)) as vcf_file:
        return [v.info["score"][0] for v in vcf_file.fetch()]


def test_cli_without_batch_size_annotates_in_batches_of_10000(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    source_spy = mocker.spy(_VCFBatchSource, "__init__")
    batch_spy = mocker.spy(AnnotationPipeline, "batch_annotate")

    result = _run_vcf_cli(annotate_directory_fixture, tmp_path)

    assert result == ["0.1", "0.2"]
    assert source_spy.call_count == 1
    assert source_spy.call_args.kwargs["batch_size"] == 10_000
    assert batch_spy.call_count >= 1


def test_cli_batch_size_zero_annotates_one_allele_at_a_time(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    source_spy = mocker.spy(_VCFBatchSource, "__init__")
    batch_spy = mocker.spy(AnnotationPipeline, "batch_annotate")
    annotate_spy = mocker.spy(AnnotationPipeline, "annotate")

    result = _run_vcf_cli(
        annotate_directory_fixture, tmp_path, "--batch-size", "0")

    assert result == ["0.1", "0.2"]
    assert source_spy.call_count == 0
    assert batch_spy.call_count == 0
    assert annotate_spy.call_count == 2


def test_multiallelic_vcf(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T,A   .    .      .
        chr1   24  .  C   A,G   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_multiallelic.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    result = []
    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"] for vcf in vcf_file.fetch()]
    assert result == [("0.1", "0.2"), ("0.3", "0.4")]


def test_vcf_multiple_chroms(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        ##contig=<ID=chr2>
        ##contig=<ID=chr3>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr2   33  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr2   34  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr3   43  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr3   44  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    out_file_tbi = tmp_path / "out.vcf.gz.tbi"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            # keep the work dir so the leftover-parts assertion can inspect it
            "--keep-work-dir",
        ]
    ])

    result = []
    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2",
                      "0.3", "0.4",
                      "0.5", "0.6"]
    assert os.path.exists(out_file_tbi)
    leftover = set(os.listdir(work_dir)) - {".task-log", ".task-status"}
    assert all(
        os.path.isdir(os.path.join(work_dir, d))
        and not os.listdir(os.path.join(work_dir, d))
        for d in leftover
    ), f"Unexpected non-empty entries in work_dir: {leftover}"


def test_annotate_vcf_float_precision(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr4>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr4   53  .  C   T   .    .      .    GT     0/1 0/0 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.123"]


def test_annotate_vcf_internal_attributes(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_internal_attributes.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert "score_1" in vcf_file.header.info
        assert "score_4" not in vcf_file.header.info
        for rec in vcf_file.fetch():
            assert "score_1" in rec.info
            assert "score_4" not in rec.info


def test_annotate_vcf_forbidden_symbol_replacement(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   A   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   25  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_forbidden_symbols.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["a|b", "c|d", "e_f"]


def test_annotate_vcf_none_values(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A,G,T   .    .      .
        chr1   25  .  C   C,T   .    .      .
        chr1   26  .  C   G   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_multiallelic.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        variants = [*vcf_file.fetch()]
    assert variants[0].info["score"] == ("0.1",)
    assert variants[1].info["score"] == ("0.3", "0.4", ".")
    assert "score" not in variants[2].info
    assert "score" not in variants[3].info


def test_vcf_description_with_quotes(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   A   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   25  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_quotes_in_description.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
        ]
    ])

    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        info = vcf_file.header.info
    assert info["score"].description == \
        'The \\"phastCons\\" computed over the tree of 100 verterbrate species'


def test_annotate_vcf_repeated_attributes(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_repeated_attributes.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--allow-repeated-attributes",
        ]
    ])

    result = []
    # pylint: disable=no-member
    with pysam.VariantFile(str(out_file)) as vcf_file:
        for vcf in vcf_file.fetch():
            result.extend([
                vcf.info["score_A0"][0],
                vcf.info["score_A1"][0],
            ])
    assert result == ["0.1", "0.101", "0.2", "0.201"]


def test_produce_partfile_paths() -> None:
    regions = [Region("chr1", 0, 1000),
               Region("chr1", 1000, 2000),
               Region("chr1", 2000, 3000)]
    expected_output = [
        "work_dir/output/input.vcf_annotation_chr1_0_1000",
        "work_dir/output/input.vcf_annotation_chr1_1000_2000",
        "work_dir/output/input.vcf_annotation_chr1_2000_3000",
    ]
    # relative input file path
    assert produce_partfile_paths(
        "src/input.vcf", regions, "work_dir/output",
    ) == expected_output
    # absolute input file path
    assert produce_partfile_paths(
        "/home/user/src/input.vcf", regions, "work_dir/output",
    ) == expected_output


def test_add_tasks_tabixed_rejects_uncompressed_output_path() -> None:
    """``_add_tasks_tabixed`` must reject an ``output_path`` with no
    compression suffix.

    Regression for iossifovlab/gain#62: without the suffix the derived
    ``working_path`` equals ``output_path``, so the compress task would
    ``tabix_compress(out, out, force=True)`` and truncate the file in place.
    Make the precondition explicit so a future caller can't silently
    trigger data loss.
    """
    with pytest.raises(AssertionError, match="compression suffix"):
        _add_tasks_tabixed(
            args={},
            task_graph=TaskGraph(),
            output_path="out.vcf",
            pipeline_config=[],
            grr_definition={},
        )


def test_vcf_source_missing_alts(
    tmp_path: pathlib.Path,
) -> None:
    vcf_path = tmp_path / "data.vcf"
    setup_vcf(vcf_path, """
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   .   .    .      .    GT     0/0 0/1 0/0
        chr1   25  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    with _VCFSource(str(vcf_path)) as source:
        result = list(source.fetch())
        assert len(result) == 2
        assert result[0].annotations[0].annotatable == \
            VCFAllele("chr1", 23, "C", "T")
        assert result[1].annotations[0].annotatable == \
            VCFAllele("chr1", 25, "C", "A")


def test_cli_nonexistent_input_file(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    root_path = annotate_directory_fixture
    in_file = root_path / "blabla_does_not_exist_input.vcf"
    out_file = tmp_path / "out.vcf"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    with pytest.raises(
        ValueError,
        match=r"blabla_does_not_exist_input.vcf does not exist!",
    ):
        cli([
            str(a) for a in [
                in_file,
                annotation_file,
                "--grr", grr_file,
                "-o", out_file,
                "-w", work_dir,
                "-j", 1,
            ]
        ])


def test_writer_does_not_omit_literal_zeros_from_info(
    sample_vcf: pathlib.Path,
) -> None:
    attributes = [
        Attribute("score_1", "source_number",
                      internal=False),
    ]

    with pysam.VariantFile(str(sample_vcf)) as vcf:
        variant = next(vcf.fetch())

    variant.header.info.add("score_1", "A", "String", "blabla")

    _VCFWriter._update_variant(
        variant,
        [{"score_1": 0}],
        attributes,
        [],
    )

    assert variant.info["score_1"] == ("0",)


def test_writer_does_not_write_empty_values_into_info(
    sample_vcf: pathlib.Path,
) -> None:
    """An empty string is no value; a false flag is one, spelled ``no``
    (gain#1222, ADR 0026)."""
    attributes = [
        Attribute("score_1", "source_string",
                      internal=False),
        Attribute("score_2", "source_bool",
                      internal=False),
    ]

    with pysam.VariantFile(str(sample_vcf)) as vcf:
        variant = next(vcf.fetch())

    variant.header.info.add("score_1", "A", "String", "blabla")
    variant.header.info.add("score_2", "A", "String", "blabla")

    _VCFWriter._update_variant(
        variant,
        [{"score_1": "", "score_2": False}],
        attributes,
        [],
    )

    assert "score_1" not in variant.info
    assert variant.info["score_2"] == ("no",)


def test_vcf_region_boundary(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   1   .  C   A   .    .      .    GT     0/1 0/0 0/0
        chr1   2   .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   3   .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   4   .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   5   .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   6   .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   7   .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_quotes_in_description.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--region-size", "2",
        ]
    ])

    variants = 0
    with pysam.VariantFile(str(out_file)) as vcf_file:
        for _ in vcf_file.fetch():
            variants += 1
    assert variants == 7


def test_vcf_keep_parts(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch(
        "gain.annotation.annotate_utils."
        "get_chromosome_length_tabix",
        return_value=47,
    )

    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        ##contig=<ID=chr2>
        ##contig=<ID=chr3>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr2   33  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr2   34  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr3   43  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr3   44  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    out_file_tbi = tmp_path / "out.vcf.gz.tbi"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--keep-parts",
        ]
    ])

    assert os.path.exists(out_file)
    assert os.path.exists(out_file_tbi)
    expected = {
        ".task-log",
        ".task-status",
        "in.vcf.gz_annotation_chr1_1_47",
        "in.vcf.gz_annotation_chr2_1_47",
        "in.vcf.gz_annotation_chr3_1_47",
    }
    actual = set(os.listdir(work_dir))
    annotator_dirs = actual - expected
    assert all(
        os.path.isdir(os.path.join(work_dir, d))
        and not os.listdir(os.path.join(work_dir, d))
        for d in annotator_dirs
    ), f"Unexpected non-empty entries in work_dir: {annotator_dirs}"
    assert expected.issubset(actual)


def test_vcf_cross_region_boundary(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF    ALT  QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   1   .  CAAAA  C    .    .      .    GT     0/1 0/0 0/0
        chr1   2   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   3   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   4   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   5   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   6   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   7   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_quotes_in_description.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--region-size", "2",
        ]
    ])

    variants = 0
    with pysam.VariantFile(str(out_file)) as vcf_file:
        for _ in vcf_file.fetch():
            variants += 1
    assert variants == 7


def test_annotate_vcf_no_regions(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF    ALT  QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   1   .  CAAAA  C    .    .      .    GT     0/1 0/0 0/0
        chr1   2   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   3   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   4   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   5   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   6   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
        chr1   7   .  CAAAA  C    .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    work_dir = tmp_path / "output"
    annotation_file = root_path / "annotation_quotes_in_description.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    spy = mocker.spy(gain.annotation.annotate_vcf, "_annotate_vcf")
    cli([
        str(a) for a in [
            in_file,
            annotation_file,
            "--grr", grr_file,
            "-o", out_file,
            "-w", work_dir,
            "-j", 1,
            "--region-size", "0",
        ]
    ])

    assert spy.call_count == 1


def test_annotate_vcf_version_report(
    capsys: pytest.CaptureFixture,
) -> None:
    capsys.readouterr()

    with pytest.raises(SystemExit):
        cli(["--version"])

    out, _err = capsys.readouterr()
    assert out.startswith("GAIn version: ")


def _build_annotate_vcf_args(**overrides: Any) -> dict[str, Any]:
    """Build args dict for annotate_vcf function with sensible defaults."""
    defaults = {
        "batch_size": 0,
    }
    defaults.update(overrides)
    return defaults


def test_annotate_vcf_function_basic(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with basic VCF data."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
    )

    # Verify output
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [v.info["score"][0] for v in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def test_annotate_vcf_function_preserves_bgz_output(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """The library annotate_vcf() honors an explicit .bgz output."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf.bgz"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline = build_annotation_pipeline(
        [{"position_score": "one"}], grr, work_dir=tmp_path)
    args = _build_annotate_vcf_args()

    annotate_vcf(str(in_file), pipeline, str(out_file), args)

    assert out_file.exists()
    assert not (tmp_path / "out.vcf.gz").exists()
    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert len(list(vcf_file.fetch())) == 2


def test_annotate_vcf_function_with_batch_mode(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    """Test annotate_vcf function with batch processing."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    spy = mocker.spy(_VCFBatchSource, "__init__")

    # Test annotate_vcf function with batch mode
    args = _build_annotate_vcf_args(batch_size=10)

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
    )

    # Verify output
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [v.info["score"][0] for v in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]

    # Verify batch mode was used
    assert len(spy.call_args.args) == 2
    assert spy.call_args.kwargs["batch_size"] == 10


def test_annotate_vcf_function_without_batch_size_uses_batches_of_10000(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    """An args dict without batch_size annotates in batches of 10,000."""
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"
    setup_vcf(in_file, textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        chr1   23  .  C   T   .    .      .
        chr1   24  .  C   A   .    .      .
    """))
    grr = build_genomic_resource_repository(
        file_name=str(annotate_directory_fixture / "grr.yaml"))
    pipeline = build_annotation_pipeline(
        [{"position_score": "one"}], grr, work_dir=tmp_path)
    spy = mocker.spy(_VCFBatchSource, "__init__")

    annotate_vcf(
        str(in_file), pipeline, str(out_file), {"work_dir": str(tmp_path)})

    assert spy.call_count == 1
    assert spy.call_args.kwargs["batch_size"] == 10_000
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [v.info["score"][0] for v in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def test_annotate_vcf_function_with_region(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with region parameter."""
    # Note: Region filtering requires indexed VCF
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
        chr1   50  .  G   C   .    .      .    GT     0/1 0/0 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    # Create indexed VCF file
    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function with region
    # Should only annotate positions 23-30
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
        region=Region("chr1", 1, 30),
    )

    # Verify output - position 50 should be excluded
    with pysam.VariantFile(str(tmp_path / "out.vcf.gz")) as vcf_file:
        result = [(v.pos, v.info["score"][0]) for v in vcf_file.fetch()]
    assert len(result) == 2
    assert result == [(23, "0.1"), (24, "0.2")]


def test_annotate_vcf_function_with_attributes_to_delete(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with attributes_to_delete parameter."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##INFO=<ID=old_score,Number=1,Type=Float,Description="Old score">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      old_score=999    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      old_score=888    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function with attributes to delete
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
        attributes_to_delete=["old_score"],
    )

    # Verify output - old_score should be removed
    with pysam.VariantFile(str(out_file)) as vcf_file:
        for variant in vcf_file.fetch():
            assert "old_score" not in variant.info
            assert "score" in variant.info


def test_annotate_vcf_function_multiallelic(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with multiallelic variants."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T,A .    .      .    GT     0/1 0/0 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content)

    # Build pipeline with allele score
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"allele_score": "two"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
    )

    # Verify output - should have two scores for two alleles
    with pysam.VariantFile(str(out_file)) as vcf_file:
        for variant in vcf_file.fetch():
            assert "score" in variant.info
            # Multiallelic should have list of scores
            scores = variant.info["score"]
            assert len(scores) == 2


def test_annotate_vcf_function_with_compressed_input(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with compressed input file."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)

    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf"

    grr_file = root_path / "grr.yaml"

    # Create compressed input file
    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function with compressed input
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
    )

    # Verify output was compressed
    assert (tmp_path / "out.vcf.gz").exists()

    # Verify content
    with pysam.VariantFile(str(tmp_path / "out.vcf.gz")) as vcf_file:
        result = [v.info["score"][0] for v in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def test_annotate_vcf_function_with_compressed_input_output(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test annotate_vcf function with compressed input file."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)

    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"

    grr_file = root_path / "grr.yaml"

    # Create compressed input file
    setup_vcf(in_file, in_content)

    # Build pipeline
    grr = build_genomic_resource_repository(file_name=str(grr_file))
    pipeline_config = [
        {"position_score": "one"},
    ]
    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        work_dir=tmp_path,
    )

    # Test annotate_vcf function with compressed input
    args = _build_annotate_vcf_args()

    annotate_vcf(
        str(in_file),
        pipeline,
        str(out_file),
        args,
    )

    # Verify output was compressed
    assert (tmp_path / "out.vcf.gz").exists()

    # Verify content
    with pysam.VariantFile(str(tmp_path / "out.vcf.gz")) as vcf_file:
        result = [v.info["score"][0] for v in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def test_annotate_vcf_cli_csi_input_produces_csi_output(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """A .csi-indexed input must produce a .csi output index, not .tbi."""
    in_content = textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
        chr1   23  .  C   T   .    .      .    GT     0/1 0/0 0/0
        chr1   24  .  C   A   .    .      .    GT     0/0 0/1 0/0
    """)
    root_path = annotate_directory_fixture
    in_file = tmp_path / "in.vcf.gz"
    out_file = tmp_path / "out.vcf.gz"
    annotation_file = root_path / "annotation.yaml"
    grr_file = root_path / "grr.yaml"

    setup_vcf(in_file, in_content, csi=True)

    cli([
        str(a) for a in [
            in_file, annotation_file, "--grr", grr_file,
            "-o", out_file, "-w", tmp_path / "work", "-j", 1,
        ]
    ])

    assert out_file.exists()
    assert (tmp_path / "out.vcf.gz.csi").exists()
    assert not (tmp_path / "out.vcf.gz.tbi").exists()
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [vcf.info["score"][0] for vcf in vcf_file.fetch()]
    assert result == ["0.1", "0.2"]


def _overflow_vcf(
    tmp_path: pathlib.Path, declared_type: str, n_records: int,
) -> pathlib.Path:
    """Write an input VCF that declares ``score`` and carries an old value."""
    header = textwrap.dedent(f"""
        ##fileformat=VCFv4.2
        ##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
        ##INFO=<ID=score,Number=A,Type={declared_type},Description="Score">
        ##contig=<ID=chr1>
        #CHROM POS ID REF ALT QUAL FILTER INFO FORMAT m1  d1  c1
    """)
    rows = "".join(
        f"chr1   {23 + idx}  .  C   T   .    .      score=7"
        "    GT     0/1 0/0 0/0\n"
        for idx in range(n_records))
    in_file = tmp_path / "in.vcf"
    setup_vcf(in_file, header + rows)
    return in_file


def _annotate_with_scores(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    in_file: pathlib.Path,
    values: list[Any],
    mocker: pytest_mock.MockerFixture,
    *,
    batch_size: int,
) -> pathlib.Path:
    """Run annotate_vcf with an annotator that yields ``values`` as score."""
    out_file = tmp_path / "out.vcf"
    grr = build_genomic_resource_repository(
        file_name=str(annotate_directory_fixture / "grr.yaml"))
    pipeline = build_annotation_pipeline(
        [{"position_score": "one"}], grr, work_dir=tmp_path)
    remaining = iter(values)
    mocker.patch.object(
        pipeline, "annotate",
        side_effect=lambda *_args, **_kwargs: {"score": next(remaining)})
    mocker.patch.object(
        pipeline, "batch_annotate",
        side_effect=lambda annotatables, **_kwargs: [
            {"score": next(remaining)} for _ in annotatables])
    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))
    return out_file


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_integer_overflow_writes_missing_value(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    batch_size: int,
) -> None:
    values = [2**31, 2**40, float("inf"), 1.5, 5, 2**31 - 1]
    in_file = _overflow_vcf(tmp_path, "Integer", len(values))

    out_file = _annotate_with_scores(
        annotate_directory_fixture, tmp_path, in_file, values, mocker,
        batch_size=batch_size)

    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert vcf_file.header.info["score"].type == "Integer"
        result = [rec.info["score"] for rec in vcf_file.fetch()]
    assert result == [
        (None,), (None,), (None,), (None,), (5,), (2**31 - 1,)]


def test_annotate_vcf_float_declaration_writes_inf(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_file = _overflow_vcf(tmp_path, "Float", 3)

    out_file = _annotate_with_scores(
        annotate_directory_fixture, tmp_path, in_file,
        [float("inf"), float("-inf"), 3], mocker, batch_size=0)

    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert vcf_file.header.info["score"].type == "Float"
        result = [rec.info["score"][0] for rec in vcf_file.fetch()]
    assert result == [float("inf"), float("-inf"), 3.0]


def test_annotate_vcf_overflow_warns_once_per_attribute(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    values = [2**31, 2**40, float("inf"), 1.5]
    in_file = _overflow_vcf(tmp_path, "Integer", len(values))

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        _annotate_with_scores(
            annotate_directory_fixture, tmp_path, in_file, values, mocker,
            batch_size=0)

    warnings = [
        rec for rec in caplog.records
        if rec.name == "annotate_vcf" and "score" in rec.getMessage()]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "Integer" in message
    assert str(2**31) in message


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_integer_declaration_writes_integral_floats(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
    batch_size: int,
) -> None:
    values = [5.0, np.float32(6.0), np.int64(7), np.float64(8.0)]
    in_file = _overflow_vcf(tmp_path, "Integer", len(values))

    out_file = _annotate_with_scores(
        annotate_directory_fixture, tmp_path, in_file, values, mocker,
        batch_size=batch_size)

    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [rec.info["score"] for rec in vcf_file.fetch()]
    assert result == [(5,), (6,), (7,), (8,)]


def test_annotate_vcf_float_declaration_huge_int_writes_missing_value(
    annotate_directory_fixture: pathlib.Path,
    tmp_path: pathlib.Path,
    mocker: pytest_mock.MockerFixture,
) -> None:
    in_file = _overflow_vcf(tmp_path, "Float", 2)

    out_file = _annotate_with_scores(
        annotate_directory_fixture, tmp_path, in_file,
        [10**400, 2.5], mocker, batch_size=0)

    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [rec.info["score"] for rec in vcf_file.fetch()]
    assert result == [(None,), (2.5,)]


@pytest.mark.parametrize(("value", "info_type", "expected"), [
    (5, "Integer", (True, 5)),
    (2**31 - 1, "Integer", (True, 2**31 - 1)),
    (-(2**31) + 1, "Integer", (True, -(2**31) + 1)),
    (-(2**31), "Integer", (False, None)),
    (2**31, "Integer", (False, None)),
    (1.5, "Integer", (False, None)),
    (float("inf"), "Integer", (False, None)),
    (float("nan"), "Integer", (False, None)),
    (5.0, "Integer", (True, 5)),
    (-3.0, "Integer", (True, -3)),
    (2.0**31, "Integer", (False, None)),
    (np.float64(5.0), "Integer", (True, 5)),
    (np.float32(5.0), "Integer", (True, 5)),
    (np.float32(1.5), "Integer", (False, None)),
    (np.int64(5), "Integer", (True, 5)),
    (np.int64(2**40), "Integer", (False, None)),
    (10**400, "Float", (False, None)),
    (np.float32(1.5), "Float", (True, 1.5)),
    (np.int64(5), "Float", (True, 5.0)),
    ("5", "Integer", (False, None)),
    ("1.5", "Float", (False, None)),
    (True, "Integer", (False, None)),
    (2**40, "Float", (True, float(2**40))),
    (1.5, "Float", (True, 1.5)),
    (float("inf"), "Float", (True, float("inf"))),
    (float("-inf"), "Float", (True, float("-inf"))),
    (None, "Integer", (True, None)),
    (None, "Float", (True, None)),
    ("text", "String", (True, "text")),
])
def test_coerce_info_value(
    value: Any, info_type: str, expected: tuple[bool, Any],
) -> None:
    assert _coerce_info_value(value, info_type) == expected


def test_coerce_info_value_nan_float_fits() -> None:
    fits, converted = _coerce_info_value(float("nan"), "Float")

    assert fits is True
    assert math.isnan(converted)


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_drops_old_string_value_when_new_one_is_missing(
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    grr = build_inmemory_test_repository({
        "fragments": {
            "genomic_resource.yaml": textwrap.dedent("""
                type: fragment_score
                table:
                  filename: data.mem
                scores:
                - id: collection
                  name: collection
                  type: str
            """),
            "data.mem": convert_to_tab_separated("""
                chrom  pos_begin  pos_end  collection
                1      10         20       SSC
            """),
        },
    })
    pipeline = build_annotation_pipeline(
        [{"fragment_score": {
            "resource_id": "fragments", "attributes": ["count"]}}],
        grr, work_dir=tmp_path)
    in_file = tmp_path / "in.vcf"
    setup_vcf(in_file, textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##INFO=<ID=count,Number=A,Type=String,Description="Old count">
        ##contig=<ID=1>
        ##contig=<ID=9>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        1      15  .  C   T   .    .      count=7
        9      15  .  C   T   .    .      count=7
    """))
    out_file = tmp_path / "out.vcf"

    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))

    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [
            (rec.chrom, rec.info.get("count")) for rec in vcf_file.fetch()]
    assert result == [("1", ("1",)), ("9", None)]


@pytest.fixture
def single_score_grr() -> GenomicResourceRepo:
    """A position score with one value, at 1:15."""
    return build_inmemory_test_repository({
        "score": {
            "genomic_resource.yaml": textwrap.dedent("""
                type: position_score
                table:
                  filename: data.mem
                scores:
                - id: s
                  name: s
                  type: float
            """),
            "data.mem": convert_to_tab_separated("""
                chrom  pos_begin  s
                1      15         0.5
            """),
        },
    })


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_reannotation_drops_a_rerun_value_that_is_now_missing(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    # The score annotator is the same in both pipelines.  It runs again
    # because it reads the annotatable of the changed mapping, and the
    # score has no contig 9.
    rerun = {"position_score": {
        "resource_id": "score",
        "input_annotatable": "mapped",
        "attributes": [{"source": "s", "name": "rerun"}]}}

    def build_pipeline(contig: str) -> AnnotationPipeline:
        mapping = {"chrom_mapping": {
            "mapping": {"1": contig},
            "attributes": [{
                "source": "renamed_chromosome", "name": "mapped",
                "internal": True}]}}
        return build_annotation_pipeline(
            [mapping, rerun], single_score_grr, work_dir=tmp_path)

    pipeline = ReannotationPipeline(build_pipeline("9"), build_pipeline("1"))
    in_file = tmp_path / "in.vcf"
    setup_vcf(in_file, textwrap.dedent("""
        ##fileformat=VCFv4.2
        ##INFO=<ID=rerun,Number=A,Type=String,Description="Rerun">
        ##contig=<ID=1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        1      15  .  C   T   .    .      rerun=0.5
    """))
    out_file = tmp_path / "out.vcf"

    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))

    assert [entry.name for entry in pipeline.plan.computed] == ["rerun"]
    assert "rerun" not in pipeline.deleted_attributes
    with pysam.VariantFile(str(out_file)) as vcf_file:
        result = [rec.info.get("rerun") for rec in vcf_file.fetch()]
    assert result == [None]


def _score_annotator(name: str) -> dict[str, Any]:
    return {"position_score": {
        "resource_id": "score",
        "attributes": [{"source": "s", "name": name}]}}


def _reannotate_info(
    pipeline: ReannotationPipeline,
    tmp_path: pathlib.Path,
    declarations: list[str],
    alts: str,
    info: str,
    batch_size: int,
) -> pathlib.Path:
    """Reannotate one record at 1:15 and return the path of the output."""
    return _reannotate_infos(
        pipeline, tmp_path, declarations, alts, [info], batch_size)


def _reannotate_infos(
    pipeline: ReannotationPipeline,
    tmp_path: pathlib.Path,
    declarations: list[str],
    alts: str,
    infos: list[str],
    batch_size: int,
) -> pathlib.Path:
    """Reannotate one record for each info, at 1:15, 1:16 and so on."""
    in_file = _write_infos(tmp_path, declarations, alts, infos)
    out_file = tmp_path / "out.vcf"
    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))
    return out_file


def _write_infos(
    tmp_path: pathlib.Path,
    declarations: list[str],
    alts: str,
    infos: list[str],
) -> pathlib.Path:
    """Write a VCF with one record for each info, at 1:15, 1:16 and so on."""
    return _write_records(
        tmp_path, declarations, [(alts, info) for info in infos])


def _write_records(
    tmp_path: pathlib.Path,
    declarations: list[str],
    records: list[tuple[str, str]],
) -> pathlib.Path:
    """Write a VCF with one record for each ``(alts, info)``, from 1:15 on.

    The file is in Latin-1, so a non-ASCII info is not valid UTF-8.
    """
    in_file = tmp_path / "in.vcf"
    setup_vcf(in_file, "\n".join([
        "##fileformat=VCFv4.2",
        *(f'##INFO=<ID={decl},Description="Input">' for decl in declarations),
        "##contig=<ID=1>",
        "#CHROM POS ID REF ALT QUAL FILTER INFO",
        *(f"1 {pos} . C {alts} . . {info}"
          for pos, (alts, info) in enumerate(records, start=15)),
    ]))
    in_file.write_text(in_file.read_text("utf8"), "latin-1")
    return in_file


def _info_columns(vcf_path: pathlib.Path) -> list[str]:
    """Return the raw INFO column of each record."""
    return [
        line.split("\t")[7]
        for line in vcf_path.read_text("latin-1").splitlines()
        if not line.startswith("#")
    ]


def _unreadable_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the warnings about an unreadable value of ``a``."""
    return [
        rec.getMessage() for rec in caplog.records
        if "cannot read the value of INFO field a" in rec.getMessage()]


def _too_few_warnings(
    caplog: pytest.LogCaptureFixture, field: str = "a",
) -> list[str]:
    """Return the warnings about too few values of the field."""
    return [
        rec.getMessage() for rec in caplog.records
        if f"too few values for INFO field {field}" in rec.getMessage()]


@pytest.fixture
def copy_a_compute_b(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> ReannotationPipeline:
    """A reannotation that copies ``a`` and computes ``b``, 0.5 at 1:15."""
    return ReannotationPipeline(
        build_annotation_pipeline(
            [_score_annotator("a"), _score_annotator("b")],
            single_score_grr, work_dir=tmp_path),
        build_annotation_pipeline(
            [_score_annotator("a")], single_score_grr, work_dir=tmp_path))


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("number", "info_type", "alts", "copied"), [
    (".", "Float", "T", "a=0.7"),
    (".", "Float", "T,A", "a=0.7"),
    (".", "Float", "T", "a=0.5,0.25"),
    (".", "Float", "T,A", "a=0.5,0.25"),
    (".", "Integer", "T", "a=7"),
    (".", "Integer", "T,A", "a=7"),
    (".", "String", "T", "a=x"),
    (".", "String", "T,A", "a=x"),
    ("2", "Float", "T", "a=0.5,0.25"),
    ("2", "Float", "T,A", "a=0.5,0.25"),
    ("2", "Integer", "T", "a=7,8"),
    ("2", "Integer", "T,A", "a=7,8"),
    ("2", "String", "T", "a=x,y"),
    ("2", "String", "T,A", "a=x,y"),
    ("R", "Float", "T", "a=0.5,0.25"),
    ("R", "Float", "T,A", "a=0.5,0.25,0.75"),
    ("R", "Integer", "T", "a=7,8"),
    ("R", "Integer", "T,A", "a=7,8,9"),
    ("R", "String", "T", "a=x,y"),
    ("R", "String", "T,A", "a=x,y,z"),
    ("1", "Float", "T,A", "a=0.7"),
    ("1", "Integer", "T,A", "a=7"),
    ("1", "String", "T,A", "a=x"),
    ("0", "Flag", "T,A", "a"),
    ("A", "Float", "T,A", "a=."),
    ("A", "String", "T,A", "a=."),
    ("A", "Float", "T,A", "a=1"),
    ("A", "Float", "T,A", "a"),
    ("A", "Float", "T", "a"),
    ("G", "Float", "T", "a=0.5,0.25,0.75"),
    ("G", "Integer", "T,A", "a=1,2,3,4,5,6"),
    ("G", "String", "T", "a=x,y,z"),
])
def test_annotate_vcf_reannotation_keeps_the_input_value_of_a_copied_field(
    copy_a_compute_b: ReannotationPipeline,
    tmp_path: pathlib.Path,
    number: str,
    info_type: str,
    alts: str,
    copied: str,
    batch_size: int,
) -> None:
    out_file = _reannotate_info(
        copy_a_compute_b, tmp_path,
        [f"a,Number={number},Type={info_type}"], alts, copied, batch_size)

    computed = {"T": "b=0.5", "T,A": "b=0.5,0.5"}[alts]
    assert _info_columns(out_file) == [f"{copied};{computed}"]


class _ContextReader(AnnotatorBase):
    """Record the value of ``a`` that each allele has in the context."""

    def __init__(self, work_dir: pathlib.Path) -> None:
        self.seen: list[Any] = []
        super().__init__(None, AnnotatorInfo(
            "context_reader", attributes=[],
            parameters={"work_dir": str(work_dir)}))

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return {
            "read": AttributeSpec(
                source="read", value_type="str",
                description="Whether the annotator ran"),
        }

    @property
    def used_context_attributes(self) -> tuple[str, ...]:
        return ("a",)

    def _do_annotate(
        self, annotatable: Annotatable | None, context: dict[str, Any],
    ) -> AnnotatedValues:
        self.seen.append(context["a"])
        return self._every("done")


@pytest.fixture
def copy_a_read_a(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> tuple[_ContextReader, ReannotationPipeline]:
    """A reader of ``a``, and a reannotation that copies ``a`` and runs it."""
    reader = _ContextReader(tmp_path)
    pipeline_new = build_annotation_pipeline(
        [_score_annotator("a")], single_score_grr, work_dir=tmp_path)
    pipeline_new.add_annotator(reader)
    return reader, ReannotationPipeline(
        pipeline_new,
        build_annotation_pipeline(
            [_score_annotator("a")], single_score_grr, work_dir=tmp_path))


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(
    ("number", "info_type", "alts", "copied", "expected", "n_warnings"), [
        (".", "String", "T,A", "a=x,y", ("x", "y"), 0),
        (".", "String", "T,A", "a=x", ("x",), 0),
        (".", "Float", "T,A", "a=0.5,0.25", (0.5, 0.25), 0),
        (".", "Integer", "T,A", "a=7", (7,), 0),
        (".", "String", "T,A", "a", None, 0),
        (".", "String", "T,A", "a=.", None, 0),
        (".", "Float", "T,A", "a=.", None, 0),
        (".", "Integer", "T,A", "a=.", None, 0),
        ("1", "String", "T", "a=ok", "ok", 0),
        ("A", "String", "T", "a=ok", "ok", 0),
        ("2", "String", "T", "a=x,y", ("x", "y"), 0),
        ("R", "String", "T", "a=x,y", ("x", "y"), 0),
        ("1", "String", "T", "a=.", ".", 0),
        ("A", "String", "T", "a=.", ".", 0),
        ("2", "String", "T", "a=.", (".",), 0),
        ("R", "String", "T", "a=.", (".",), 0),
        ("1", "Integer", "T", "a=7", 7, 0),
        ("A", "Integer", "T", "a=7", 7, 0),
        ("2", "Integer", "T", "a=7,8", (7, 8), 0),
        ("R", "Integer", "T", "a=7,8", (7, 8), 0),
        ("1", "Integer", "T", "a=.", None, 0),
        ("A", "Integer", "T", "a=.", None, 0),
        ("A", "Float", "T,A", "a=.", None, 0),
        ("A", "Integer", "T,A", "a=.", None, 0),
        ("A", "String", "T,A", "a=.", ".", 0),
        ("A", "Character", "T,A", "a=.", ".", 0),
        ("A", "Float", "T", "a", None, 0),
        ("A", "Float", "T,A", "a", None, 0),
        ("A", "String", "T", "a", None, 0),
        ("A", "String", "T,A", "a", None, 0),
        ("2", "Integer", "T", "a=.", (None,), 0),
        ("R", "Integer", "T", "a=.", (None,), 0),
        ("0", "Flag", "T", "a", True, 0),
        ("1", "String", "T,A", "a=caf\xe9", None, 1),
        ("1", "String", "T,A", "a=\xe9", None, 1),
        ("A", "String", "T,A", "a=caf\xe9", None, 1),
        ("A", "String", "T,A", "a=\xe9", None, 1),
        ("A", "String", "T,A", "a=ok,caf\xe9", None, 1),
        ("2", "String", "T,A", "a=caf\xe9,caf\xe9", None, 1),
        ("2", "String", "T,A", "a=\xe9", None, 1),
        ("R", "String", "T,A", "a=caf\xe9,caf\xe9", None, 1),
        ("R", "String", "T,A", "a=\xe9", None, 1),
        ("3", "String", "T,A", "a=x,y,caf\xe9", None, 1),
        ("1", "Character", "T,A", "a=\xe9", None, 1),
        ("A", "Character", "T,A", "a=\xe9", None, 1),
    ])
def test_annotate_vcf_reannotation_gives_a_copied_value_to_an_annotator(
    copy_a_read_a: tuple[_ContextReader, ReannotationPipeline],
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    number: str,
    info_type: str,
    alts: str,
    copied: str,
    expected: Any,
    n_warnings: int,
    batch_size: int,
) -> None:
    reader, pipeline = copy_a_read_a

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _reannotate_info(
            pipeline, tmp_path,
            [f"a,Number={number},Type={info_type}"], alts, copied, batch_size)

    n_alleles = len(alts.split(","))
    assert reader.seen == [expected] * n_alleles
    read = ",".join(["done"] * n_alleles)
    assert _info_columns(out_file) == [f"{copied};read={read}"]
    assert len(_unreadable_warnings(caplog)) == n_warnings
    assert _too_few_warnings(caplog) == []


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(
    ("info_type", "alts", "copied", "expected", "n_too_few"), [
        ("String", "T,A", "a=x,y", ["x", "y"], 0),
        ("Float", "T,A", "a=1,2", [1.0, 2.0], 0),
        ("Float", "T,A,G", "a=1,2", [1.0, 2.0, None], 1),
        ("Float", "T,A,G", "a=1,.", [1.0, None, None], 1),
        ("Float", "T,A,G", "a=.,.", [None, None, None], 1),
        ("String", "T,A,G", "a=.,.", [".", ".", None], 1),
    ])
def test_annotate_vcf_reannotation_gives_each_allele_its_number_a_value(
    copy_a_read_a: tuple[_ContextReader, ReannotationPipeline],
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    info_type: str,
    alts: str,
    copied: str,
    expected: list[Any],
    n_too_few: int,
    batch_size: int,
) -> None:
    reader, pipeline = copy_a_read_a

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _reannotate_info(
            pipeline, tmp_path,
            [f"a,Number=A,Type={info_type}"], alts, copied, batch_size)

    assert reader.seen == expected
    read = ",".join(["done"] * len(expected))
    assert _info_columns(out_file) == [f"{copied};read={read}"]
    assert len(_too_few_warnings(caplog)) == n_too_few
    assert _unreadable_warnings(caplog) == []


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_reannotation_warns_once_about_too_few_values(
    copy_a_read_a: tuple[_ContextReader, ReannotationPipeline],
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    batch_size: int,
) -> None:
    reader, pipeline = copy_a_read_a

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        _reannotate_infos(
            pipeline, tmp_path,
            ["a,Number=A,Type=Float"], "T,A", ["a=1", "a=1"], batch_size)

    assert reader.seen == [1.0, None, 1.0, None]
    warnings = _too_few_warnings(caplog)
    assert len(warnings) == 1
    assert "INFO field a at 1:15;" in warnings[0]
    assert _unreadable_warnings(caplog) == []


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_reannotation_warns_about_too_few_values_of_each_field(
    copy_a_compute_b: ReannotationPipeline,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    batch_size: int,
) -> None:
    with caplog.at_level("WARNING", logger="annotate_vcf"):
        _reannotate_info(
            copy_a_compute_b, tmp_path,
            ["a,Number=A,Type=Float", "c,Number=A,Type=Float"],
            "T,A", "a=1;c=1", batch_size)

    assert len(_too_few_warnings(caplog, "a")) == 1
    assert len(_too_few_warnings(caplog, "c")) == 1


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("infos", "expected"), [
    (["a=caf\xe9", "a=x"], [None, None, "x", None]),
    (["a=x", "a=caf\xe9"], ["x", None, None, None]),
])
def test_annotate_vcf_reannotation_warns_about_each_problem_of_a_field(
    copy_a_read_a: tuple[_ContextReader, ReannotationPipeline],
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    infos: list[str],
    expected: list[Any],
    batch_size: int,
) -> None:
    reader, pipeline = copy_a_read_a

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        _reannotate_infos(
            pipeline, tmp_path,
            ["a,Number=A,Type=String"], "T,A", infos, batch_size)

    assert reader.seen == expected
    assert len(_unreadable_warnings(caplog)) == 1
    assert len(_too_few_warnings(caplog)) == 1


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("info_type", "alts", "info"), [
    ("Float", "T", "a=0.5,0.25,0.75"),
    ("Float", "T,A", "a=0.5,0.25,0.75,1.5,2.5,3.5"),
    ("Integer", "T", "a=1,2,3"),
    ("Integer", "T,A", "a=1,2,3,4,5,6"),
    ("String", "T", "a=u,v,w"),
    ("String", "T,A", "a=u,v,w,x,y,z"),
    ("Float", "T", "a=."),
    ("Integer", "T,A", "a=."),
    ("String", "T", "a=."),
    ("Float", "T,A", "a"),
    ("Integer", "T", "a"),
    ("String", "T,A", "a"),
])
def test_annotate_vcf_keeps_the_input_value_of_a_number_g_field(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    info_type: str,
    alts: str,
    info: str,
    batch_size: int,
) -> None:
    pipeline = build_annotation_pipeline(
        [_score_annotator("b")], single_score_grr, work_dir=tmp_path)
    in_file = _write_infos(
        tmp_path, [f"a,Number=G,Type={info_type}"], alts, [info])
    out_file = tmp_path / "out.vcf"

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        annotate_vcf(
            str(in_file), pipeline, str(out_file),
            _build_annotate_vcf_args(batch_size=batch_size))

    computed = {"T": "b=0.5", "T,A": "b=0.5,0.5"}[alts]
    assert _info_columns(out_file) == [f"{info};{computed}"]
    assert _unreadable_warnings(caplog) == []


def test_vcf_source_gives_none_for_a_number_g_field(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    in_file = _write_infos(
        tmp_path, ["a,Number=G,Type=Integer"], "T,A", ["a=1,2,3,4,5,6"])

    with caplog.at_level("WARNING", logger="annotate_vcf"), \
            _VCFSource(str(in_file)) as source:
        records = list(source.fetch())

    contexts = [
        annotation.context
        for record in records for annotation in record.annotations]
    assert contexts == [{"a": None}, {"a": None}]
    assert caplog.records == []


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_rejects_a_computed_attribute_declared_number_g(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    pipeline = build_annotation_pipeline(
        [_score_annotator("a")], single_score_grr, work_dir=tmp_path)
    # No record has the field, so only a check of the header finds it.
    in_file = _write_infos(tmp_path, ["a,Number=G,Type=String"], "T", ["."])
    out_file = tmp_path / "out.vcf"

    with pytest.raises(ValueError, match=r"INFO field a .*Number=G"):
        annotate_vcf(
            str(in_file), pipeline, str(out_file),
            _build_annotate_vcf_args(batch_size=batch_size))

    assert not out_file.exists()


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_rejects_an_annotator_that_reads_a_number_g_field(
    copy_a_read_a: tuple[_ContextReader, ReannotationPipeline],
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    reader, pipeline = copy_a_read_a

    # No record has the field, so only a check of the header finds it.
    with pytest.raises(ValueError, match=r"INFO field a .*Number=G"):
        _reannotate_info(
            pipeline, tmp_path,
            ["a,Number=G,Type=String"], "T", ".", batch_size)

    assert reader.seen == []
    assert not (tmp_path / "out.vcf").exists()


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_internal_attribute_can_have_the_name_of_a_number_g_field(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    reader = _ContextReader(tmp_path)
    pipeline = build_annotation_pipeline(
        [{"position_score": {
            "resource_id": "score",
            "attributes": [{"source": "s", "name": "a", "internal": True}]}}],
        single_score_grr, work_dir=tmp_path)
    pipeline.add_annotator(reader)
    in_file = _write_infos(
        tmp_path, ["a,Number=G,Type=Integer"], "T", ["a=1,2,3"])
    out_file = tmp_path / "out.vcf"

    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))

    assert reader.seen == [0.5]
    assert _info_columns(out_file) == ["a=1,2,3;read=done"]


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_deletes_a_number_g_attribute(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    pipeline = ReannotationPipeline(
        build_annotation_pipeline(
            [_score_annotator("b")], single_score_grr, work_dir=tmp_path),
        build_annotation_pipeline(
            [_score_annotator("a")], single_score_grr, work_dir=tmp_path))
    in_file = _write_infos(
        tmp_path, ["a,Number=G,Type=Integer"], "T", ["a=1,2,3", "a=."])
    out_file = tmp_path / "out.vcf"

    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size),
        attributes_to_delete=pipeline.deleted_attributes)

    assert pipeline.deleted_attributes == ["a"]
    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert "a" not in vcf_file.header.info
    assert _info_columns(out_file) == ["b=0.5", "."]


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_reannotation_replaces_the_input_value_of_a_computed_field(
    copy_a_compute_b: ReannotationPipeline,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    out_file = _reannotate_info(
        copy_a_compute_b, tmp_path,
        ["a,Number=.,Type=Float", "b,Number=A,Type=String"],
        "T,A", "a=0.7;b=0.9,0.8", batch_size)

    assert _info_columns(out_file) == ["a=0.7;b=0.5,0.5"]


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_reannotation_declares_a_copied_field_the_input_lacks(
    copy_a_compute_b: ReannotationPipeline,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    out_file = _reannotate_info(
        copy_a_compute_b, tmp_path, [], "T,A", ".", batch_size)

    with pysam.VariantFile(str(out_file)) as vcf_file:
        declared = vcf_file.header.info["a"]
        assert (declared.number, declared.type) == ("A", "String")
    assert _info_columns(out_file) == ["b=0.5,0.5"]


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("number", "info_type", "value"), [
    (".", "String", b"caf\xe9"),
    (".", "String", b"\xe9"),
    ("1", "String", b"caf\xe9"),
    ("1", "String", b"\xe9"),
    ("A", "String", b"caf\xe9"),
    ("A", "String", b"\xe9"),
    ("2", "String", b"caf\xe9,caf\xe9"),
    ("2", "String", b"\xe9"),
    ("R", "String", b"caf\xe9,caf\xe9"),
    ("R", "String", b"\xe9"),
    ("3", "String", b"x,y,caf\xe9"),
    ("1", "Character", b"\xe9"),
    ("A", "Character", b"\xe9"),
])
def test_annotate_vcf_keeps_a_field_that_is_not_utf8(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    number: str,
    info_type: str,
    value: bytes,
    batch_size: int,
) -> None:
    pipeline = build_annotation_pipeline(
        [_score_annotator("b")], single_score_grr, work_dir=tmp_path)
    in_file = tmp_path / "in.vcf"
    setup_vcf(in_file, textwrap.dedent(f"""
        ##fileformat=VCFv4.2
        ##INFO=<ID=a,Number={number},Type={info_type},Description="Input">
        ##contig=<ID=1>
        #CHROM POS ID REF ALT QUAL FILTER INFO
        1      15  .  C   T   .    .      a=cafe
        1      15  .  C   A   .    .      a=cafe
    """))
    in_file.write_bytes(
        in_file.read_bytes().replace(b"a=cafe", b"a=" + value))
    out_file = tmp_path / "out.vcf"

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        annotate_vcf(
            str(in_file), pipeline, str(out_file),
            _build_annotate_vcf_args(batch_size=batch_size))

    info = [
        line.split(b"\t")[7]
        for line in out_file.read_bytes().splitlines()[-2:]]
    assert info == [b"a=" + value + b";b=0.5"] * 2
    assert len(_unreadable_warnings(caplog)) == 1


def _annotate_records(
    pipeline: AnnotationPipeline,
    tmp_path: pathlib.Path,
    declarations: list[str],
    records: list[tuple[str, str]],
    batch_size: int,
) -> pathlib.Path:
    """Annotate one record for each ``(alts, info)``, from 1:15 on."""
    in_file = _write_records(tmp_path, declarations, records)
    out_file = tmp_path / "out.vcf"
    annotate_vcf(
        str(in_file), pipeline, str(out_file),
        _build_annotate_vcf_args(batch_size=batch_size))
    return out_file


def _info_declarations(vcf_path: pathlib.Path, field: str) -> list[str]:
    """Return the raw ``##INFO`` lines of the field."""
    return [
        line for line in vcf_path.read_text("latin-1").splitlines()
        if line.startswith(f"##INFO=<ID={field},")]


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("number", "info_type", "alts", "old", "expected"), [
    ("1", "Float", "T,A", "a=7", "a=."),
    ("1", "Integer", "T,A", "a=7", "a=."),
    ("1", "String", "T,A", "a=7", "a=."),
    ("2", "Float", "T", "a=7,8", "a=.,."),
    ("2", "Integer", "T", "a=7,8", "a=.,."),
    ("2", "String", "T", "a=7,8", "a=.,."),
    ("R", "Float", "T", "a=7,8", "a=.,."),
    ("R", "Integer", "T", "a=7,8", "a=.,."),
    ("R", "String", "T", "a=7,8", "a=.,."),
    ("R", "Float", "T,A", "a=7,8,9", "a=.,.,."),
    ("R", "Integer", "T,A", "a=7,8,9", "a=.,.,."),
    ("R", "String", "T,A", "a=7,8,9", "a=.,.,."),
])
def test_annotate_vcf_writes_missing_values_when_the_count_does_not_fit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    number: str,
    info_type: str,
    alts: str,
    old: str,
    expected: str,
    batch_size: int,
) -> None:
    pipeline = build_annotation_pipeline(
        [_score_annotator("a")], single_score_grr, work_dir=tmp_path)

    out_file = _annotate_records(
        pipeline, tmp_path, [f"a,Number={number},Type={info_type}"],
        [(alts, old)], batch_size)

    assert _info_columns(out_file) == [expected]
    assert _info_declarations(out_file, "a") == [
        f'##INFO=<ID=a,Number={number},Type={info_type},Description="Input">']
    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert ["a" in rec.info for rec in vcf_file.fetch()] == [True]


class _ValuesAnnotator(AnnotatorBase):
    """Give each attribute its listed values, one for each allele in turn."""

    def __init__(
        self, work_dir: pathlib.Path, values: dict[str, list[Any]],
    ) -> None:
        self._names = tuple(values)
        self._rows = zip(*values.values(), strict=True)
        super().__init__(None, AnnotatorInfo(
            "values_annotator", attributes=[],
            parameters={"work_dir": str(work_dir)}))

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return {
            name: AttributeSpec(
                source=name, value_type="object", description="Listed values")
            for name in self._names
        }

    def _do_annotate(
        self, annotatable: Annotatable | None, context: dict[str, Any],
    ) -> AnnotatedValues:
        return AnnotatedValues(
            zip(self._names, next(self._rows), strict=True))


def _values_pipeline(
    grr: GenomicResourceRepo, tmp_path: pathlib.Path, **values: list[Any],
) -> AnnotationPipeline:
    """A pipeline that gives each attribute one listed value per allele."""
    pipeline = build_annotation_pipeline([], grr, work_dir=tmp_path)
    pipeline.add_annotator(_ValuesAnnotator(tmp_path, values))
    return pipeline


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize("number", ["0", "1"])
@pytest.mark.parametrize(("alts", "values", "expected"), [
    ("T", [1], "a"),
    ("T", [True], "a"),
    ("T", [0], "."),
    ("T", [False], "."),
    ("T", [None], "."),
    ("T", [0.5], "."),
    ("T", ["yes"], "."),
    ("T,A", [0.5, 0.5], "."),
    ("T,A", [1, 1], "."),
    ("T,A", [0, 0], "."),
])
def test_annotate_vcf_writes_a_flag_only_for_one_true_value(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    number: str,
    alts: str,
    values: list[Any],
    expected: str,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=values)

    out_file = _annotate_records(
        pipeline, tmp_path, [f"a,Number={number},Type=Flag"],
        [(alts, "a")], batch_size)

    assert _info_columns(out_file) == [expected]
    with pysam.VariantFile(str(out_file)) as vcf_file:
        assert len(list(vcf_file.fetch())) == 1
        assert vcf_file.header.info["a"].type == "Flag"


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_keeps_the_declaration_of_a_flag_that_does_not_fit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    pipeline = build_annotation_pipeline(
        [_score_annotator("a")], single_score_grr, work_dir=tmp_path)

    out_file = _annotate_records(
        pipeline, tmp_path, ["a,Number=0,Type=Flag"],
        [("T", "a"), ("T,A", "a")], batch_size)

    assert _info_declarations(out_file, "a") == [
        '##INFO=<ID=a,Number=0,Type=Flag,Description="Input">']


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize("info_type", ["Float", "Integer", "String"])
@pytest.mark.parametrize("old", ["a=7", "a"])
def test_annotate_vcf_leaves_no_field_for_a_number_0_declaration(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    info_type: str,
    old: str,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=[5, 5, 5])

    out_file = _annotate_records(
        pipeline, tmp_path, [f"a,Number=0,Type={info_type}"],
        [("T", old), ("T,A", old)], batch_size)

    assert _info_columns(out_file) == [".", "."]


def _warnings_about(
    caplog: pytest.LogCaptureFixture, field: str,
) -> list[str]:
    """Return each warning of ``annotate_vcf`` about the attribute."""
    return [
        rec.getMessage() for rec in caplog.records
        if rec.name == "annotate_vcf"
        and rec.levelname == "WARNING"
        and f"attribute {field} " in rec.getMessage()]


def _lost_warnings(
    caplog: pytest.LogCaptureFixture, field: str = "a",
) -> list[str]:
    """Return the warnings about values that do not fit the declaration."""
    return [
        message for message in _warnings_about(caplog, field)
        if "the values are lost" in message]


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("declaration", "alts", "values", "expected"), [
    ("Number=1,Type=Float", "T,A", [0.5, 0.25], "Number=1, Type=Float"),
    ("Number=1,Type=Integer", "T,A", [5, 6], "Number=1, Type=Integer"),
    ("Number=2,Type=String", "T", ["x"], "Number=2, Type=String"),
    ("Number=R,Type=Float", "T", [0.5], "Number=R, Type=Float"),
    ("Number=1,Type=Float", "T,A", [0.0, 0.0], "Number=1, Type=Float"),
    # One of the values is missing, but the other one is lost.
    ("Number=1,Type=Float", "T,A", [None, 0.5], "Number=1, Type=Float"),
    ("Number=1,Type=String", "T,A", ["x", None], "Number=1, Type=String"),
    ("Number=0,Type=Float", "T", [0.5], "Number=0, Type=Float"),
    ("Number=0,Type=Flag", "T", [0.5], "Number=0, Type=Flag"),
    ("Number=0,Type=Flag", "T,A", [1, 0], "Number=0, Type=Flag"),
    ("Number=1,Type=Flag", "T", [0.5], "Type=Flag"),
    ("Number=1,Type=Flag", "T,A", [1, 1], "Type=Flag"),
])
def test_annotate_vcf_warns_once_about_an_attribute_that_loses_its_values(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    declaration: str,
    alts: str,
    values: list[Any],
    expected: str,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=values * 2)

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        _annotate_records(
            pipeline, tmp_path, [f"a,{declaration}"],
            [(alts, "."), (alts, ".")], batch_size)

    warnings = _warnings_about(caplog, "a")
    assert len(warnings) == 1
    assert expected in warnings[0]
    assert "the values are lost" in warnings[0]


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_warns_about_each_attribute_that_loses_its_values(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=[0.5], b=[5])

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _annotate_records(
            pipeline, tmp_path,
            ["a,Number=R,Type=Float", "b,Number=2,Type=Integer"],
            [("T", ".")], batch_size)

    assert _info_columns(out_file) == ["a=.,.;b=.,."]
    assert len(_lost_warnings(caplog, "a")) == 1
    assert len(_lost_warnings(caplog, "b")) == 1


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(
    ("declaration", "alts", "values", "old", "expected"), [
        ("Number=1,Type=Float", "T,A", [None, None], "a=7", "a=."),
        ("Number=R,Type=Float", "T", [None], "a=7,8", "a=.,."),
        ("Number=1,Type=String", "T,A", [None, None], "a=x", "."),
        ("Number=R,Type=String", "T", [None], "a=x,y", "."),
        ("Number=0,Type=Float", "T", [None], "a=7", "."),
        ("Number=0,Type=Flag", "T,A", [0, None], "a", "."),
        ("Number=0,Type=Flag", "T,A", [False, ""], "a", "."),
        ("Number=0,Type=Flag", "T", [""], "a", "."),
        ("Number=1,Type=Flag", "T,A", [0, 0], "a", "."),
    ])
def test_annotate_vcf_does_not_warn_when_no_computed_value_is_lost(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    declaration: str,
    alts: str,
    values: list[Any],
    old: str,
    expected: str,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=values)

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _annotate_records(
            pipeline, tmp_path, [f"a,{declaration}"],
            [(alts, old)], batch_size)

    assert _info_columns(out_file) == [expected]
    assert _warnings_about(caplog, "a") == []


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(("number", "values", "alts", "expected"), [
    ("1", [0.5, 0.25, 0.75], ["T", "T,A"], ["a=0.5", "a=."]),
    ("2", [0.5, 0.25, 0.75], ["T,A", "T"], ["a=0.5,0.25", "a=.,."]),
])
def test_annotate_vcf_writes_the_values_of_the_records_that_fit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    number: str,
    values: list[Any],
    alts: list[str],
    expected: list[str],
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=values)

    out_file = _annotate_records(
        pipeline, tmp_path, [f"a,Number={number},Type=Float"],
        [(alt, "a=" + ",".join(["7"] * int(number))) for alt in alts],
        batch_size)

    assert _info_columns(out_file) == expected


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize("info_type", ["Float", "Integer", "String"])
# htslib reads the negative ``Number`` of an old VCF as 1048575.
@pytest.mark.parametrize("number", ["-1", "1048575", "257"])
def test_annotate_vcf_leaves_no_field_when_number_is_over_the_limit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    number: str,
    info_type: str,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=[5, 6, None])

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _annotate_records(
            pipeline, tmp_path, [f"a,Number={number},Type={info_type}"],
            [("T,A", "a=7"), ("T", "a=7")], batch_size)

    # Compare the size first: a failed comparison of the columns would
    # print millions of characters.
    assert out_file.stat().st_size < 10_000
    assert _info_columns(out_file) == [".", "."]
    assert len(_lost_warnings(caplog)) == 1


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_writes_missing_values_for_a_number_at_the_limit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=[0.5])

    out_file = _annotate_records(
        pipeline, tmp_path, ["a,Number=256,Type=Float"],
        [("T", ".")], batch_size)

    assert _info_columns(out_file) == ["a=" + ",".join(["."] * 256)]


@pytest.mark.parametrize("batch_size", [0, 2])
def test_annotate_vcf_has_no_limit_of_missing_values_for_number_r(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=[0.5] * 256)
    alts = ",".join("T" * length for length in range(1, 257))

    out_file = _annotate_records(
        pipeline, tmp_path, ["a,Number=R,Type=Float"],
        [(alts, ".")], batch_size)

    assert _info_columns(out_file) == ["a=" + ",".join(["."] * 257)]


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize(
    ("values", "expected", "n_rejected", "n_lost"), [
        ([0.5, 0.5], ["a=."], 1, 0),
        ([0.5, 0.5, 5, 6], ["a=.", "a=."], 1, 1),
        ([0.5, 5], ["a=."], 1, 1),
    ])
def test_annotate_vcf_reports_a_type_misfit_apart_from_a_count_misfit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    values: list[Any],
    expected: list[str],
    n_rejected: int,
    n_lost: int,
    batch_size: int,
) -> None:
    pipeline = _values_pipeline(single_score_grr, tmp_path, a=values)

    with caplog.at_level("WARNING", logger="annotate_vcf"):
        out_file = _annotate_records(
            pipeline, tmp_path, ["a,Number=1,Type=Integer"],
            [("T,A", "a=7")] * len(expected), batch_size)

    assert _info_columns(out_file) == expected
    rejected = [
        message for message in _warnings_about(caplog, "a")
        if "is declared as Integer" in message]
    assert len(rejected) == n_rejected
    assert len(_lost_warnings(caplog)) == n_lost
    assert len(_warnings_about(caplog, "a")) == n_rejected + n_lost


@pytest.mark.parametrize("batch_size", [0, 2])
@pytest.mark.parametrize("full_reannotation", [False, True])
@pytest.mark.parametrize(("alts", "old", "expected"), [
    ("T", "a=7,8", "a=.,."),
    ("T,A", "a=7,8,9", "a=.,.,."),
])
def test_annotate_vcf_reannotation_writes_missing_values_for_a_misfit(
    single_score_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
    full_reannotation: bool,
    alts: str,
    old: str,
    expected: str,
    batch_size: int,
) -> None:
    pipeline = ReannotationPipeline(
        build_annotation_pipeline(
            [_score_annotator("a")], single_score_grr, work_dir=tmp_path),
        build_annotation_pipeline(
            [_score_annotator("b")], single_score_grr, work_dir=tmp_path),
        full_reannotation=full_reannotation)

    out_file = _reannotate_info(
        pipeline, tmp_path, ["a,Number=R,Type=Float"], alts, old, batch_size)

    assert _info_columns(out_file) == [expected]
