# pylint: disable=W0621,C0114,C0116,W0212,W0613

import os
import pathlib
import textwrap
from collections.abc import Sequence
from typing import Any

import pytest
from gain.annotation.annotatable import Annotatable
from gain.annotation.annotation_config import (
    AnnotationConfigurationError,
    AnnotatorInfo,
    Attribute,
    AttributeConfig,
    ParamsUsageMonitor,
)
from gain.annotation.annotation_pipeline import Annotator, AttributeSpec
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)
from gain.genomic_resources.testing import (
    convert_to_tab_separated,
    setup_denovo,
    setup_directories,
    setup_genome,
    setup_gzip,
)

from tests.small.liftover_formats import CHAIN_FORMATS, grr_in_chain_format


def typed_attribute(
    name: str, value_type: str, *, attribute_type: str = "attribute",
) -> Attribute:
    """An attribute carrying a spec, so a ``DummyAnnotator`` has a TYPE.

    The spec is what an upstream consumer checks -- the gene-list
    builders gate on ``attribute_type``, and the pipeline's not-found
    refusal lists it beside the name.
    """
    return Attribute(
        name=name, source=name,
        spec=AttributeSpec(
            source=name, value_type=value_type, description="",
            attribute_type=attribute_type),
    )


def assert_refuses_empty_resource_id(
    excinfo: pytest.ExceptionInfo[AnnotationConfigurationError],
    annotator_type: str,
    parameter: str,
) -> None:
    """The pipeline refused an explicit empty resource id by name.

    The cause names the annotator and the parameter a curator has to
    fix, and carries neither ``<>`` nor ``None`` -- the two spellings
    the empty id takes when it is resolved instead of refused.
    """
    cause = excinfo.value.__cause__
    assert isinstance(cause, ValueError)
    assert annotator_type in str(cause)
    assert parameter in str(cause)
    assert "<>" not in str(cause)
    assert "None" not in str(cause)


def _params_dict(
    parameters: dict[str, Any] | ParamsUsageMonitor,
) -> dict[str, Any]:
    if isinstance(parameters, ParamsUsageMonitor):
        return parameters.as_dict()
    return parameters


def _params_monitor(
    parameters: dict[str, Any] | ParamsUsageMonitor,
) -> ParamsUsageMonitor:
    if isinstance(parameters, ParamsUsageMonitor):
        return parameters
    return ParamsUsageMonitor(parameters)


