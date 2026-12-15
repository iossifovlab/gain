# pylint: disable=W0621,C0114,C0116,W0212,W0613
import shutil
import tempfile
import textwrap
from collections.abc import Generator
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from gain.annotation.annotatable import Annotatable, VCFAllele
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.genomic_resources.testing import build_inmemory_test_repository
from pytest_mock import MockerFixture

from vep_annotator.vep_annotator import VEPCacheAnnotator, VEPEffectAnnotator


@pytest.fixture
def vep_annotator(
    mocker: MockerFixture,
    vep_fixtures: Path,
    tmp_path: Path,
) -> Generator[VEPCacheAnnotator, None, None]:

    temp_cache_dir = tempfile.mkdtemp(prefix="vep_cache_test")

    pipeline = load_pipeline_from_yaml(textwrap.dedent(f"""
        - vep_full_annotator:
            cache_dir: {temp_cache_dir}
            work_dir: {vep_fixtures}
            attributes:
              - name: vep_gene
                source: SYMBOL
              - name: Feature
              - name: Feature_type
              - name: Consequence
              - name: Gene
              - name: Location
              - name: Allele
              - name: cDNA_position
              - name: CDS_position
              - name: Protein_position
              - name: Amino_acids
              - name: Codons
              - name: Existing_variation
              - name: IMPACT
              - name: DISTANCE
              - name: STRAND
              - name: SYMBOL_SOURCE
              - name: worst_consequence
              - name: highest_impact
              - name: gene_consequence
    """), build_inmemory_test_repository({}), work_dir=tmp_path)
    annotator = pipeline.annotators[0]
    assert isinstance(annotator, VEPCacheAnnotator)

    mocker.patch.object(
        annotator,
        "run_vep",
        return_value=None,
    )
    mocker.patch.object(
        annotator,
        "open_files",
        return_value=(
            (vep_fixtures / "input.tsv").open("r"),
            (vep_fixtures / "output.tsv").open("r"),
        ),
    )

    yield annotator

    shutil.rmtree(temp_cache_dir)


def test_prepare_input(vep_annotator: VEPCacheAnnotator) -> None:
    annotatables: list[VCFAllele | None] = [
        VCFAllele("1", 10, "A", "C"),
        VCFAllele("1", 11, "ACG", "A"),
        VCFAllele("1", 15, "A", "CGT"),
        VCFAllele("1", 20, "A", "ATGAC"),
    ]
    file = StringIO()
    vep_annotator.prepare_input(file, annotatables)
    file.seek(0)

    line = file.readline()
    cols = line.strip().split("\t")
    assert len(cols) == 6
    assert cols[0] == "1"
    assert cols[1] == "10"
    assert cols[2] == "10"
    assert cols[3] == "A/C"
    assert cols[4] == "+"
    assert cols[5] == "1"

    line = file.readline()
    cols = line.strip().split("\t")
    assert len(cols) == 6
    assert cols[0] == "1"
    assert cols[1] == "12"
    assert cols[2] == "13"
    assert cols[3] == "CG/-"
    assert cols[4] == "+"
    assert cols[5] == "2"

    line = file.readline()
    cols = line.strip().split("\t")
    assert len(cols) == 6
    assert cols[0] == "1"
    assert cols[1] == "15"
    assert cols[2] == "16"
    assert cols[3] == "A/CGT"
    assert cols[4] == "+"
    assert cols[5] == "3"

    line = file.readline()
    cols = line.strip().split("\t")
    assert len(cols) == 6
    assert cols[0] == "1"
    assert cols[1] == "21"
    assert cols[2] == "20"
    assert cols[3] == "-/TGAC"
    assert cols[4] == "+"
    assert cols[5] == "4"


def test_aggregate_attributes(vep_annotator: VEPCacheAnnotator) -> None:
    contexts: list[dict[str, Any]] = [{
        "sample1": ["1", "2", "3"],
        "sample2": ["4", "5", "6"],
    }]

    vep_annotator.aggregate_attributes(contexts, ["sample1", "sample2"])
    assert contexts[0]["sample1"] == "1;2;3"
    assert contexts[0]["sample2"] == "4;5;6"


@pytest.mark.xfail
def test_read_output(
    vep_annotator: VEPCacheAnnotator, vep_fixtures: Path,
) -> None:
    output_file = (vep_fixtures / "output.tsv").open("r")
    contexts: list[dict[str, Any]] = [
        {},
        {},
        {},
        {},
    ]

    vep_annotator.read_output(output_file, contexts, {})

    assert len(contexts[0]) == 20
    assert contexts[0]["worst_consequence"] == ["splice_acceptor_variant"]
    assert contexts[0]["highest_impact"] == ["HIGH"]

    assert len(contexts[1]) == 20
    assert contexts[1]["worst_consequence"] == ["stop_gained"]
    assert contexts[1]["highest_impact"] == ["HIGH"]

    assert len(contexts[2]) == 20
    assert contexts[2]["worst_consequence"] == ["frameshift_variant"]
    assert contexts[2]["highest_impact"] == ["HIGH"]

    assert len(contexts[3]) == 20
    assert contexts[3]["worst_consequence"] == ["stop_gained"]
    assert contexts[3]["highest_impact"] == ["HIGH"]


