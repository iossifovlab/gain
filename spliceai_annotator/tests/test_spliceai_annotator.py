# pylint: disable=W0621,C0114,C0116,W0212,W0613,R0917
import pathlib
import textwrap
from typing import Any

import pytest
import pytest_mock
from gain.annotation.annotatable import VCFAllele
from gain.annotation.annotation_config import (
    AnnotationConfigurationError,
)
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.genomic_resources.genomic_context_base import (
    SimpleGenomicContext,
)
from gain.genomic_resources.reference_genome import (
    build_reference_genome_from_resource_id,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing import build_inmemory_test_repository

from spliceai_annotator.spliceai_annotator import SpliceAIAnnotator


def test_spliceai_annotator(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    """Test SpliceAI annotator."""
    pipeline = spliceai_annotation_pipeline
    assert pipeline is not None
    assert pipeline.annotators is not None
    assert len(pipeline.annotators) == 1
    assert isinstance(pipeline.annotators[0], SpliceAIAnnotator)


def test_spliceai_annotate_simple_acceptor(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    annotatable = VCFAllele("10", 94077, "A", "C")
    result = spliceai_annotation_pipeline.annotate(annotatable)
    assert result is not None
    assert result["delta_score"] == \
        "C|TUBB8|0.15|0.27|0.00|0.05|89|-23|-267|193"


def test_spliceai_annotate_del_acceptor(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    annotatable = VCFAllele("10", 94076, "CAC", "C")
    result = spliceai_annotation_pipeline.annotate(annotatable)
    assert result is not None
    assert result["delta_score"] == \
        "C|TUBB8|0.19|0.15|0.00|0.05|90|-22|289|175"


def test_spliceai_annotate_del_acceptor_2(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    annotatable = VCFAllele("10", 94076, "CA", "C")
    result = spliceai_annotation_pipeline.annotate(annotatable)
    assert result is not None
    assert result["delta_score"] == \
        "C|TUBB8|0.24|0.20|0.00|0.05|90|-22|-266|194"


def test_spliceai_annotate_del_acceptor_too_long(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatable = VCFAllele(  # 100nt deletion
        "10", 94076,
        "CACTCGACGGCCAGGTATACGGTCATCAGTGGTCACCACCATAATGCAGAAAGAGCCAAGCGTCACAC"
        "GTGAGGTGAGAGCACCGTTCGCCCTGCAGGTGGA",
        "C")
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    result = spliceai_annotator.annotate(annotatable, {})
    assert result is not None
    assert result["delta_score"] is None


def test_spliceai_annotate_del_acceptor_long(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatable = VCFAllele(
        "10", 94076,
        "CACTCGACGGCCAGGTATACGGTCATCAGTGGTCACCACCATAATGCAGAAAGAGCCAAGCGTCACAC",
        "C")
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    result = spliceai_annotator.annotate(annotatable, {})
    assert result is not None
    # ref_len-1 (66) > distance (50): refused as "deletion longer than
    # distance" (batch/sequential padding diverges beyond this point).
    assert result["delta_score"] is None


def test_spliceai_annotate_del_acceptor_long_batch(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatable = VCFAllele(
        "10", 94076,
        "CACTCGACGGCCAGGTATACGGTCATCAGTGGTCACCACCATAATGCAGAAAGAGCCAAGCGTCACAC",
        "C")
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    result = spliceai_annotator.batch_annotate([annotatable], [{}])
    assert result is not None
    # ref_len-1 (66) > distance (50): refused (see the sequential test above).
    assert result[0]["delta_score"] is None


def test_spliceai_annotate_ins_acceptor(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    annotatable = VCFAllele("10", 94076, "C", "CCCCC")
    result = spliceai_annotator.annotate(annotatable, {})
    assert result is not None
    assert result["delta_score"] == \
        "CCCCC|TUBB8|0.03|0.27|0.00|0.02|1|-22|39|-21"
    # "CCCCC|TUBB8|0.15|0.27|0.00|0.05|90|-22|-266|194"


def test_spliceai_annotate_ins_acceptor_batch(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    annotatable = VCFAllele("10", 94076, "C", "CCCCC")
    result = spliceai_annotator.batch_annotate([annotatable], [{}])
    assert result is not None
    assert result[0]["delta_score"] == \
        "CCCCC|TUBB8|0.03|0.27|0.00|0.02|1|-22|39|-21"
    # "CCCCC|TUBB8|0.15|0.27|0.00|0.05|90|-22|-266|194"


def test_spliceai_annotate_ins_acceptor_long(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatable = VCFAllele("10", 94076, "C", 60 * "CA")
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    result = spliceai_annotator.annotate(annotatable, {})
    assert result is not None
    assert result["delta_score"] == (
        "CACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACA"
        "CACACACACACACACACACACACACACACACACACACACACACACACACACA|"
        "TUBB8|0.02|0.03|0.01|0.10|-22|1|39|-21"
    )


def test_spliceai_annotate_ins_acceptor_long_batch(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatable = VCFAllele("10", 94076, "C", 60 * "CA")
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=10101,
    )
    mocker.patch.object(
        spliceai_annotator, "_distance",
        new=50,
    )

    result = spliceai_annotator.batch_annotate([annotatable], [{}])
    assert result is not None
    assert result[0]["delta_score"] == (
        "CACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACACA"
        "CACACACACACACACACACACACACACACACACACACACACACACACACACA|"
        "TUBB8|0.02|0.03|0.01|0.10|-22|1|39|-21"
    )


def test_spliceai_annotate_simple_donor(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    annotatable = VCFAllele("10", 94555, "C", "T")
    result = spliceai_annotation_pipeline.annotate(annotatable)
    assert result is not None
    assert result["delta_score"] == \
        "T|TUBB8|0.01|0.18|0.15|0.62|-2|110|-190|0"


def test_spliceai_batch_annotate(
    spliceai_annotation_pipeline: AnnotationPipeline,
) -> None:
    annotatables = [
        VCFAllele("10", 94076, "C", "CCCCC"),
        VCFAllele("10", 94076, "CAC", "C"),
        VCFAllele("10", 94077, "A", "C"),
        VCFAllele("10", 94555, "C", "T"),
    ]
    result = spliceai_annotation_pipeline.batch_annotate(annotatables)
    assert result is not None
    assert len(result) == 4

    assert result[0]["delta_score"] == \
        "CCCCC|TUBB8|0.15|0.27|0.00|0.05|90|-22|-266|194"
    assert result[1]["delta_score"] == \
        "C|TUBB8|0.19|0.15|0.00|0.05|90|-22|289|175"
    assert result[2]["delta_score"] == \
        "C|TUBB8|0.15|0.27|0.00|0.05|89|-23|-267|193"
    assert result[3]["delta_score"] == \
        "T|TUBB8|0.01|0.18|0.15|0.62|-2|110|-190|0"


@pytest.mark.parametrize(
    "chrom,pos,ref,alt, xalt_len",
    [
        ("10", 11, "G", "C", 21),
        ("10", 11, "GTA", "G", 21 - 2),
        ("10", 11, "G", "GCCC", 21 + 3),
    ],
)
def test_spliceai_padding(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    xalt_len: int,
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    # ACGTACGTACGTACGTACGTA
    # 0.        1........2
    # 123456789012345678901
    #                  NNNN
    mocker.patch.object(
        spliceai_annotator, "_width",
        new=21,
    )

    annotatable = VCFAllele(chrom, pos, ref, alt)
    width = spliceai_annotator._width
    assert width == 21

    seq = 5 * "ACGT" + "A"

    xref, xalt = spliceai_annotator._seq_padding(
        seq,
        (5, 17),
        annotatable,
    )

    assert len(xref) == 21
    assert len(xalt) == xalt_len


def test_spliceai_annotate_renamed_attribute(
    spliceai_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    pipeline = load_pipeline_from_yaml(textwrap.dedent("""
        - spliceai_annotator:
            genome: hg19/genome_10
            gene_models: hg19/gene_models_small
            distance: 500
            attributes:
            - name: my_delta
              source: delta_score
    """), spliceai_grr, work_dir=tmp_path)
    with pipeline.open() as p:
        result = p.annotate(VCFAllele("10", 94077, "A", "C"))
    assert "my_delta" in result
    assert "delta_score" not in result
    assert result["my_delta"] == \
        "C|TUBB8|0.15|0.27|0.00|0.05|89|-23|-267|193"


def test_spliceai_batch_annotate_renamed_attribute(
    spliceai_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    pipeline = load_pipeline_from_yaml(textwrap.dedent("""
        - spliceai_annotator:
            genome: hg19/genome_10
            gene_models: hg19/gene_models_small
            distance: 500
            attributes:
            - name: my_delta
              source: delta_score
    """), spliceai_grr, work_dir=tmp_path)
    with pipeline.open() as p:
        results = p.batch_annotate([VCFAllele("10", 94077, "A", "C")])
    assert "my_delta" in results[0]
    assert "delta_score" not in results[0]
    assert results[0]["my_delta"] == \
        "C|TUBB8|0.15|0.27|0.00|0.05|89|-23|-267|193"


# 10:95119 A>T sits 3 bp from TUBB8's exon boundary at 95122; its donor
# gain lands on that boundary.  10:94555 C>T is itself on a boundary.
_GAIN_ON_BOUNDARY = VCFAllele("10", 95119, "A", "T")
_LOSS_ON_BOUNDARY = VCFAllele("10", 94555, "C", "T")
_GAIN_ON_BOUNDARY_UNMASKED = "T|TUBB8|0.08|0.00|0.09|0.04|50|-454|3|163"
_GAIN_ON_BOUNDARY_MASKED = "T|TUBB8|0.08|0.00|0.00|0.00|50|-454|3|163"
_LOSS_ON_BOUNDARY_MASKED = "T|TUBB8|0.01|0.00|0.15|0.62|-2|110|-190|0"


def _masking_pipeline(
    grr: GenomicResourceRepo, mask: str, *, work_dir: pathlib.Path,
) -> AnnotationPipeline:
    return load_pipeline_from_yaml(textwrap.dedent(f"""
        - spliceai_annotator:
            genome: hg19/genome_10
            gene_models: hg19/gene_models_small
            distance: 500
            mask: {mask}
            attributes:
            - DS_MAX
            - delta_score
    """), grr, work_dir=work_dir)


@pytest.fixture(scope="module")
def spliceai_masking_pipeline(
    spliceai_grr: GenomicResourceRepo,
    tmp_path_factory: pytest.TempPathFactory,
) -> AnnotationPipeline:
    return _masking_pipeline(
        spliceai_grr, "1", work_dir=tmp_path_factory.mktemp("masking"))


def test_spliceai_mask_zeroes_a_gain_on_the_annotated_splice_site(
    spliceai_masking_pipeline: AnnotationPipeline,
) -> None:
    # TUBB8 is on the minus strand, so this also covers masking against
    # delta positions flipped back to genomic order.
    # Unmasked, the donor gain (0.09) sits exactly on the boundary
    # (DP_DG 3), so masking zeroes it; the donor loss (0.04) sits off it
    # (DP_DL 163), so masking zeroes it too.
    with spliceai_masking_pipeline.open() as p:
        result = p.annotate(_GAIN_ON_BOUNDARY)
    assert result["delta_score"] == _GAIN_ON_BOUNDARY_MASKED
    assert result["DS_MAX"] == pytest.approx(0.08, abs=0.005)


def test_spliceai_mask_keeps_a_loss_on_the_annotated_splice_site(
    spliceai_masking_pipeline: AnnotationPipeline,
) -> None:
    # Unmasked: "T|TUBB8|0.01|0.18|0.15|0.62|-2|110|-190|0" -- the donor
    # loss (0.62) is on the boundary and survives; the acceptor loss
    # (0.18) is off it and is zeroed; gains off the boundary are untouched.
    with spliceai_masking_pipeline.open() as p:
        result = p.annotate(_LOSS_ON_BOUNDARY)
    assert result["delta_score"] == _LOSS_ON_BOUNDARY_MASKED
    assert result["DS_MAX"] == pytest.approx(0.62, abs=0.005)


def test_spliceai_mask_applies_to_batch_annotation(
    spliceai_masking_pipeline: AnnotationPipeline,
) -> None:
    with spliceai_masking_pipeline.open() as p:
        results = p.batch_annotate([_GAIN_ON_BOUNDARY, _LOSS_ON_BOUNDARY])
    assert [r["delta_score"] for r in results] == [
        _GAIN_ON_BOUNDARY_MASKED,
        _LOSS_ON_BOUNDARY_MASKED,
    ]


@pytest.mark.parametrize(
    "mask,expected",
    [
        ("true", _GAIN_ON_BOUNDARY_MASKED),
        ("2", _GAIN_ON_BOUNDARY_UNMASKED),
    ],
)
def test_spliceai_mask_config_values(
    spliceai_grr: GenomicResourceRepo,
    mask: str,
    expected: str,
    tmp_path: pathlib.Path,
) -> None:
    # YAML booleans are accepted; an out-of-range value falls back to 0.
    pipeline = _masking_pipeline(spliceai_grr, mask, work_dir=tmp_path)
    with pipeline.open() as p:
        result = p.annotate(_GAIN_ON_BOUNDARY)
    assert result["delta_score"] == expected


def test_spliceai_mask_out_of_range_warns(
    spliceai_grr: GenomicResourceRepo,
    caplog: pytest.LogCaptureFixture,
    tmp_path: pathlib.Path,
) -> None:
    with caplog.at_level("WARNING"):
        _masking_pipeline(spliceai_grr, "2", work_dir=tmp_path)
    assert "mask 2 is out of range" in caplog.text


def test_spliceai_annotator_genomeless_preamble_uses_the_context(
    mocker: pytest_mock.MockerFixture,
    spliceai_grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """The gain#1055 chain, reached through this plugin's annotator.

    ``find_annotator_reference_genome`` ends its ``or`` chain on the
    preamble's ``input_reference_genome``, so a pipeline whose preamble
    carries only a ``summary`` must fall through to the context genome.
    gain#1055 is the regression this guards: the undeclared genome was
    read as a configured one, and annotation died resolving resource id
    ``""`` instead of reaching the context.  This plugin used to carry its
    own copy of that chain; gain#1077 collapsed it onto the shared
    helper, so what this now guards is that the plugin still routes
    through the helper at all.

    That is why the patch targets ``gain.annotation.utils``: it binds
    ``get_genomic_context`` at import time, so patching the definition
    site in ``gain.genomic_resources.genomic_context`` is a silent no-op
    and the annotator falls through to the ``ValueError``.  Patching this
    plugin's own module does not work either, since the name is no longer
    imported there -- but that one at least fails loudly with
    ``AttributeError`` rather than quietly.

    ``hg19/gene_models_small`` declares no ``reference_genome`` label, so
    the preamble really is the last operand standing before the context.
    The pipeline is deliberately left unopened -- constructing the
    annotator resolves the resources, which is all this observes, while
    opening it would load the models.
    """
    genome_id = "hg19/genome_10"
    gene_models = "hg19/gene_models_small"
    config = textwrap.dedent(f"""
        preamble:
          summary: a preamble that declares no reference genome
        annotators:
          - spliceai_annotator:
              gene_models: {gene_models}
              distance: 500
              attributes:
              - delta_score
    """)

    genome = build_reference_genome_from_resource_id(genome_id, spliceai_grr)
    context = SimpleGenomicContext(
        context_objects={"reference_genome": genome}, source="test_context")
    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = context

    pipeline = load_pipeline_from_yaml(config, spliceai_grr, work_dir=tmp_path)

    annotator = pipeline.annotators[0]
    assert annotator.resource_ids == {genome_id, gene_models}


def test_spliceai_annotator_requires_gene_models_resource(
    mocker: pytest_mock.MockerFixture,
    tmp_path: pathlib.Path,
) -> None:
    """The plugin reports the shared helper's missing-gene-models error.

    ``__init__`` used to hand-roll the parameter-then-context lookup and
    raise its own near-identical ``ValueError``, which is why gain#1055
    was a three-site defect.  Pinning the shared wording here fails if
    the block is ever re-inlined.

    The empty context is installed explicitly rather than assumed: core's
    suite clears ``_REGISTERED_CONTEXTS`` for every test through an
    autouse fixture, but this package has no equivalent, so leaning on
    the ambient context being empty would make this test depend on no
    other test in the process having registered a provider first.
    """
    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = SimpleGenomicContext(
        context_objects={}, source="test_context")
    empty_repo = build_inmemory_test_repository({})
    with pytest.raises(
        AnnotationConfigurationError,
        match="gene models resource is missing in config and context",
    ):
        load_pipeline_from_yaml(
            textwrap.dedent("""
                - spliceai_annotator: {}
                """),
            empty_repo,
            work_dir=tmp_path,
        )


def test_spliceai_batch_annotate_predicts_in_bounded_chunks(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    annotatables = [
        VCFAllele("10", 94076, "C", "CCCCC"),
        VCFAllele("10", 94076, "CAC", "C"),
        VCFAllele("10", 11, "G", "C"),  # near the chromosome start: no result
        VCFAllele("10", 94077, "A", "C"),
        VCFAllele("10", 94555, "C", "T"),
    ]
    expected = [spliceai_annotator.annotate(a, {}) for a in annotatables]
    mocker.patch.object(
        spliceai_annotator, "MAX_ALLELES_PER_PREDICTION", new=2)
    predict_spy = mocker.spy(spliceai_annotator, "_predict_batch")

    result = spliceai_annotator.batch_annotate(
        annotatables, [{} for _ in annotatables])

    alleles_per_call = [
        len({req.batch_index for req in call.args[0]})
        for call in predict_spy.call_args_list
    ]
    assert alleles_per_call == [2, 1, 1]
    assert result == expected


def test_spliceai_batch_annotate_builds_each_chunk_after_the_last_predict(
    spliceai_annotator: SpliceAIAnnotator,
    mocker: pytest_mock.MockerFixture,
) -> None:
    """The windows of a chunk are built only after the previous predict."""
    annotatables = [
        VCFAllele("10", 94076, "C", "T"),
        VCFAllele("10", 94077, "A", "C"),
        VCFAllele("10", 94555, "C", "T"),
        VCFAllele("10", 94076, "C", "G"),
        VCFAllele("10", 94077, "A", "G"),
    ]
    mocker.patch.object(
        spliceai_annotator, "MAX_ALLELES_PER_PREDICTION", new=2)
    events: list[str] = []
    build = spliceai_annotator._annotation_requests
    predict = spliceai_annotator._predict_batch

    def spy_build(*args: Any, **kwargs: Any) -> Any:
        events.append("build")
        return build(*args, **kwargs)

    def spy_predict(*args: Any, **kwargs: Any) -> Any:
        events.append("predict")
        return predict(*args, **kwargs)

    mocker.patch.object(
        spliceai_annotator, "_annotation_requests", side_effect=spy_build)
    mocker.patch.object(
        spliceai_annotator, "_predict_batch", side_effect=spy_predict)

    spliceai_annotator.batch_annotate(
        annotatables, [{} for _ in annotatables])

    assert events == [
        "build", "build", "predict",
        "build", "build", "predict",
        "build", "predict",
    ]
