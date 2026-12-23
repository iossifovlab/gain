# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""Fixtures shared by the gene-models test modules.

Formatting a GTF record, building a resource out of the records,
locating an on-disk fixture, and saying what counts as an unchanged
parse live here. The columns that differ per GTF flavour -- chromosome,
source, strand -- are keyword arguments of `gtf_record`, so a module
states only the ones it varies.
"""
import os
import pathlib
from collections.abc import Callable

import pytest
import pytest_mock
from gain.genomic_resources.gene_models.gene_models import GeneModels
from gain.genomic_resources.gene_models.gene_models_factory import (
    build_gene_models_from_file,
    build_gene_models_from_resource,
)
from gain.genomic_resources.memo import WeakMemo
from gain.genomic_resources.testing import build_inmemory_test_resource


def gtf_attributes(**keys: str) -> str:
    """Render a GTF attributes column, one ``key "value";`` per pair."""
    return " ".join(f'{key} "{value}";' for key, value in keys.items())


def gtf_record(
    feature: str, start: int, end: int, attributes: str, *,
    chrom: str = "X", source: str = "test", strand: str = "+",
) -> str:
    """Format one well-formed nine-column GTF record, without a newline.

    Score and frame are always ``.``. A test whose subject is a
    malformed row -- a missing column, say -- spells that row out
    instead.
    """
    return "\t".join([
        chrom, source, feature, str(start), str(end), ".", strand, ".",
        attributes,
    ])


def build_from_content(
    tmp_path: pathlib.Path, name: str, content: str,
) -> GeneModels:
    """Write `content` to a named file and build gene models from it.

    The name matters: the inference diagnostics name the file they could
    not read, so the file name is part of what some tests assert on.
    """
    path = tmp_path / name
    path.write_text(content)
    return build_gene_models_from_file(str(path))


def transcript_digest(gene_models: GeneModels) -> dict[str, tuple]:
    """Reduce parsed models to what an invariance test compares.

    Every field a record could reach: the transcript bounds, the coding
    interval, and each exon with the frame derived from that interval.
    Shared so that a test asserting "parses as if these records were
    absent" cannot quietly compare fewer fields than its sibling -- the
    failure mode is a test that passes because it discarded the value
    that varied.
    """
    return {
        tr_id: (
            tm.tx, tm.cds,
            tuple((exon.start, exon.stop, exon.frame) for exon in tm.exons),
        )
        for tr_id, tm in gene_models.transcript_models.items()
    }


@pytest.fixture
def gtf_gene_models() -> Callable[..., GeneModels]:
    """Build loaded gene models from a GTF of the given records.

    ``gene_mapping`` is the body of an alternative-names table, header
    included, wired up through the resource config.
    """
    def _build(
        *records: str,
        gene_mapping: str | None = None,
    ) -> GeneModels:
        config = "type: gene_models, filename: genes.gtf, format: gtf"
        content = {"genes.gtf": "\n".join(records) + "\n"}
        if gene_mapping is not None:
            config += ", gene_mapping: names.txt"
            content["names.txt"] = gene_mapping
        content["genomic_resource.yaml"] = f"{{{config}}}"

        res = build_inmemory_test_resource(content=content)
        return build_gene_models_from_resource(res).load()

    return _build


@pytest.fixture
def fixture_dirname() -> Callable[[str], str]:
    """Resolve a filename against this directory's ``fixtures/`` tree."""
    def _fixture_dirname(filename: str) -> str:
        return os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            "fixtures",
            filename)

    return _fixture_dirname


@pytest.fixture
def clean_gene_models_cache(
    mocker: pytest_mock.MockerFixture,
) -> None:
    """Empty both gene-models caches for this test.

    The factories memoise what they build while anything holds it, so
    without this a module can get back an instance that another test
    loaded and still holds.
    """
    mocker.patch(
        "gain.genomic_resources.gene_models."
        "gene_models_factory._FILE_CACHE",
        WeakMemo())
    mocker.patch(
        "gain.genomic_resources.gene_models."
        "gene_models_factory._RESOURCE_CACHE",
        WeakMemo())