def test_mock_annotate(
    vep_annotator: VEPCacheAnnotator,
    mocker: MockerFixture,
    vep_fixtures: Path,
) -> None:
    mocker.patch.object(
        vep_annotator,
        "run_vep",
        return_value=None,
    )
    # VEPCacheAnnotator.run invokes `client.containers.run(...)` against
    # the host docker daemon; short-circuit it so the test stays hermetic.
    mocker.patch.object(
        vep_annotator,
        "run",
        return_value=None,
    )
    mocker.patch.object(
        vep_annotator,
        "prepare_input",
        return_value=None,
    )
    # open_files returns (TextIO, Path); the Path is re-opened in
    # _do_batch_annotate via `out_path.open("r")`.
    mocker.patch.object(
        vep_annotator,
        "open_files",
        return_value=(
            (vep_fixtures / "input.tsv").open("r"),
            vep_fixtures / "output.tsv",
        ),
    )
    annotatables: list[Annotatable | None] = [
        VCFAllele("1", 10, "A", "C"),
        VCFAllele("1", 11, "ACG", "A"),
        VCFAllele("1", 15, "A", "CGT"),
        VCFAllele("1", 20, "A", "ATGAC"),
    ]
    contexts: list[dict[str, Any]] = [{}, {}, {}, {}]

    vep_annotator.batch_annotate(annotatables, contexts)

    assert len(contexts[0]) == 86
    assert contexts[0]["worst_consequence"] == "splice_acceptor_variant"
    assert contexts[0]["highest_impact"] == "HIGH"

    assert len(contexts[1]) == 86
    assert contexts[1]["worst_consequence"] == "stop_gained"
    assert contexts[1]["highest_impact"] == "HIGH"

    assert len(contexts[2]) == 86
    assert contexts[2]["worst_consequence"] == "frameshift_variant"
    assert contexts[2]["highest_impact"] == "HIGH"

    assert len(contexts[3]) == 86
    assert contexts[3]["worst_consequence"] == "stop_gained"
    assert contexts[3]["highest_impact"] == "HIGH"


def test_mock_annotate_renamed_attribute(
    vep_annotator: VEPCacheAnnotator,
    mocker: MockerFixture,
    vep_fixtures: Path,
) -> None:
    mocker.patch.object(vep_annotator, "run", return_value=None)
    mocker.patch.object(vep_annotator, "prepare_input", return_value=None)
    mocker.patch.object(
        vep_annotator,
        "open_files",
        return_value=(
            (vep_fixtures / "input.tsv").open("r"),
            vep_fixtures / "output.tsv",
        ),
    )
    annotatables: list[Annotatable | None] = [
        VCFAllele("1", 10, "A", "C"),
        VCFAllele("1", 11, "ACG", "A"),
        VCFAllele("1", 15, "A", "CGT"),
        VCFAllele("1", 20, "A", "ATGAC"),
    ]
    results = vep_annotator.batch_annotate(annotatables, [{}, {}, {}, {}])

    assert "vep_gene" in results[0]
    assert "SYMBOL" not in results[0]
    assert results[0]["worst_consequence"] == "splice_acceptor_variant"
    assert results[0]["highest_impact"] == "HIGH"
    assert "CHD8" in results[0]["vep_gene"]


def _make_effect_annotator(
    mocker: MockerFixture,
    genome_filename: str,
    work_dir: Path,
) -> tuple[VEPEffectAnnotator, MagicMock]:
    """Build a VEPEffectAnnotator with all GRR/docker collaborators stubbed.

    Bypasses ``__init__`` (which needs a live pipeline + GRR) and wires only
    the attributes ``_do_batch_annotate`` reads, so the test can spy on the
    companion-index pre-fetches without launching a container. Returns the
    annotator and the mock genome resource to assert ``get_file_url`` calls.
    """
    annotator = object.__new__(VEPEffectAnnotator)

    genome_resource = mocker.MagicMock()
    genome_resource.get_full_id.return_value = \
        "hg38/genomes/GRCh38-hg38"
    genome_resource.get_config.return_value = {"filename": genome_filename}

    # Wire attributes through an Any alias: __init__ is bypassed, so the
    # declared attribute types (None / GenomicResource | None) don't apply.
    attrs: Any = annotator
    attrs.genome_resource = genome_resource
    attrs.genome_filename = genome_filename
    attrs.gtf_path_gz = work_dir / "gene_models.gtf.gz"
    attrs.work_dir = work_dir
    attrs._attributes = []

    (work_dir / "output.tsv").write_text("")
    mocker.patch.object(annotator, "open_files", return_value=(
        (work_dir / "input.tsv").open("w+t"),
        work_dir / "output.tsv",
    ))
    mocker.patch.object(annotator, "prepare_input", return_value=None)
    mocker.patch.object(annotator, "run", return_value=None)
    mocker.patch.object(annotator, "read_output", return_value=None)
    mocker.patch.object(annotator, "aggregate_attributes", return_value=None)

    return annotator, genome_resource


@pytest.mark.parametrize("genome_filename", [
    "genome.fa.gz",
    "genome.fa.bgz",
])
def test_prefetches_bgzf_index_for_bgzipped_genome(
    mocker: MockerFixture, tmp_path: Path, genome_filename: str,
) -> None:
    annotator, genome_resource = _make_effect_annotator(
        mocker, genome_filename, tmp_path,
    )

    annotator._do_batch_annotate([], [])

    fetched = {
        call.args[0]
        for call in genome_resource.get_file_url.call_args_list
    }
    assert genome_filename in fetched
    assert f"{genome_filename}.fai" in fetched
    assert f"{genome_filename}.gzi" in fetched


def test_does_not_prefetch_bgzf_index_for_plain_fasta(
    mocker: MockerFixture, tmp_path: Path,
) -> None:
    annotator, genome_resource = _make_effect_annotator(
        mocker, "genome.fa", tmp_path,
    )

    annotator._do_batch_annotate([], [])

    fetched = {
        call.args[0]
        for call in genome_resource.get_file_url.call_args_list
    }
    assert "genome.fa" in fetched
    assert "genome.fa.fai" in fetched
    assert "genome.fa.gzi" not in fetched
