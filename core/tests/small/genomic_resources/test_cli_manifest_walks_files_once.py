# pylint: disable=W0621,C0114,C0116
"""The manifest step of ``repo-repair`` walks the files of a resource once.

The ``.dvc`` entries and the manifest check of one resource read the same
files with no write between them, so they share one walk. The check of
``refuse_dvc_directory_outputs`` runs before any write and keeps its own
walk (gain#2564).
"""
import pathlib

import pytest
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.fsspec_protocol import FsspecReadWriteProtocol
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.repository_manifest import ResourceScan
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.table_score_builder import a_position_score


@pytest.fixture
def repaired_grr(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repaired GRR of one position score."""
    a_grr() \
        .with_resource(
            "pos",
            a_position_score()
            .with_score("phastCons", "float")
            .with_data("""
                chrom  pos_begin  pos_end  phastCons
                1      10         15       0.02
                1      17         19       0.03
            """)) \
        .build_repo(tmp_path)
    cli_manage(["repo-repair", "-R", str(tmp_path), "-j", "1"])
    return tmp_path


@pytest.fixture
def scanned_resources(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ids of the resources whose files were walked, one per walk."""
    scanned: list[str] = []
    real_scan = FsspecReadWriteProtocol.scan_resource_entries

    def scan_resource_entries(
        self: FsspecReadWriteProtocol, resource: GenomicResource,
    ) -> ResourceScan:
        scanned.append(resource.resource_id)
        return real_scan(self, resource)

    monkeypatch.setattr(
        FsspecReadWriteProtocol, "scan_resource_entries",
        scan_resource_entries)
    return scanned


def test_a_repair_of_an_unchanged_grr_walks_each_resource_twice(
    repaired_grr: pathlib.Path,
    scanned_resources: list[str],
) -> None:
    """One walk before any write, and one for the manifest step."""
    cli_manage(["repo-repair", "-R", str(repaired_grr), "-j", "1"])

    assert scanned_resources == ["pos", "pos"]
