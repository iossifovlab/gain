# pylint: disable=W0621,C0114,C0116,W0212,W0613,too-many-lines
import pathlib
import textwrap
from typing import Any

import pytest
import pytest_mock
from gain.annotation.annotatable import VCFAllele
from gain.annotation.annotation_config import AnnotationConfigurationError
from gain.annotation.annotation_factory import load_pipeline_from_yaml
from gain.annotation.effect_annotator import EffectAnnotatorAdapter
from gain.effect_annotation.effect import AnnotationEffect
from gain.genomic_resources.genomic_context_base import (
    SimpleGenomicContext,
)
from gain.genomic_resources.reference_genome import (
    build_reference_genome_from_resource_id,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.testing import (
    build_filesystem_test_repository,
    setup_gene_models,
    setup_genome,
)
from gain.testing.t4c8_import import GENOME_CONTENT, GMM_CONTENT

from tests.small.annotation.conftest import assert_refuses_empty_resource_id


@pytest.fixture
def grr(tmp_path: pathlib.Path) -> GenomicResourceRepo:
    setup_genome(tmp_path / "t4c8_genome" / "chrAll.fa", GENOME_CONTENT)
    setup_genome(tmp_path / "t4c8_genome_implicit_A" / "chrAll.fa",
                 GENOME_CONTENT)
    setup_genome(tmp_path / "t4c8_genome_implicit_B" / "chrAll.fa",
                 GENOME_CONTENT)

    setup_gene_models(
        tmp_path / "t4c8_genes" / "genes.txt",
        GMM_CONTENT,
        config=textwrap.dedent("""
            type: gene_models
            filename: genes.txt
            format: refflat
            meta:
              labels:
                reference_genome: t4c8_genome_implicit_A
        """))

    setup_gene_models(
        tmp_path / "t4c8_genes_ALT" / "genes.txt",
        GMM_CONTENT, fileformat="refflat")

    return build_filesystem_test_repository(tmp_path)


def test_effect_annotator_resources(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    genome = "t4c8_genome"
    gene_models = "t4c8_genes"
    config = textwrap.dedent(f"""
        - effect_annotator:
            genome: {genome}
            gene_models: {gene_models}
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert {res.get_id() for res in annotator.resources} == {
            genome,
            gene_models,
        }


def test_effect_annotator_documentation(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    pipeline_config = textwrap.dedent("""
        - effect_annotator:
            genome: t4c8_genome
            gene_models: t4c8_genes
        """)
    pipeline = load_pipeline_from_yaml(pipeline_config, grr, work_dir=tmp_path)
    att = pipeline.get_attribute_info("worst_effect")
    assert att is not None
    assert "Worst" in att.documentation


def test_effect_annotator_implicit_genome_from_gene_models(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    genome = "t4c8_genome_implicit_A"
    gene_models = "t4c8_genes"
    config = textwrap.dedent(f"""
        - effect_annotator:
            gene_models: {gene_models}
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert {res.get_id() for res in annotator.resources} == {
            genome,
            gene_models,
        }


def test_effect_annotator_implicit_genome_from_preamble(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    genome = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        preamble:
          input_reference_genome: {genome}
        annotators:
          - effect_annotator:
              gene_models: {gene_models}
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert {res.get_id() for res in annotator.resources} == {
            genome,
            gene_models,
        }


def test_effect_annotator_implicit_genome_from_context(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    genome_id = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        - effect_annotator:
            gene_models: {gene_models}
        """)

    genome = build_reference_genome_from_resource_id(genome_id, grr)
    context = SimpleGenomicContext(
        context_objects={"reference_genome": genome}, source="test_context")
    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = context

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert {res.get_id() for res in annotator.resources} == {
            genome_id,
            gene_models,
        }


def test_effect_annotator_with_no_genome_anywhere_says_so(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """The last resort is a message about the genome, not about the GRR.

    Nothing in the chain supplies an id -- no ``genome:`` parameter, no
    ``reference_genome`` label on ``t4c8_genes_ALT``, a genome-less
    preamble -- and the context is empty.  The annotator's own
    descriptive error is what a curator can act on; before gain#1055 the
    empty id was resolved instead and the repository's ``resource <>
    (None) not found`` surfaced in its place.
    """
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        preamble:
          summary: a preamble that declares no reference genome
        annotators:
          - effect_annotator:
              gene_models: {gene_models}
        """)

    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = SimpleGenomicContext(
        context_objects={}, source="test_context")

    with pytest.raises(AnnotationConfigurationError) as excinfo:
        load_pipeline_from_yaml(config, grr, work_dir=tmp_path)

    cause = excinfo.value.__cause__
    assert isinstance(cause, ValueError)
    assert "has no reference genome" in str(cause)
    assert "<>" not in str(cause)


def test_effect_annotator_refuses_an_empty_gene_models_id(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """An explicit ``gene_models: ""`` is refused by name (gain#1101)."""
    config = textwrap.dedent("""
        - effect_annotator:
            gene_models: ""
        """)

    with pytest.raises(AnnotationConfigurationError) as excinfo:
        load_pipeline_from_yaml(config, grr, work_dir=tmp_path)

    assert_refuses_empty_resource_id(excinfo, "effect_annotator", "gene_models")


def test_effect_annotator_refuses_an_empty_genome_id(
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """An explicit ``genome: ""`` is refused, not read as "not configured".

    ``t4c8_genes`` carries a ``reference_genome`` label, so a fallback
    is available: the refusal must win over it (gain#1101).  An empty id
    is a templating accident; hiding it behind a fallback is the same
    mistake as resolving it.
    """
    config = textwrap.dedent("""
        - effect_annotator:
            gene_models: t4c8_genes
            genome: ""
        """)

    with pytest.raises(AnnotationConfigurationError) as excinfo:
        load_pipeline_from_yaml(config, grr, work_dir=tmp_path)

    assert_refuses_empty_resource_id(excinfo, "effect_annotator", "genome")


def test_effect_annotator_genomeless_preamble_uses_the_context(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """The same fall-through, with a preamble that declares no genome.

    ``find_annotator_reference_genome`` ends its ``or`` chain on the
    preamble's ``input_reference_genome``, so a pipeline whose preamble
    carries only a ``summary`` must fall through past that operand to
    the context genome.  gain#1055 is the regression this guards: the
    undeclared genome was read as a configured one, and annotation died
    resolving resource id ``""`` instead of reaching the context.

    ``t4c8_genes_ALT`` declares no ``reference_genome`` label, so the
    preamble really is the last operand standing before the context.
    """
    genome_id = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        preamble:
          summary: a preamble that declares no reference genome
        annotators:
          - effect_annotator:
              gene_models: {gene_models}
        """)

    genome = build_reference_genome_from_resource_id(genome_id, grr)
    context = SimpleGenomicContext(
        context_objects={"reference_genome": genome}, source="test_context")
    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = context

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert annotator.resource_ids == {genome_id, gene_models}


@pytest.mark.parametrize(
    "effects, target_gene_list, expected_gene_list", [
        (["CNV+", "frame-shift"], "CNV", ["gene1"]),
        (["frame-shift", "CNV+"], "CNV", ["gene2"]),
        (["CNV-", "CNV+"], "CNV", ["gene1", "gene2"]),
        (["CNV-", "CNV+"], "CNV+", ["gene2"]),
        (["nonsense", "CNV+"], "coding", ["gene1"]),
        (["nonsense", "CNV+"], "nonsynonymous", ["gene1"]),
        (["intron", "CNV+"], "noncoding", ["gene1"]),
        (["frame-shift", "CNV+"], "LGDs", ["gene1"]),
        (["3'UTR", "CNV+"], "UTRs", ["gene1"]),
        (["3'UTR", "CNV+"], "3'UTR", ["gene1"]),
        (["3'UTR-intron", "CNV+"], "3'UTR-intron", ["gene1"]),
        (["5'UTR", "CNV+"], "5'UTR", ["gene1"]),
        (["5'UTR-intron", "CNV+"], "5'UTR-intron", ["gene1"]),
        (["frame-shift", "CNV+"], "frame-shift", ["gene1"]),
        (["intergenic", "CNV+"], "intergenic", ["gene1"]),
        (["intron", "CNV+"], "intron", ["gene1"]),
        (["missense", "CNV+"], "missense", ["gene1"]),
        (["no-frame-shift", "CNV+"], "no-frame-shift", ["gene1"]),
        (
            ["no-frame-shift-newStop", "CNV+"],
            "no-frame-shift-newStop", ["gene1"],
        ),
        (["noEnd", "CNV+"], "noEnd", ["gene1"]),
        (["noStart", "CNV+"], "noStart", ["gene1"]),
        (["non-coding", "CNV+"], "non-coding", ["gene1"]),
        (["non-coding-intron", "CNV+"], "non-coding-intron", ["gene1"]),
        (["nonsense", "CNV+"], "nonsense", ["gene1"]),
        (["splice-site", "CNV+"], "splice-site", ["gene1"]),
        (["synonymous", "CNV+"], "synonymous", ["gene1"]),
        (["CDS", "CNV+"], "CDS", ["gene1"]),
        (["CNV-", "CNV+"], "CNV-", ["gene1"]),
    ],
)
def test_effect_annotator_gene_lists(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    effects: list[str],
    target_gene_list: str,
    expected_gene_list: list[str],
    tmp_path: pathlib.Path,
) -> None:
    genome_id = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        - effect_annotator:
            gene_models: {gene_models}
            genome: {genome_id}
            attributes:
              - gene_list
              - {target_gene_list}_gene_list
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    annotation_effects = [
        AnnotationEffect(effect) for effect in effects
    ]

    for idx, eff in enumerate(annotation_effects, start=1):
        eff.gene = f"gene{idx}"

    with annotation_pipeline.open() as pipeline:
        annotate_context: dict[str, Any] = {}
        annotator = pipeline.annotators[0]
        assert isinstance(annotator, EffectAnnotatorAdapter)
        mocker.patch.object(
            annotator.effect_annotator, "annotate_allele",
            return_value=annotation_effects,
        )
        annotatable = VCFAllele("chr1", 1, "A", "T")
        result = annotator.annotate(annotatable, annotate_context)
        assert result[f"{target_gene_list}_gene_list"] == expected_gene_list


@pytest.mark.parametrize(
    "attribute, expected", [
        ("worst_effect", False),
        ("gene_effects", False),
        ("worst_effect_genes", False),
        ("worst_effect_gene_list", True),
    ],
)
def test_effect_annotator_attributes(
    grr: GenomicResourceRepo,
    attribute: str,
    expected: bool,
    tmp_path: pathlib.Path,
) -> None:
    genome = "t4c8_genome"
    gene_models = "t4c8_genes"
    config = textwrap.dedent(f"""
        - effect_annotator:
            genome: {genome}
            gene_models: {gene_models}
            attributes:
              - {attribute}
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]

        assert len(annotator.attributes) == 1
        attr = annotator.attributes[0]
        assert attr.name == attribute
        assert attr.internal == expected


# ``expected_genes`` is the deterministic worst-effect-first order of the
# ``genes`` column: ``AnnotationEffect.genes`` sorts by severity descending
# (SEVERITY: CNV+/CNV- = 35, frame-shift = 22, nonsense = 21), so for
# ["frame-shift", "CNV+"] the CNV+ gene (gene2) precedes the frame-shift gene
# (gene1). Equal-severity effects keep source order (stable sort).
@pytest.mark.parametrize(
    "effects, target_effect, expected_target_genes, expected_genes", [
        (["CNV+", "frame-shift"], "CNV", ["gene1"], ["gene1", "gene2"]),
        (["frame-shift", "CNV+"], "CNV", ["gene2"], ["gene2", "gene1"]),
        (["CNV-", "CNV+"], "CNV", ["gene1", "gene2"], ["gene1", "gene2"]),
        (["CNV-", "CNV+"], "CNV+", ["gene2"], ["gene1", "gene2"]),
        (["frame-shift", "nonsense"], "LGDs", ["gene1", "gene2"],
         ["gene1", "gene2"]),
    ],
)
def test_effect_annotator_gene_lists_aggregator(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    effects: list[str],
    target_effect: str,
    expected_target_genes: list[str],
    expected_genes: list[str],
    tmp_path: pathlib.Path,
) -> None:
    genome_id = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        - effect_annotator:
            gene_models: {gene_models}
            genome: {genome_id}
            attributes:
              - source: gene_list
                name: genes
                gene_list_aggregator: join(|)
              - source: {target_effect}_gene_list
                name: {target_effect}_genes
                gene_list_aggregator: join(|)
        """)

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    annotation_effects = [
        AnnotationEffect(effect) for effect in effects
    ]

    for idx, eff in enumerate(annotation_effects, start=1):
        eff.gene = f"gene{idx}"

    with annotation_pipeline.open() as pipeline:
        annotate_context: dict[str, Any] = {}
        annotator = pipeline.annotators[0]
        assert isinstance(annotator, EffectAnnotatorAdapter)
        mocker.patch.object(
            annotator.effect_annotator, "annotate_allele",
            return_value=annotation_effects,
        )
        annotatable = VCFAllele("chr1", 1, "A", "T")
        result = annotator.annotate(annotatable, annotate_context)
        assert result[
            f"{target_effect}_genes"] == "|".join(expected_target_genes)
        assert result["genes"] == "|".join(expected_genes)


def test_effect_annotator_preamble_genome_wins_over_the_context(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """Precedence, pinned against a context that could have won.

    The sibling ``..._implicit_genome_from_preamble`` test leaves the
    context unpatched, so it shows only that the preamble beats nothing.
    Here the context holds a different genome, so an inverted precedence
    would show up as the wrong resource rather than as no resource.
    """
    preamble_genome = "t4c8_genome_implicit_A"
    context_genome = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        preamble:
          input_reference_genome: {preamble_genome}
        annotators:
          - effect_annotator:
              gene_models: {gene_models}
        """)

    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = SimpleGenomicContext(
        context_objects={
            "reference_genome": build_reference_genome_from_resource_id(
                context_genome, grr),
        },
        source="test_context")

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert annotator.resource_ids == {preamble_genome, gene_models}


def test_effect_annotator_genome_parameter_wins_over_everything(
    mocker: pytest_mock.MockerFixture,
    grr: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    """The head of the chain, with every later operand also populated."""
    parameter_genome = "t4c8_genome"
    preamble_genome = "t4c8_genome_implicit_A"
    context_genome = "t4c8_genome_implicit_B"
    gene_models = "t4c8_genes_ALT"
    config = textwrap.dedent(f"""
        preamble:
          input_reference_genome: {preamble_genome}
        annotators:
          - effect_annotator:
              genome: {parameter_genome}
              gene_models: {gene_models}
        """)

    mocker.patch(
        "gain.annotation.utils.get_genomic_context",
    ).return_value = SimpleGenomicContext(
        context_objects={
            "reference_genome": build_reference_genome_from_resource_id(
                context_genome, grr),
        },
        source="test_context")

    annotation_pipeline = load_pipeline_from_yaml(
        config, grr, work_dir=tmp_path)

    with annotation_pipeline.open() as pipeline:
        annotator = pipeline.annotators[0]
        assert annotator.resource_ids == {parameter_genome, gene_models}
