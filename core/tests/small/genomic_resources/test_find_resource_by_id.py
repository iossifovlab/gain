# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""``find_resource`` reads only the resources of the asked id (gain#2566).

``ReadOnlyRepositoryProtocol.find_resource`` used to loop over every
resource of the protocol on each call. ``repo-repair`` calls it once per
score for the reference genome, so a repository of N resources paid N
steps per score. These tests pin the version rules of the lookup, the cost
of a repeated call, and that the lookup follows ``invalidate()`` and a
rebuild of the protocol.
"""
import gc
import pathlib
import shutil
import weakref
from collections.abc import Iterable, Iterator
from typing import Any

import pytest
from gain.genomic_resources.cached_repository import CachingProtocol
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadWriteProtocol,
    build_fsspec_protocol,
)
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.testing import (
    build_filesystem_test_protocol,
    setup_directories,
)


def _resource_dirs(dir_names: Iterable[str]) -> dict:
    return {
        dir_name: {
            GR_CONF_FILE_NAME: "type: basic\n",
            "data.txt": "alabala",
        }
        for dir_name in dir_names
    }


def _build_protocol(
    root_path: pathlib.Path, dir_names: Iterable[str],
) -> FsspecReadWriteProtocol:
    setup_directories(root_path, _resource_dirs(dir_names))
    return build_filesystem_test_protocol(root_path)


def _add_resource(proto: FsspecReadWriteProtocol, dir_name: str) -> None:
    setup_directories(
        pathlib.Path(proto.get_url().removeprefix("file://")) / dir_name,
        _resource_dirs([""])[""])


def _remove_resource(proto: FsspecReadWriteProtocol, dir_name: str) -> None:
    shutil.rmtree(
        pathlib.Path(proto.get_url().removeprefix("file://")) / dir_name)


@pytest.fixture
def versioned_proto(tmp_path: pathlib.Path) -> FsspecReadWriteProtocol:
    return _build_protocol(
        tmp_path / "grr",
        ["alpha", "genome(1.0)", "genome(3.2)", "omega", "zeta(2.0)"])


@pytest.fixture
def caching_proto(
    versioned_proto: FsspecReadWriteProtocol,
    tmp_path: pathlib.Path,
) -> CachingProtocol:
    return CachingProtocol(
        versioned_proto, build_filesystem_test_protocol(tmp_path / "cache"))


@pytest.mark.parametrize(("resource_id", "constraint", "expected"), [
    ("genome", None, (3, 2)),
    ("genome(1.0)", None, (1, 0)),
    ("genome", "=1.0", (1, 0)),
])
def test_find_resource_picks_the_version_the_id_asks_for(
    versioned_proto: FsspecReadWriteProtocol,
    resource_id: str,
    constraint: str | None,
    expected: tuple[int, ...],
) -> None:
    res = versioned_proto.find_resource(resource_id, constraint)

    assert res is not None
    assert (res.resource_id, res.version) == ("genome", expected)


def test_find_resource_of_an_unknown_id_is_none(
    versioned_proto: FsspecReadWriteProtocol,
) -> None:
    assert versioned_proto.find_resource("no_such_genome") is None


class _CountingDict(dict):  # ruff: ignore[subclass-builtin] -- memo is a dict
    """A resources dict that counts each value it hands out."""

    reads = 0

    def _count(self, values: Iterable[Any]) -> Iterator[Any]:
        for value in values:
            self.reads += 1
            yield value

    def values(self) -> Any:
        return self._count(super().values())

    def items(self) -> Any:
        return self._count(super().items())

    def __iter__(self) -> Iterator[Any]:
        return self._count(super().__iter__())


@pytest.mark.parametrize("filler_count", [3, 30])
def test_a_repeated_find_resource_does_not_read_every_resource(
    tmp_path: pathlib.Path,
    filler_count: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proto = _build_protocol(
        tmp_path / "grr",
        ["genome(1.0)", "genome(3.2)",
         *(f"filler_{i:03d}" for i in range(filler_count))])
    counting = _CountingDict(proto.get_all_resources_dict())
    monkeypatch.setattr(proto, "_all_resources", counting)
    assert proto.find_resource("genome") is not None
    counting.reads = 0

    res = proto.find_resource("genome")

    assert res is not None
    assert res.version == (3, 2)
    assert counting.reads <= 2


@pytest.mark.parametrize("drop", ["invalidate", "close"])
def test_invalidate_releases_the_resources_that_find_resource_read(
    tmp_path: pathlib.Path,
    drop: str,
) -> None:
    proto = _build_protocol(tmp_path / "grr", ["a", "b"])
    res = proto.find_resource("a")
    assert res is not None
    ref = weakref.ref(res)
    del res

    getattr(proto, drop)()
    gc.collect()

    assert ref() is None


def test_the_pickled_state_holds_no_by_id_grouping(
    versioned_proto: FsspecReadWriteProtocol,
) -> None:
    assert versioned_proto.find_resource("omega") is not None
    assert versioned_proto._resources_by_id_memo is not None

    state = versioned_proto.__getstate__()

    assert "_resources_by_id_memo" not in state


def test_a_stale_grouping_is_not_installed_after_invalidate(
    versioned_proto: FsspecReadWriteProtocol,
) -> None:
    stale = versioned_proto.get_all_resources_dict()
    versioned_proto.invalidate()

    versioned_proto._store_resources_by_id(stale, {})

    assert versioned_proto._resources_by_id_memo is None


def test_caching_protocol_installs_no_stale_grouping_after_invalidate(
    caching_proto: CachingProtocol,
) -> None:
    stale = caching_proto.get_all_resources_dict()
    caching_proto.invalidate()

    caching_proto._store_resources_by_id(stale, {})

    assert caching_proto._resources_by_id_memo is None


def test_caching_protocol_invalidate_releases_the_resources(
    caching_proto: CachingProtocol,
) -> None:
    res = caching_proto.find_resource("omega")
    assert res is not None
    ref = weakref.ref(res)
    del res

    caching_proto.invalidate()
    gc.collect()

    assert ref() is None


def test_find_resource_follows_a_new_resources_dict(
    versioned_proto: FsspecReadWriteProtocol,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert versioned_proto.find_resource("omega") is not None
    without_omega = {
        full_id: res
        for full_id, res in versioned_proto.get_all_resources_dict().items()
        if res.resource_id != "omega"
    }

    monkeypatch.setattr(
        versioned_proto, "get_all_resources_dict", lambda: without_omega)

    assert versioned_proto.find_resource("omega") is None
    assert versioned_proto.find_resource("alpha") is not None


def test_find_resource_follows_invalidate(
    versioned_proto: FsspecReadWriteProtocol,
) -> None:
    assert versioned_proto.find_resource("omega") is not None
    assert versioned_proto.find_resource("added") is None
    _add_resource(versioned_proto, "added")
    _remove_resource(versioned_proto, "omega")

    versioned_proto.invalidate()

    assert versioned_proto.find_resource("added") is not None
    assert versioned_proto.find_resource("omega") is None


def test_find_resource_follows_a_rebuild_of_the_protocol(
    versioned_proto: FsspecReadWriteProtocol,
) -> None:
    assert versioned_proto.find_resource("omega") is not None
    assert versioned_proto.find_resource("added") is None
    _add_resource(versioned_proto, "added")
    _remove_resource(versioned_proto, "omega")

    rebuilt = build_fsspec_protocol(
        versioned_proto.get_id(), versioned_proto.get_url())

    assert rebuilt.find_resource("added") is not None
    assert rebuilt.find_resource("omega") is None


def test_caching_protocol_find_resource_follows_invalidate(
    versioned_proto: FsspecReadWriteProtocol,
    caching_proto: CachingProtocol,
) -> None:
    assert caching_proto.find_resource("added") is None
    _add_resource(versioned_proto, "added")

    caching_proto.invalidate()

    res = caching_proto.find_resource("added")
    assert res is not None
    assert res.resource_id == "added"
