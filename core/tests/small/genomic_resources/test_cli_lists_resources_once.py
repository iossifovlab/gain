# pylint: disable=W0621,C0114,C0116,W0212
"""One ``grr_manage`` run lists the resources of the repository once.

The statistics step and the page step of ``repo-repair`` and ``repo-info``
read the same directory. Each list of the resources there is a scan of
every ``genomic_resource.yaml`` and ``.MANIFEST`` (gain#2563).
"""
import pathlib
from collections.abc import Generator

import pytest
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.cli_common import CommandResult, _create_proto
from gain.genomic_resources.cli_info import _regenerate_resource_pages
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadWriteProtocol,
    build_fsspec_protocol,
)
from gain.genomic_resources.group_repository import GenomicResourceGroupRepo
from gain.genomic_resources.repository import (
    GenomicResource,
    GenomicResourceProtocolRepo,
)
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.reference_genome_builder import (
    a_reference_genome,
)
from gain.genomic_resources.testing.table_score_builder import a_position_score


@pytest.fixture
def repaired_grr(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repaired GRR of a genome and a score labelled with it."""
    a_grr() \
        .with_resource(
            "genome", a_reference_genome().with_chromosome("1", "A" * 40)) \
        .with_resource(
            "pos",
            a_position_score()
            .with_score("phastCons", "float")
            .with_tabix()
            .with_labels(reference_genome="genome")
            .with_data("""
                chrom  pos_begin  pos_end  phastCons
                1      10         15       0.02
                1      17         19       0.03
            """)) \
        .build_repo(tmp_path)
    cli_manage(["repo-repair", "-R", str(tmp_path), "-j", "1"])
    return tmp_path


@pytest.fixture
def listed_protos(
    monkeypatch: pytest.MonkeyPatch,
) -> list[FsspecReadWriteProtocol]:
    """The protocols that list their resources, one entry per list."""
    listed: list[FsspecReadWriteProtocol] = []
    real_collect = FsspecReadWriteProtocol.collect_all_resources

    def collect_all_resources(
        self: FsspecReadWriteProtocol,
    ) -> Generator[GenomicResource, None, None]:
        listed.append(self)
        return real_collect(self)

    monkeypatch.setattr(
        FsspecReadWriteProtocol, "collect_all_resources",
        collect_all_resources)
    return listed


@pytest.mark.parametrize("command", ["repo-repair", "repo-info"])
def test_a_run_over_an_unchanged_grr_lists_its_resources_once(
    repaired_grr: pathlib.Path,
    command: str,
    listed_protos: list[FsspecReadWriteProtocol],
) -> None:
    listed_protos.clear()

    cli_manage([command, "-R", str(repaired_grr), "-j", "1"])

    assert len(listed_protos) == 1


def test_the_page_step_drops_only_the_memo_of_a_twin_protocol(
    repaired_grr: pathlib.Path,
    tmp_path_factory: pytest.TempPathFactory,
    listed_protos: list[FsspecReadWriteProtocol],
) -> None:
    """Only a child with a protocol of its own at the command url rescans.

    The child that reads through the command protocol holds the resources
    that the statistics step wrote through. A child at another url keeps its
    memo (gain#2452).
    """
    proto = _create_proto(str(repaired_grr))
    twin = build_fsspec_protocol(proto_id="twin", root_url=str(repaired_grr))
    remote = build_fsspec_protocol(
        proto_id="remote", root_url=str(tmp_path_factory.mktemp("remote")))
    protos = {"command": proto, "twin": twin, "remote": remote}
    repo = GenomicResourceGroupRepo([
        GenomicResourceProtocolRepo(p, name) for name, p in protos.items()])
    for p in protos.values():
        list(p.get_all_resources())
    listed_protos.clear()

    _regenerate_resource_pages(
        repo, proto, [], CommandResult(), render_all_pages=False)
    for p in protos.values():
        list(p.get_all_resources())

    rescans = [n for s in listed_protos for n, p in protos.items() if p is s]
    assert rescans == ["twin"]