class DummyAnnotator(Annotator):
    """A dummy annotator that does nothing."""

    def __init__(
        self,
        attributes: Sequence[AttributeConfig | Attribute] | None = None,
        dependencies: tuple[str, ...] = (),
    ) -> None:
        self.dependencies = dependencies
        attr_inputs = attributes or []
        attr_configs: list[AttributeConfig] = [
            AttributeConfig(
                name=a.name, source=a.source,
                internal=a.internal, parameters=_params_dict(a.parameters),
            )
            for a in attr_inputs
        ]
        info = AnnotatorInfo(
            "dummy_annotator",
            annotator_id="dummy",
            attributes=attr_configs,
            parameters={},
        )
        super().__init__(None, info)
        self._dummy_attributes: list[Attribute] = [
            Attribute(
                name=a.name,
                source=a.source,
                internal=a.internal,
                parameters=_params_monitor(a.parameters),
                # An ``Attribute`` may carry a spec, so a test can say
                # what TYPE the dummy provides; an ``AttributeConfig``
                # has none, and the pipeline sees a typeless attribute.
                spec=getattr(a, "spec", None),
            )
            for a in attr_inputs
        ]
        self.index = 0

    @property
    def attributes(self) -> list[Attribute]:
        return self._dummy_attributes

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return {}

    @property
    def used_context_attributes(self) -> tuple[str, ...]:
        return self.dependencies

    def open(self) -> Annotator:
        """Reset the annotator state."""
        self.index = 0
        super().open()
        return self

    def annotate(
        self, annotatable: Annotatable | None,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Produce annotation attributes for an annotatable."""
        if annotatable is None:
            return {}
        self.index += 1
        return {"index": self.index, "annotatable": annotatable}


def relative_to_this_test_folder(path: str) -> str:
    return os.path.join(os.path.dirname(os.path.realpath(__file__)), path)


@pytest.fixture(scope="session")
def work_dir() -> str:
    return relative_to_this_test_folder("fixtures")


@pytest.fixture(scope="module")
def annotate_directory_fixture(
    tmp_path_factory: pytest.TempPathFactory,
) -> pathlib.Path:
    root_path = tmp_path_factory.mktemp("annotate_tests_fixtures")
    setup_directories(
        root_path,
        {
            "annotation.yaml": """
                - position_score: one
            """,
            "annotation_duplicate.yaml": """
                - position_score: one
                - position_score: one
            """,
            "annotation_multiallelic.yaml": """
                - allele_score:
                    resource_id: two
            """,
            "annotation_forbidden_symbols.yaml": """
                - allele_score: three
            """,
            "annotation_quotes_in_description.yaml": """
                - position_score: four
            """,
            "annotation_repeated_attributes.yaml": """
                - position_score: one
                - position_score: four
            """,
            "annotation_internal_attributes.yaml": """
                - position_score:
                    resource_id: one
                    attributes:
                    - source: score
                      name: score_1
                - position_score:
                    resource_id: four
                    attributes:
                    - source: score
                      name: score_4
                      internal: true
            """,
            "grr.yaml": f"""
                id: mm
                type: dir
                directory: "{root_path}/grr"
            """,
            "grr": {
                "one": {
                    "genomic_resource.yaml": """
                        type: position_score
                        table:
                            filename: data.txt
                        scores:
                        - id: score
                          type: float
                          desc: |
                                The phastCons computed over the tree of 100
                                verterbrate species
                          name: s1
                    """,
                },
                "two": {
                    "genomic_resource.yaml": """
                        type: allele_score
                        table:
                            filename: data.txt
                            reference:
                              name: reference
                            alternative:
                              name: alternative
                        scores:
                        - id: score
                          type: float
                          name: s1
                    """,
                },
                "three": {
                    "genomic_resource.yaml": """
                        type: allele_score
                        table:
                            filename: data.txt
                            reference:
                              name: reference
                            alternative:
                              name: alternative
                        scores:
                        - id: score
                          type: str
                          name: s1
                    """,
                },
                "four": {
                    "genomic_resource.yaml": """
                        type: position_score
                        table:
                            filename: data.txt
                        scores:
                        - id: score
                          type: float
                          desc: |
                                The "phastCons" computed over the tree of 100
                                verterbrate species
                          name: s1
                    """,
                },
                "res_pipeline": {
                    "annotation.yaml": """
                        - position_score: one
                    """,
                    "genomic_resource.yaml": """
                        type: annotation_pipeline
                        filename: annotation.yaml
                    """,
                },
                # `one` and `four` both publish a score named `score`, so a
                # pipeline over the pair only builds when the caller allows
                # repeated attributes.
                "res_pipeline_repeated": {
                    "annotation.yaml": """
                        - position_score: one
                        - position_score: four
                    """,
                    "genomic_resource.yaml": """
                        type: annotation_pipeline
                        filename: annotation.yaml
                    """,
                },
                "test_genome": {
                    "genomic_resource.yaml": """
                        type: genome
                        filename: genome.fa
                    """,
                },
            },
        },
    )
    one_content = textwrap.dedent("""
        chrom  pos_begin  s1
        chr1   23         0.1
        chr1   24         0.2
        chr2   33         0.3
        chr2   34         0.4
        chr3   43         0.5
        chr3   44         0.6
        chr4   53         0.1234567890123456789
    """)
    two_content = textwrap.dedent("""
        chrom  pos_begin  reference  alternative  s1
        chr1   23         C          T            0.1
        chr1   23         C          A            0.2
        chr1   24         C          A            0.3
        chr1   24         C          G            0.4
        chr1   25         C          G            0.4
    """)
    three_content = textwrap.dedent("""
        chrom  pos_begin  reference  alternative  s1
        chr1   23         C          A            a;b
        chr1   24         C          A            c,d
        chr1   25         C          A            e||f
    """)
    four_content = textwrap.dedent("""
        chrom  pos_begin  s1
        chr1   23         0.101
        chr1   24         0.201
        chr2   33         0.301
        chr2   34         0.401
        chr3   43         0.501
        chr3   44         0.601
    """)

    setup_denovo(root_path / "grr" / "one" / "data.txt", one_content)
    setup_denovo(root_path / "grr" / "two" / "data.txt", two_content)
    setup_denovo(root_path / "grr" / "three" / "data.txt", three_content)
    setup_denovo(root_path / "grr" / "four" / "data.txt", four_content)

    setup_genome(
        root_path / "grr" / "test_genome" / "genome.fa",
        textwrap.dedent(f"""
        >chr1
        {25 * 'ACGT'}
        >chr2
        {25 * 'ACGT'}
        >chr3
        {25 * 'ACGT'}
        >chr4
        {25 * 'ACGT'}
        """))

    return root_path


@pytest.fixture(scope="module")
def annotation_grr(
    annotate_directory_fixture: pathlib.Path,
) -> GenomicResourceRepo:
    return build_genomic_resource_repository(
        file_name=str(annotate_directory_fixture / "grr.yaml"))


_LIFTOVER_RESOURCES = {
    "target_genome": {
        "genomic_resource.yaml": textwrap.dedent("""
            type: genome
            filename: genome.fa
        """),
    },
    "source_genome": {
        "genomic_resource.yaml": textwrap.dedent("""
            type: genome
            filename: genome.fa
        """),
    },
    "liftover_chain": {
        "genomic_resource.yaml": textwrap.dedent("""
            type: liftover_chain

            filename: liftover.chain.gz
        """),
    },
}
#
# The initial header line of a chain starts with the keyword chain,
# followed by 11 required attribute values, and ends with a blank line.
#
# The attributes include:
#
# score -- chain score
# tName -- chromosome (reference/target sequence); source contig;
# tSize -- chromosome size (reference/target sequence); full length of the
#          source chromosome;
# tStrand -- strand (reference/target sequence); must be +
# tStart -- alignment start position (reference/target sequence);
#           Start of source region
# tEnd -- alignment end position (reference/target sequence);
#         End of source region
# qName -- chromosome (query sequence); target chromosome name;
# qSize -- chromosome size (query sequence); Full length of the chromosome
# qStrand -- strand (query sequence); + or -
# qStart -- alignment start position (query sequence); target start;
# qEnd -- alignment end position (query sequence); target end;
# id -- chain ID
#
# Block format:
# Alignment data lines contain three required attribute values:

# size dt dq
# size -- the size of the ungapped alignment
# dt -- the difference between the end of this block and the beginning
#       of the next block (reference/target sequence)
# dq -- the difference between the end of this block and the beginning
#       of the next block (query sequence)
#
# The last line of the alignment section contains only one number: the
# ungapped alignment size of the last block.
#


def setup_liftover_ex4(
    root_path: pathlib.Path, chain_format: str = "chain",
) -> GenomicResourceRepo:
    """Write the ex4 liftover GRR at ``root_path`` and return it.

    Contig ``21`` has a chain gap at position 30. Contig ``Y`` is
    aligned from its first base.
    """
    setup_directories(root_path, _LIFTOVER_RESOURCES)
    setup_gzip(
        root_path / "liftover_chain" / "liftover.chain.gz",
        convert_to_tab_separated("""
        chain 2200 22 40 + 20 40 chr22 20 + 0 20 4a
        20 0 0
        0

        chain 1800 18 40 + 20 40 chr18 20 + 0 20 4b
        20 0 0
        0

        chain 2300 X 40 + 20 40 chrX 20 + 0 20 4c
        20 0 0
        0

        chain 2100 21 40 + 20 39 chr21 20 + 0 20 4d
        9 1 2
        9 0 0
        0

        chain 1900 Y 10 + 0 10 chrY 10 + 0 10 4e
        10 0 0
        0

        """),
    )
    setup_genome(
        root_path / "source_genome" / "genome.fa",
        textwrap.dedent("""
            >22
            NNNNNNNNNNNNNNNNNNNN
            NNNATAAAGACATAAANNNN
            #  ATAAAGGCATAAA
            >18
            NNNNNNNNNNNNNNNNNNNN
            NNAATTGGCGATGTTTCTTG
            >X
            NNNNNNNNNNNNNNNNNNNN
            NNNGTGAGACTTATCTANNN
            >21
            NNNNNNNNNNNNNNNNNNNN
            NNNTTCTTTCTTTTTTNNNN
            >Y
            ACGTACGTAC
            """),
    )
    setup_genome(
        root_path / "target_genome" / "genome.fa",
        textwrap.dedent("""
            >chr22
            NNNATAAAGGCATAAANNNN
            >chr18
            NNAATTGGTGATGCTTCTTG
            >chrX
            NNNGTGAGATTTATCTANNN
            >chr21
            NNNNTTCTTTTTTTTTTTNN
            >chrY
            ACGTACGTAC
            """),
    )

    return grr_in_chain_format(root_path, chain_format)


@pytest.fixture(params=CHAIN_FORMATS)
def liftover_ex4_grr(
        request: pytest.FixtureRequest,
        tmp_path_factory: pytest.TempPathFactory) -> GenomicResourceRepo:
    return setup_liftover_ex4(
        tmp_path_factory.mktemp("liftover_ex4_grr"), request.param)


def setup_liftover_ex3(
    root_path: pathlib.Path, chain_format: str = "chain",
) -> GenomicResourceRepo:
    """Write the ex3 liftover GRR at ``root_path`` and return it.

    The one chain maps contig ``10`` onto the minus strand of ``chr10``.
    """
    setup_directories(root_path, _LIFTOVER_RESOURCES)
    setup_gzip(
        root_path / "liftover_chain" / "liftover.chain.gz",
        convert_to_tab_separated("""
        chain 1000 10 60 + 30 55 chr10 30 - 5 30 3a
        25 0 0
        0

        """),
    )
    setup_genome(
        root_path / "source_genome" / "genome.fa",
        textwrap.dedent("""
            >10
            NNNNNNNNNNNNNNNNNNNNNNNNNNNNNN
            NNNGCCTAAGATAATAATTGCTGGNNNNNN
            """),
    )
    setup_genome(
        root_path / "target_genome" / "genome.fa",
        textwrap.dedent("""
            >chr10
            NNNNCCAGCAATTATCTTAGGNNNNNNNNN
            """),
    )

    return grr_in_chain_format(root_path, chain_format)


@pytest.fixture(params=CHAIN_FORMATS)
def liftover_ex3_grr(
        request: pytest.FixtureRequest,
        tmp_path_factory: pytest.TempPathFactory) -> GenomicResourceRepo:
    return setup_liftover_ex3(
        tmp_path_factory.mktemp("liftover_ex3_grr"), request.param)
