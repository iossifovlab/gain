# pylint: disable=W0621,C0114,C0116,W0212,W0613

import gzip
import inspect
import io
import logging
import os
import pathlib
import shutil
from typing import Any, cast

import pysam
import pytest
import yaml
from gain.genomic_resources.dvc import UnsupportedDvcDirectoryOutputError
from gain.genomic_resources.fsspec_protocol import (
    FsspecReadWriteProtocol,
    build_fsspec_protocol,
)
from gain.genomic_resources.repository import (
    GenomicResource,
    ReadWriteRepositoryProtocol,
    collect_dvc_entries,
)
from gain.genomic_resources.repository_ids import (
    GR_CONF_FILE_NAME,
    GR_CONTENTS_FILE_NAME,
    GR_MANIFEST_FILE_NAME,
)
from gain.genomic_resources.repository_manifest import ResourceFileState
from gain.genomic_resources.testing import (
    build_filesystem_test_protocol,
    build_inmemory_test_protocol,
    setup_directories,
)
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.table_score_builder import a_position_score
from pytest_mock import MockerFixture


@pytest.mark.grr_rw
def test_collect_all_resources(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    resources = list(proto.collect_all_resources())
    assert len(resources) == 5, resources


def test_resource_paths(
    fsspec_proto: FsspecReadWriteProtocol,
) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    res_path = proto.get_resource_url(res)
    assert res_path.endswith("one")

    config_path = proto.get_resource_file_url(
        res, "genomic_resource.yaml")
    assert config_path.endswith("one/genomic_resource.yaml")


@pytest.mark.grr_rw
def test_build_resource_file_state(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto
    timestamp = 42
    res = proto.get_resource("one")

    state = proto.build_resource_file_state(
        res, "data.txt", timestamp=timestamp)

    assert state.filename == "data.txt"
    assert state.timestamp == pytest.approx(timestamp, abs=0.1)
    assert state.md5 == "c1cfdaf7e22865b29b8d62a564dc8f23"

    res = proto.get_resource("sub/two")
    state = proto.build_resource_file_state(
        res, "genes.gtf", timestamp=timestamp)

    assert state.filename == "genes.gtf"
    assert state.timestamp == pytest.approx(timestamp, abs=0.1)
    assert state.md5 == "d9636a8dca9e5626851471d1c0ea92b1"


@pytest.mark.grr_rw
def test_build_resource_file_state_rejects_unknown_keyword(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """A misspelled keyword must fail loudly at the call site.

    The digest, timestamp and size are all optional and derived from the
    store when omitted, so a typo in one of their names used to be
    indistinguishable from omitting it -- silently costing a full re-read
    of the file. See gain#865.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")

    misspelled: dict[str, Any] = {
        "md5sum": "c1cfdaf7e22865b29b8d62a564dc8f23"}
    with pytest.raises(
            TypeError, match=r"unexpected keyword argument '?md5sum'?"):
        proto.build_resource_file_state(res, "data.txt", **misspelled)


@pytest.mark.grr_rw
def test_build_resource_file_state_uses_the_md5_it_is_given(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """A supplied digest is recorded as-is, not recomputed from the store.

    The end-to-end guard against the extra read lives in
    ``test_fsspec_protocol_download_md5_reuse``; this pins the
    parameter-to-field mapping itself, which that test cannot see.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")

    state = proto.build_resource_file_state(
        res, "data.txt", md5="not-the-stored-digest")

    assert state.md5 == "not-the-stored-digest"


@pytest.mark.grr_rw
def test_build_resource_file_state_uses_the_change_token_it_is_given(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """A supplied change token is recorded as-is, not read off the store.

    The download path has the token in hand already -- it comes out of the
    same ``info()`` dict as the published size -- and re-reading it is a
    second stat of a key that was just stat'ed. See gain#936.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")

    state = proto.build_resource_file_state(
        res, "data.txt", change_token="not-the-stored-token")

    assert state.change_token == "not-the-stored-token"  # ruff: ignore[hardcoded-password-string]


class _RefusingFilesystem:
    """A stand-in filesystem that fails the test if it is used at all.

    The claim under test is *no round trip*, and the honest way to state
    it is to take the store away: any call at all raises here, naming the
    operation, rather than being counted and compared to zero.
    """

    def __getattr__(self, name: str) -> object:
        raise AssertionError(
            f"the store was consulted: filesystem.{name}")


@pytest.mark.grr_rw
def test_a_fully_supplied_state_never_touches_the_store(
        fsspec_proto: FsspecReadWriteProtocol,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Supplying every field leaves nothing at all to ask the store.

    A caller that has already read everything -- the download path,
    which holds the size and token from the stat that verified its move,
    and the md5 from the bytes it hashed -- must reach the store zero
    times. The supplied ``None`` token is the point of the sentinel: it
    means *this store has no token*, not *go and find out*. See
    gain#936, and gain#1039, which removed the pre-flight existence
    probe this used to have to argue away separately.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")
    monkeypatch.setattr(proto, "filesystem", _RefusingFilesystem())

    state = proto.build_resource_file_state(
        res, "data.txt",
        md5="d9636a8dca9e5626851471d1c0ea92b1",
        timestamp=1234.5,
        size=7,
        change_token=None)

    assert state == ResourceFileState(
        filename="data.txt", size=7, timestamp=1234.5,
        md5="d9636a8dca9e5626851471d1c0ea92b1", change_token=None)


@pytest.mark.grr_rw
def test_build_resource_file_state_still_refuses_a_missing_file(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """A caller that reads anything off the store still hears ValueError.

    A caller that supplies no keywords is asking for every field to be
    read off the stored file, and what a missing file gets it is the
    ``ValueError`` naming the resource -- which is what distinguishes
    "you asked about a file that is not there" from the bare
    ``FileNotFoundError`` the reads raise of their own accord. See
    gain#936, which made the check conditional on reading anything at
    all, and gain#1039, which replaced the check with translating that
    ``FileNotFoundError`` where it happens.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")

    with pytest.raises(ValueError, match="not existing resource file"):
        proto.build_resource_file_state(res, "no-such-file.txt")


@pytest.mark.grr_rw
@pytest.mark.parametrize("supplied", [
    pytest.param({"size": 7, "change_token": None}, id="md5-notices"),
    pytest.param(
        {"md5": "d9636a8dca9e5626851471d1c0ea92b1"}, id="timestamp-notices"),
])
def test_build_resource_file_state_refuses_a_missing_file_partly_supplied(
        fsspec_proto: FsspecReadWriteProtocol,
        supplied: dict[str, Any]) -> None:
    """The refusal cannot be bought off with the fields that were supplied.

    The first case is the cache verdict's shape: it supplies the size
    and the change token out of the stat it opened with, and leaves the
    md5 and the modification time to be read (gain#1039). The second
    supplies the md5 instead, so that a *different* read is the one that
    meets the missing file -- with no check ahead of them, the refusal
    is each read's to raise, and a case where only the first read was
    ever exercised would say nothing about the rest.
    """
    proto = fsspec_proto
    res = proto.get_resource("one")

    with pytest.raises(ValueError, match="not existing resource file"):
        proto.build_resource_file_state(
            res, "no-such-file.txt", **supplied)


@pytest.mark.grr_rw
def test_save_load_resource_file_state(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto
    timestamp = 42

    res = proto.get_resource("sub/two")
    state = proto.build_resource_file_state(
        res, "genes.gtf", timestamp=timestamp)

    proto.save_resource_file_state(res, state)
    state_path = proto._get_resource_file_state_path(res, "genes.gtf")
    assert proto.filesystem.exists(state_path)

    loaded = proto.load_resource_file_state(res, "genes.gtf")
    assert loaded is not None
    assert loaded.filename == "genes.gtf"
    assert loaded.timestamp == pytest.approx(timestamp, abs=0.1)
    assert loaded.md5 == "d9636a8dca9e5626851471d1c0ea92b1"


def _write_raw_state(
        proto: FsspecReadWriteProtocol, res: GenomicResource,
        filename: str, text: str) -> None:
    """Put ``text`` where ``filename``'s state lives, verbatim."""
    state_path = proto._get_resource_file_state_path(res, filename)
    proto.filesystem.makedirs(os.path.dirname(state_path), exist_ok=True)
    with proto.filesystem.open(state_path, "wt") as outfile:
        outfile.write(text)


@pytest.mark.grr_rw
def test_load_resource_file_state_of_a_file_without_one_is_none(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """A file with no recorded state loads as ``None``, not an error.

    The load reads the state key without asking first whether it is
    there, so what each scheme raises for a missing key is what decides
    this -- hence one run per read-write scheme.
    """
    proto = fsspec_proto
    res = proto.get_resource("sub/two")
    state_path = proto._get_resource_file_state_path(res, "genes.gtf")
    if proto.filesystem.exists(state_path):
        proto.filesystem.rm(state_path)
    assert not proto.filesystem.exists(state_path)

    assert proto.load_resource_file_state(res, "genes.gtf") is None


@pytest.mark.grr_rw
@pytest.mark.parametrize("content", ["", "{}\n"])
def test_load_resource_file_state_without_content_is_none(
        fsspec_proto: FsspecReadWriteProtocol, content: str) -> None:
    """A state file that is there but says nothing loads as ``None``."""
    proto = fsspec_proto
    res = proto.get_resource("sub/two")
    _write_raw_state(proto, res, "genes.gtf", content)

    assert proto.load_resource_file_state(res, "genes.gtf") is None


@pytest.mark.grr_rw
def test_load_resource_file_state_that_is_malformed_raises(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    """Only a missing state reads as ``None``; a broken one is an error.

    A state that fails to parse is not "no state": answering ``None``
    would have the cache verdict quietly rebuild over it.
    """
    proto = fsspec_proto
    res = proto.get_resource("sub/two")
    _write_raw_state(proto, res, "genes.gtf", "filename: [unclosed\n")

    with pytest.raises(yaml.YAMLError):
        proto.load_resource_file_state(res, "genes.gtf")


@pytest.mark.grr_rw
def test_collect_resource_entries(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    entries = proto.collect_resource_entries(res)
    assert len(entries) == 3

    entry = entries["data.txt"]
    assert entry.name == "data.txt"
    assert entry.size == 7

    entry = entries["genomic_resource.yaml"]
    assert entry.name == "genomic_resource.yaml"
    assert entry.size == 0


def test_file_exists(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    assert proto.file_exists(res, "genomic_resource.yaml")
    assert not proto.file_exists(res, "alabala.txt")


def test_open_raw_file_text_read(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    with proto.open_raw_file(res, "data.txt", mode="rt") as infile:
        content = infile.read()
        assert content == "alabala"


@pytest.mark.grr_rw
def test_open_raw_file_text_write(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    with proto.open_raw_file(res, "new_data.txt", mode="wt") as infile:
        infile.write("new alabala")

    assert proto.file_exists(res, "new_data.txt")


@pytest.mark.grr_rw
def test_open_raw_file_text_write_compression(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    with proto.open_raw_file(
            res, "new_data.txt.gz", mode="wt", compression=True) as outfile:
        outfile.write("new alabala")

    assert proto.file_exists(res, "new_data.txt.gz")

    filepath = proto.get_resource_file_url(res, "new_data.txt.gz")
    with gzip.open(
            cast(io.BytesIO, proto.filesystem.open(filepath)),
            mode="rt") as infile:
        content = infile.read()
        assert content == "new alabala"


def test_open_raw_file_text_read_compression(
        fsspec_proto: FsspecReadWriteProtocol) -> None:

    proto = fsspec_proto
    res = proto.get_resource("one")

    with proto.open_raw_file(
            res, "data.txt.gz", mode="rt", compression=True) as infile:
        content = infile.read()
        assert content == "alabala"


def test_compute_md5_sum(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    assert proto.compute_md5_sum(res, "data.txt") == \
        "c1cfdaf7e22865b29b8d62a564dc8f23"
    assert proto.compute_md5_sum(res, "genomic_resource.yaml") == \
        "d41d8cd98f00b204e9800998ecf8427e"


@pytest.mark.grr_rw
def test_build_manifest(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    manifest = proto.build_manifest(res)

    assert len(manifest) == 3
    assert manifest["data.txt"].size == 7
    assert manifest["data.txt"].md5 == \
        "c1cfdaf7e22865b29b8d62a564dc8f23"

    assert manifest["genomic_resource.yaml"].size == 0
    assert manifest["genomic_resource.yaml"].md5 == \
        "d41d8cd98f00b204e9800998ecf8427e"


def test_load_manifest(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    manifest = proto.load_manifest(res)

    assert len(manifest) == 3
    assert manifest["data.txt"].size == 7
    assert manifest["data.txt"].md5 == \
        "c1cfdaf7e22865b29b8d62a564dc8f23"

    assert manifest["genomic_resource.yaml"].size == 0
    assert manifest["genomic_resource.yaml"].md5 == \
        "d41d8cd98f00b204e9800998ecf8427e"


@pytest.mark.grr_rw
def test_load_missing_manifest(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    manifest_filename = proto.get_resource_file_url(res, ".MANIFEST")
    assert proto.filesystem.exists(manifest_filename)

    proto.filesystem.delete(manifest_filename)
    assert not proto.filesystem.exists(manifest_filename)

    with pytest.raises(FileNotFoundError):
        proto.load_manifest(res)


def test_get_manifest(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    manifest = proto.get_manifest(res)

    assert len(manifest) == 3

    assert manifest["data.txt"].size == 7
    assert manifest["data.txt"].md5 == \
        "c1cfdaf7e22865b29b8d62a564dc8f23"

    assert manifest["genomic_resource.yaml"].size == 0
    assert manifest["genomic_resource.yaml"].md5 == \
        "d41d8cd98f00b204e9800998ecf8427e"


@pytest.mark.grr_rw
def test_get_missing_manifest(
        fsspec_proto: FsspecReadWriteProtocol) -> None:
    proto = fsspec_proto

    res = proto.get_resource("one")

    manifest_filename = proto.get_resource_file_url(res, ".MANIFEST")
    assert proto.filesystem.exists(manifest_filename)

    proto.filesystem.delete(manifest_filename)
    assert not proto.filesystem.exists(manifest_filename)

    # now manifest file is missing... proto should recreate it...
    manifest = proto.get_manifest(res)

    assert len(manifest) == 3
    assert manifest["data.txt"].size == 7
    assert manifest["data.txt"].md5 == \
        "c1cfdaf7e22865b29b8d62a564dc8f23"

    assert manifest["genomic_resource.yaml"].size == 0
    assert manifest["genomic_resource.yaml"].md5 == \
        "d41d8cd98f00b204e9800998ecf8427e"


@pytest.mark.grr_rw
def test_delete_resource_file(
        fsspec_proto: FsspecReadWriteProtocol) -> None:

    # Given
    proto = fsspec_proto

    res = proto.get_resource("sub/two")

    path = proto.get_resource_file_url(res, "genes.gtf")
    assert proto.filesystem.exists(path)

    # When
    proto.delete_resource_file(res, "genes.gtf")

    # Then
    assert not proto.filesystem.exists(path)


@pytest.mark.grr_rw
def test_copy_resource_file(
    content_fixture: dict[str, Any],
    fsspec_proto: FsspecReadWriteProtocol,
    mocker: MockerFixture,
) -> None:
    # Given
    src_proto = build_inmemory_test_protocol(content_fixture)
    proto = fsspec_proto

    src_res = src_proto.get_resource("sub/two")
    dst_res = proto.get_resource("sub/two")

    mocker.patch(
        "gain.genomic_resources.fsspec_protocol.FsspecReadWriteProtocol."
        "_get_filepath_timestamp",
        return_value=1_000_000_000.00,
    )

    # When
    state = proto.copy_resource_file(src_res, dst_res, "genes.gtf")

    # Then
    timestamp = proto.get_resource_file_timestamp(dst_res, "genes.gtf")

    assert state is not None
    assert state.filename == "genes.gtf"
    assert state.timestamp == timestamp
    assert state.md5 == "d9636a8dca9e5626851471d1c0ea92b1"

    loaded = proto.load_resource_file_state(dst_res, "genes.gtf")
    assert loaded == state


@pytest.mark.grr_rw
def test_copy_resource(
    content_fixture: dict[str, Any],
    fsspec_proto: FsspecReadWriteProtocol,
    mocker: MockerFixture,
) -> None:
    # Given
    src_proto = build_inmemory_test_protocol(content_fixture)
    proto = fsspec_proto

    src_res = src_proto.get_resource("sub/two")

    mocker.patch(
        "gain.genomic_resources.fsspec_protocol.FsspecReadWriteProtocol."
        "_get_filepath_timestamp",
        return_value=1_000_000_000.00,
    )

    # When
    proto.copy_resource(src_res)

    # Then
    dst_res = proto.get_resource("sub/two")
    timestamp = proto.get_resource_file_timestamp(dst_res, "genes.gtf")

    state = proto.load_resource_file_state(dst_res, "genes.gtf")

    assert state is not None
    assert state.filename == "genes.gtf"
    assert state.timestamp == pytest.approx(timestamp, abs=5)
    assert state.timestamp == pytest.approx(1_000_000_000, abs=5)
    assert state.md5 == "d9636a8dca9e5626851471d1c0ea92b1"


@pytest.mark.grr_rw
def test_update_resource_all_files(
    fsspec_proto: ReadWriteRepositoryProtocol,
) -> None:
    # Given
    src_proto = build_inmemory_test_protocol({
        "sample": {
            GR_CONF_FILE_NAME: "",
            "prim.txt": "alabala",
            "second.txt": "labalaa",
        },
    })
    src_res = src_proto.get_resource("sample")
    proto = fsspec_proto

    # When
    proto.update_resource(src_res)

    # Then
    dst_res = proto.get_resource("sample")
    assert proto.file_exists(dst_res, "prim.txt")
    assert proto.file_exists(dst_res, "second.txt")


@pytest.mark.grr_rw
def test_update_resource_specific_file(
    fsspec_proto: ReadWriteRepositoryProtocol,
) -> None:
    # Given
    src_proto = build_inmemory_test_protocol({
        "sample": {
            GR_CONF_FILE_NAME: "",
            "prim.txt": "alabala",
            "second.txt": "labalaa",
        },
    })
    src_res = src_proto.get_resource("sample")
    proto = fsspec_proto

    # When
    proto.update_resource(src_res, {"prim.txt"})

    # Then
    dst_res = proto.get_resource("sample")
    assert proto.file_exists(dst_res, "prim.txt")
    assert not proto.file_exists(dst_res, "second.txt")


@pytest.mark.grr_rw
def test_build_manifest_should_not_update_existing_resource_state(
    fsspec_proto: ReadWriteRepositoryProtocol,
    mocker: MockerFixture,
) -> None:
    # Given
    proto = fsspec_proto
    res = proto.get_resource("one")
    mocker.patch(
        "gain.genomic_resources.fsspec_protocol.FsspecReadWriteProtocol."
        "_get_filepath_timestamp",
        return_value=1_000_000_000.00,
    )
    proto.build_manifest(res)

    save_resource_file_state = mocker.patch.object(
        proto, "save_resource_file_state")

    # When
    proto.build_manifest(res)

    # Then
    assert not save_resource_file_state.called


def test_build_filesystem_http_sets_relaxed_timeout() -> None:
    # An HTTP GRR filesystem must be built with a relaxed aiohttp timeout so
    # a long-but-progressing multi-GB download isn't killed by aiohttp's
    # default 300s total cap; instead a *stalled* read (sock_read) or hung
    # connect (sock_connect) becomes a retryable error. See gain#43.
    from gain.genomic_resources.fsspec_protocol import _build_filesystem

    fs = _build_filesystem(
        "https://grr.example.com", base_url="https://grr.example.com")

    timeout = fs.client_kwargs["timeout"]
    assert timeout.total is None
    assert timeout.sock_read == 120
    assert timeout.sock_connect == 60


def test_htslib_verbosity_is_lowered_at_module_import() -> None:
    # Importing gain.genomic_resources.fsspec_protocol must lower htslib's
    # verbosity to 1 (errors only), suppressing the benign
    # "[W::hts_idx_load3] index older than data" warning emitted on opens
    # of parallel-downloaded GRR resources (caching protocol + DVC).
    assert pysam.get_verbosity() == 1


def test_gitignore_excludes_files_from_entries() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "debug.log": "log content",
            ".gitignore": "*.log\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "debug.log" not in entries


def test_gitignore_directory_pattern() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "logs": {
                "run.log": "log1",
                "error.log": "log2",
            },
            ".gitignore": "logs/\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "logs/run.log" not in entries
    assert "logs/error.log" not in entries


def test_gitignore_in_subdirectory() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "subdir": {
                "keep.txt": "keep",
                "drop.log": "drop",
                ".gitignore": "*.log\n",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "subdir/keep.txt" in entries
    assert "subdir/drop.log" not in entries


def test_gitignore_pattern_in_root_ignores_nested_files() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "subdir": {
                "run.log": "log",
            },
            ".gitignore": "*.log\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "subdir/run.log" not in entries


def test_gitignore_comments_and_blank_lines_are_ignored() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "notes.md": "notes",
            ".gitignore": "\n# This is a comment\n*.log\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "notes.md" in entries


def test_gitignore_build_manifest_excludes_ignored_files() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "temp.log": "temp",
            ".gitignore": "*.log\n",
        },
    })
    res = proto.get_resource("res")
    manifest = proto.build_manifest(res)
    assert "data.txt" in manifest
    assert "temp.log" not in manifest


def test_gitignore_subdirectory_pattern_does_not_affect_sibling() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "a": {
                "data.txt": "data",
                "drop.log": "drop",
                ".gitignore": "*.log\n",
            },
            "b": {
                "also.log": "kept",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "a/data.txt" in entries
    assert "a/drop.log" not in entries
    assert "b/also.log" in entries


def test_gitignore_at_grr_root_excludes_files_from_resource(
    tmp_path: pathlib.Path,
) -> None:
    # AC1: a `.gitignore` at the GRR root (above the resource directory)
    # excludes matching files from the resource manifest beneath it - as it
    # does in git. This is the reported #369 symptom: a `grr_manage.log` that
    # a root `*.log` rule ignores was hashed into `.MANIFEST` anyway.
    setup_directories(tmp_path, {
        ".gitignore": "*.log\n",
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "grr_manage.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "grr_manage.log" not in entries


def test_gitignore_at_intermediate_directory_is_honored(
    tmp_path: pathlib.Path,
) -> None:
    # AC2: a `.gitignore` at an intermediate directory (GRR root < dir <
    # resource) is honored for resources beneath it.
    setup_directories(tmp_path, {
        "sub": {
            ".gitignore": "*.log\n",
            "res": {
                GR_CONF_FILE_NAME: "",
                "data.txt": "data",
                "debug.log": "log",
            },
        },
    })
    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    res = proto.get_resource("sub/res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "debug.log" not in entries


def test_gitignore_ancestor_pattern_matched_relative_to_its_dir(
    tmp_path: pathlib.Path,
) -> None:
    # AC2: an ancestor pattern is matched relative to the directory that holds
    # the `.gitignore`, not relative to the resource. A root `/res/x.log`
    # names the resource-root file by its GRR-root-relative path and excludes
    # it; a sibling `data.txt` at the same level is untouched.
    setup_directories(tmp_path, {
        ".gitignore": "/res/x.log\n",
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "x.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "x.log" not in entries


def test_gitignore_anchored_ancestor_pattern_keeps_git_semantics(
    tmp_path: pathlib.Path,
) -> None:
    # AC5: ancestor patterns are re-anchored to their own `.gitignore`'s
    # directory, as git anchors a `/`-rooted pattern. The assertion is
    # discriminating only because the fix actually LOADS the ancestor
    # `.gitignore`: an anchored root `/x.log` names the ROOT's own file and
    # must NOT drop the resource's `res/x.log`, whereas a NON-anchored root
    # `*.log` DOES drop `res/x.log`. Pre-fix (ancestor `.gitignore` never
    # read) the `*.log` file survives too, so the non-anchored half fails
    # without the fix -- that is what distinguishes real ancestor loading
    # from a no-op.
    anchored = tmp_path / "anchored"
    setup_directories(anchored, {
        ".gitignore": "/x.log\n",   # anchored to GRR root -> only root's x.log
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "x.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(anchored, repair=False)
    entries = proto.collect_resource_entries(proto.get_resource("res"))
    assert "data.txt" in entries
    assert "x.log" in entries        # anchored root pattern does not reach it

    non_anchored = tmp_path / "non_anchored"
    setup_directories(non_anchored, {
        ".gitignore": "*.log\n",    # non-anchored -> matches at any depth
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "x.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(non_anchored, repair=False)
    entries = proto.collect_resource_entries(proto.get_resource("res"))
    assert "data.txt" in entries
    assert "x.log" not in entries    # non-anchored ancestor rule DOES reach it


def test_gitignore_ancestor_dvc_managed_leaf_is_kept(
    tmp_path: pathlib.Path,
) -> None:
    # AC4: a `dvc add`-ed data file that happens to match an *ancestor*
    # pattern stays in the manifest via the `_is_dvc_managed_leaf` exemption,
    # while a plain sibling matched by the same ancestor pattern is dropped.
    setup_directories(tmp_path, {
        ".gitignore": "*.bw\n",
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "scores.bw": "binary",
            "scores.bw.dvc": SCORES_DVC_CONTENT,
            "extra.bw": "junk",
        },
    })
    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "scores.bw" in entries       # DVC-managed: exempted
    assert "extra.bw" not in entries    # ancestor pattern is active


def test_gitignore_above_grr_root_is_not_honored(
    tmp_path: pathlib.Path,
) -> None:
    # AC6: the upward walk stops at the protocol root (`self.url`); a
    # `.gitignore` in the PARENT of the GRR root is never read. Paired with a
    # positive control -- the SAME rule placed AT the GRR root IS honored --
    # so the test also fails if ancestor loading regresses, not only if the
    # boundary logic breaks. The positive control fails against pre-fix code,
    # which never read the root `.gitignore` at all.
    outside = tmp_path / "outside"
    setup_directories(outside, {
        ".gitignore": "*.log\n",  # OUTSIDE the GRR (parent of its root)
        "grr": {
            "res": {
                GR_CONF_FILE_NAME: "",
                "data.txt": "data",
                "keep.log": "log",
            },
        },
    })
    proto = build_filesystem_test_protocol(outside / "grr", repair=False)
    entries = proto.collect_resource_entries(proto.get_resource("res"))
    assert "data.txt" in entries
    assert "keep.log" in entries     # above-root rule is never read

    # Positive control: the SAME `*.log` rule AT the GRR root IS honored.
    # This regresses to a failure if ancestor loading breaks.
    inside = tmp_path / "inside"
    setup_directories(inside, {
        ".gitignore": "*.log\n",  # AT the GRR root -> honored
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "keep.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(inside, repair=False)
    entries = proto.collect_resource_entries(proto.get_resource("res"))
    assert "data.txt" in entries
    assert "keep.log" not in entries  # root rule honored (fails w/o the fix)


def test_gitignore_ancestor_negation_across_levels_is_not_honored(
    tmp_path: pathlib.Path,
) -> None:
    # Characterizes a KNOWN LIMITATION -- this is NOT a git-fidelity assertion.
    # Git resolves .gitignore rules shallow->deep with last-match-wins, so a
    # deeper `!important.log` would RE-INCLUDE a file that an ancestor `*.log`
    # ignored. This scanner instead OR-combines the accumulated specs
    # (`_is_gitignored`: any level's match ignores), so cross-level negation
    # is NOT honored and `important.log` is dropped. The test pins the current
    # behavior so a future move toward full git fidelity is a deliberate,
    # visible change; it does not assert the divergence is desirable.
    setup_directories(tmp_path, {
        ".gitignore": "*.log\n",          # ancestor: ignore every *.log
        "res": {
            GR_CONF_FILE_NAME: "",
            ".gitignore": "!important.log\n",  # deeper: git would re-include
            "data.txt": "data",
            "important.log": "log",
        },
    })
    proto = build_filesystem_test_protocol(tmp_path, repair=False)
    entries = proto.collect_resource_entries(proto.get_resource("res"))
    assert "data.txt" in entries
    # KNOWN LIMITATION: git would KEEP this file (deeper `!` wins); the
    # OR-combine across levels drops it instead.
    assert "important.log" not in entries


# `dvc add scores.bw` writes `/scores.bw` into .gitignore and creates a
# `scores.bw.dvc` pointer; the real data file must stay in the manifest.
SCORES_DVC_CONTENT = (
    "outs:\n"
    "- md5: 0123456789abcdef0123456789abcdef\n"
    "  size: 12\n"
    "  path: scores.bw\n"
)


# `dvc add bigdir` (a directory add) writes `/bigdir` into .gitignore and
# drops a sibling `bigdir.dvc` whose single out declares the directory itself:
# a `.dir`-suffixed md5, the total tree size, an `nfiles` count, and
# `path: bigdir`. Crucially `out["path"] == "bigdir"`, so the parse guard
# matches — only the `isdir` guard keeps a directory from being exempted.
BIGDIR_DVC_CONTENT = (
    "outs:\n"
    "- md5: 1234567890abcdef1234567890abcdef.dir\n"
    "  size: 246\n"
    "  nfiles: 2\n"
    "  path: bigdir\n"
)


# A genuine per-file pointer for `bigdir/a.bw` (`path: a.bw`). It lives INSIDE
# the gitignored directory. If the directory were wrongly exempted and the
# scan recursed into it, this pointer would exempt `a.bw` under the inherited
# `/bigdir` ancestor rule — the exact half-populated-subtree leak guard #1
# prevents. Its path must equal `a.bw` (not `scores.bw`) or the leak the test
# guards against could never occur, leaving guard #1 untested.
A_BW_DVC_CONTENT = (
    "outs:\n"
    "- md5: fedcba9876543210fedcba9876543210\n"
    "  size: 3\n"
    "  path: a.bw\n"
)


def test_gitignore_dvc_managed_leaf_is_kept_in_entries() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "scores.bw" in entries
    assert "scores.bw.dvc" in entries


def test_gitignore_leaf_without_dvc_sibling_is_excluded() -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "debug.log": "log content",
            ".gitignore": "*.log\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "debug.log" not in entries


def test_gitignore_dvc_managed_directory_is_not_exempted() -> None:
    # Per-file `dvc add <file>` is the only supported DVC mode. A stray
    # `dvc add <dir>` writes `/<dir>` into .gitignore and drops a sibling
    # `<dir>.dvc`; a gitignored *directory* must NOT be exempted from the
    # gitignore filter. If it were, the scan would recurse into it and
    # re-skip its children under the inherited ancestor gitignore spec —
    # silently yielding a half-populated subtree (here: `bigdir/a.bw`, which
    # has its own nested `.dvc`, would slip in while `bigdir/b.bw` stays
    # skipped). The directory is instead treated like any other gitignored
    # directory: skipped whole, its files entirely absent from the entries.
    #
    # The scan therefore never describes a `dvc add <dir>` output — and it
    # must not be left at that, or the directory's data would go unmanifested
    # and unverified. `repository.collect_dvc_entries` sees the same
    # `bigdir.dvc` and REFUSES the resource, failing the command (gain#255);
    # see `test_cli_dvc_manifest.py`.
    #
    # `bigdir.dvc` is a REALISTIC `dvc add <dir>` pointer whose single out has
    # `path: bigdir` (a `.dir` md5 + total size), exactly as DVC writes for a
    # directory add. This is deliberate: with `path == "bigdir"`, the parse
    # guard (out["path"] == name) MATCHES, so only the `isdir` guard #1 stands
    # between the directory and a wrongful exemption. Using a `path: scores.bw`
    # pointer here would let the parse guard reject the directory on its own
    # and leave guard #1 untested (see #209 review).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "bigdir": {
                "a.bw": "aaa",
                "a.bw.dvc": A_BW_DVC_CONTENT,
                "b.bw": "bbb",
            },
            "bigdir.dvc": BIGDIR_DVC_CONTENT,
            ".gitignore": "/bigdir\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "bigdir.dvc" in entries
    # The gitignored directory is skipped whole: none of its children appear,
    # not even the one carrying its own sibling `.dvc` pointer.
    assert "bigdir/a.bw" not in entries
    assert "bigdir/a.bw.dvc" not in entries
    assert "bigdir/b.bw" not in entries
    assert "bigdir" not in entries

    # ... and the sidecar that describes it is not turned into a manifest
    # entry either: the resource is refused (gain#255).
    with pytest.raises(UnsupportedDvcDirectoryOutputError):
        collect_dvc_entries(proto, res)


def test_pointer_only_dvc_managed_directory_is_refused_too() -> None:
    # The same resource as a `.dvc`-only clone: `bigdir.dvc` is checked out,
    # `bigdir/` was never `dvc pull`ed. There is nothing on disk to scan - and
    # accepting the sidecar would write its unverifiable `.dir` md5 sum into
    # the manifest, so this is refused exactly like the materialised one.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "bigdir.dvc": BIGDIR_DVC_CONTENT,
            ".gitignore": "/bigdir\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "bigdir.dvc" in entries
    assert "bigdir" not in entries

    with pytest.raises(UnsupportedDvcDirectoryOutputError):
        collect_dvc_entries(proto, res)


# A `.dvc` pointer whose md5/size DELIBERATELY disagree with the real
# on-disk `scores.bw` bytes ("score data." -> size 11, md5 below). Used to
# tell apart "the scan supplied this value" from "the DVC pointer did".
REAL_SCORES_BW_MD5 = "0c5a7cf3aa752666540db748364115ea"
REAL_SCORES_BW_SIZE = 11
WRONG_SCORES_DVC_CONTENT = (
    "outs:\n"
    "- md5: ffffffffffffffffffffffffffffffff\n"
    "  size: 999\n"
    "  path: scores.bw\n"
)


def test_scan_of_present_dvc_managed_file_uses_real_on_disk_size() -> None:
    # Isolates the present-on-disk scanner path (the `.dvc`-sibling gitignore
    # exemption). `collect_resource_entries` never consults the `.dvc`
    # pointer, so the scanned entry must carry the REAL on-disk size even
    # when the pointer lies. If the exemption were reverted, `scores.bw`
    # would be gitignored out of the scan entirely and this would fail.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": WRONG_SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "scores.bw" in entries
    assert entries["scores.bw"].size == REAL_SCORES_BW_SIZE


def test_build_manifest_keeps_dvc_managed_file_present_on_disk() -> None:
    # The data file is present on disk AND has a `.dvc` pointer whose md5/size
    # are deliberately wrong. Two things are asserted:
    #   1. The pure scan (`collect_resource_entries`) sees the real on-disk
    #      file (size 11) — proving the gitignore exemption keeps it.
    #   2. A recorded resource file state — which this protocol writes for
    #      every file it sets up — says "GAIn hashed these bytes", and
    #      outranks a `.dvc` pointer that contradicts it (#373). The sidecar
    #      answers only for a file no state describes as it is now.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": WRONG_SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")

    # The scanner (no pointer involved) sees the real file.
    scanned = proto.collect_resource_entries(res)
    assert scanned["scores.bw"].size == REAL_SCORES_BW_SIZE

    prebuild_entries = collect_dvc_entries(proto, res)
    manifest = proto.build_manifest(res, prebuild_entries)
    assert "scores.bw" in manifest
    assert "scores.bw.dvc" in manifest
    # The lying DVC pointer does not override the materialised file.
    assert manifest["scores.bw"].size == REAL_SCORES_BW_SIZE
    assert manifest["scores.bw"].md5 == REAL_SCORES_BW_MD5


def test_gitignore_dvc_managed_leaf_in_subdirectory_is_kept() -> None:
    # The `.dvc`-sibling exemption is applied per-directory during the
    # recursive scan, so a `dvc add`ed file living in a subdirectory (with the
    # subdirectory's own `.gitignore`) is kept just like one at the resource
    # root.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "a": {
                "scores.bw": "score data.",
                "scores.bw.dvc": SCORES_DVC_CONTENT,
                ".gitignore": "/scores.bw\n",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "a/scores.bw" in entries
    assert "a/scores.bw.dvc" in entries


def test_gitignore_multiple_dvc_managed_leaves_in_one_directory() -> None:
    # Several `dvc add`ed files in the same directory are each exempted from
    # a shared gitignore rule, while a plain gitignored sibling is not. Each
    # pointer declares its own matching `outs.path`, as real `dvc add` does.
    one_dvc = (
        "outs:\n"
        "- md5: 0123456789abcdef0123456789abcdef\n"
        "  size: 12\n"
        "  path: one.bw\n"
    )
    two_dvc = (
        "outs:\n"
        "- md5: 0123456789abcdef0123456789abcdef\n"
        "  size: 12\n"
        "  path: two.bw\n"
    )
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "one.bw": "score data.",
            "one.bw.dvc": one_dvc,
            "two.bw": "score data.",
            "two.bw.dvc": two_dvc,
            "debug.log": "log",
            ".gitignore": "*.bw\n*.log\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "one.bw" in entries
    assert "two.bw" in entries
    assert "debug.log" not in entries


def test_build_manifest_keeps_dvc_pointer_only_file() -> None:
    # Supported workflow: the `.dvc` pointer is checked out but the big
    # data file has NOT been `dvc pull`ed, so the scan cannot see it.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw.dvc": SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    prebuild_entries = collect_dvc_entries(proto, res)
    manifest = proto.build_manifest(res, prebuild_entries)
    assert "scores.bw" in manifest


def test_gitignore_non_pointer_dvc_file_does_not_exempt_sibling() -> None:
    # A real data file literally named `model.dvc` that is NOT a DVC pointer
    # must not be mistaken for one: exemption keys on a genuine PARSED DVC
    # output, so the deliberately gitignored sibling `model` stays excluded
    # (gain#209 adversarial review, finding #2).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "model": "the real ignored data",
            "model.dvc": "This is a real model file, not a DVC pointer.",
            ".gitignore": "/model\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "model" not in entries
    # `model.dvc` is itself a normal, non-gitignored file and still appears.
    assert "model.dvc" in entries


def test_gitignore_malformed_dvc_pointer_does_not_raise_or_exempt() -> None:
    # A `.dvc` sibling that does not parse as a well-formed DVC pointer
    # (here: invalid YAML) must neither crash the scan nor exempt its
    # would-be data file `scores.bw` from the gitignore rule (gain#209).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": "not: a: valid: dvc",
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)  # must not raise
    assert "scores.bw" not in entries


def test_unreadable_dvc_pointer_log_carries_no_url_credentials(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The debug line about an unreadable `.dvc` pointer echoes the open
    # error; a presigned url in that error must lose both its userinfo and
    # its query-string signature (gain#2112).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    real_open = proto.filesystem.open

    def failing_open(path: str, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith("scores.bw.dvc"):
            raise OSError(
                "cannot read https://alice:s3cr3t@grr.example.org/"
                "res/scores.bw.dvc?X-Amz-Signature=deadbeef")
        return real_open(path, *args, **kwargs)

    mocker.patch.object(proto.filesystem, "open", side_effect=failing_open)
    res = proto.get_resource("res")

    with caplog.at_level(
            logging.DEBUG, logger="gain.genomic_resources.fsspec_protocol"):
        proto.collect_resource_entries(res)

    messages = [
        record.getMessage() for record in caplog.records
        if "unreadable .dvc pointer" in record.getMessage()
    ]
    assert len(messages) == 1
    assert "grr.example.org/res/scores.bw.dvc" in messages[0]
    assert "s3cr3t" not in messages[0]
    assert "alice" not in messages[0]
    assert "X-Amz-Signature" not in messages[0]
    assert "deadbeef" not in messages[0]


def test_unreadable_dvc_pointer_log_strips_userinfo_from_the_url(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The pointer url itself is wrapped, not only the error (gain#2112).
    # The assertion reads the raw `record.args`: the global `getMessage`
    # patch strips userinfo from the formatted message, so a message-only
    # check passes even when the wrap is dropped.
    proto = build_inmemory_test_protocol({"res": {GR_CONF_FILE_NAME: ""}})
    mocker.patch.object(proto.filesystem, "isdir", return_value=False)
    mocker.patch.object(
        proto.filesystem, "open", side_effect=OSError("cannot read"))

    with caplog.at_level(
            logging.DEBUG, logger="gain.genomic_resources.fsspec_protocol"):
        managed = proto._is_dvc_managed_leaf(
            "https://alice:s3cr3t@grr.example.org/res",
            "scores.bw", {"scores.bw.dvc"})

    assert not managed
    records = [
        record for record in caplog.records
        if "unreadable .dvc pointer" in record.msg
    ]
    assert len(records) == 1
    assert isinstance(records[0].args, tuple)
    raw_args = " ".join(str(arg) for arg in records[0].args)
    assert "alice" not in raw_args
    assert "s3cr3t" not in raw_args
    message = records[0].getMessage()
    assert "grr.example.org/res/scores.bw.dvc" in message
    assert "alice" not in message
    assert "s3cr3t" not in message


def test_gitignore_dvc_pointer_without_outs_does_not_exempt() -> None:
    # A well-formed YAML that lacks an `outs` list is not a usable DVC
    # pointer; it must not exempt its would-be sibling (gain#209).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": "meta:\n  foo: bar\n",
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "scores.bw" not in entries


# A genuine per-file DVC pointer for `x.tmp`.
XTMP_DVC_CONTENT = (
    "outs:\n"
    "- md5: 0123456789abcdef0123456789abcdef\n"
    "  size: 12\n"
    "  path: x.tmp\n"
)


def test_gitignore_dvc_managed_leaf_under_ancestor_rule_is_kept() -> None:
    # A genuine per-file DVC pointer keeps its data file in the manifest even
    # when the rule that gitignores the leaf is an unrelated ANCESTOR pattern
    # (root `*.tmp`) rather than the `/x.tmp` line `dvc add` writes locally.
    # This is correct-by-design (gain#209 review finding #3): if
    # `sub/x.tmp.dvc` is a real pointer for `sub/x.tmp`, then `x.tmp` is
    # legitimately DVC-managed data that MUST appear -- the coincidental
    # ancestor `*.tmp` rule ignoring it is exactly the DVC situation. Because
    # exemption now requires a genuine parsed pointer whose `outs.path` names
    # the leaf, no extra narrowing on WHICH rule ignored it is needed.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            ".gitignore": "*.tmp\n",
            "sub": {
                "x.tmp": "score data.",
                "x.tmp.dvc": XTMP_DVC_CONTENT,
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "sub/x.tmp" in entries
    assert "sub/x.tmp.dvc" in entries


def test_gitignore_binary_dvc_sibling_does_not_crash_or_exempt() -> None:
    # A real data file that merely happens to be named `scores.bw.dvc` and
    # contains non-UTF-8 bytes must NOT crash the scan (gain#209 review
    # finding #1: opening it in text mode raised UnicodeDecodeError, a
    # ValueError outside the caught tuple, aborting the whole manifest build).
    # It is not a well-formed DVC pointer, so the gitignored sibling
    # `scores.bw` stays excluded; the binary `.dvc` file itself is a normal,
    # non-gitignored file and still appears in the entries.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": b"\xff\xfe\x00",
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)  # must not raise
    assert "scores.bw" not in entries
    assert "scores.bw.dvc" in entries


def test_directory_named_dvc_does_not_crash_scan() -> None:
    # A *directory* whose name ends in `.dvc` must NOT crash the scan
    # (gain#209 review finding #2: it used to be passed to `filesystem.open`
    # unconditionally, raising IsADirectoryError, an OSError outside the
    # caught tuple). Nothing here is gitignored, so no `.dvc` is opened at
    # all and the directory is scanned like any other, its child yielded.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "weird.dvc": {
                "inner.txt": "inner",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)  # must not raise
    assert "data.txt" in entries
    assert "weird.dvc/inner.txt" in entries


# A well-formed DVC pointer whose `outs[].path` carries a directory prefix
# (`sub/scores.bw`) rather than the bare `scores.bw`.
PREFIXED_SCORES_DVC_CONTENT = (
    "outs:\n"
    "- md5: 0123456789abcdef0123456789abcdef\n"
    "  size: 12\n"
    "  path: sub/scores.bw\n"
)


def test_gitignore_dvc_pointer_with_prefixed_out_path_matches_cli() -> None:
    # A `.dvc` whose `outs[].path` is directory-prefixed (`sub/scores.bw`)
    # must be classified IDENTICALLY by the scanner and by
    # `repository.collect_dvc_entries` (gain#209 review finding #3). The
    # collector matches `out["path"] == os.path.basename(<datafile-stem>)`,
    # i.e. `"sub/scores.bw" == "scores.bw"` -> False, so it does NOT treat
    # this as a DVC data file. The scanner therefore must NOT exempt the
    # bare gitignored `scores.bw` either; the two DVC code paths agree.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "scores.bw": "score data.",
            "scores.bw.dvc": PREFIXED_SCORES_DVC_CONTENT,
            ".gitignore": "/scores.bw\n",
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "scores.bw" not in entries
    # cli would not match the prefixed out path either -> consistent.
    assert "scores.bw" not in collect_dvc_entries(proto, res)


def test_scan_does_not_open_dvc_when_nothing_gitignored(
    mocker: MockerFixture,
) -> None:
    # Laziness (gain#209 review finding #4): when NOTHING in a directory is
    # gitignored, the scanner must not open any sibling `.dvc` at all (those
    # opens are pure network round-trips on http/s3). A resource with a
    # `data.txt`, its `data.txt.dvc` pointer and no `.gitignore` scans
    # correctly, and no `.dvc` file is ever opened.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "data.txt.dvc": SCORES_DVC_CONTENT,
        },
    })
    res = proto.get_resource("res")
    spy = mocker.patch.object(
        proto.filesystem, "open", wraps=proto.filesystem.open)
    entries = proto.collect_resource_entries(res)
    assert "data.txt" in entries
    assert "data.txt.dvc" in entries
    opened = [call.args[0] for call in spy.call_args_list if call.args]
    assert not any(str(p).endswith(".dvc") for p in opened), opened


# ---------------------------------------------------------------------------
# Membership in the manifest is decided by PATH, not by file extension (#373)
# ---------------------------------------------------------------------------
# `resource-info` writes exactly two pages into a resource: `index.html` and
# `statistics/index.html`. Those two are build artefacts and stay out of the
# manifest; every other file is resource data and is manifested, whatever its
# extension and whether or not DVC manages it.


def test_scan_yields_a_name_and_a_url_only() -> None:
    # The `dvc_managed` third element is gone: nothing consumes it now that
    # the exclusion is by generated path rather than by extension (#373).
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "data.txt.dvc": SCORES_DVC_CONTENT,
        },
    })
    scanned = list(proto._scan_resource_for_files("res", []))
    assert scanned
    assert all(len(item) == 2 for item in scanned), scanned
    assert "dvc_managed" not in inspect.signature(
        proto._scan_resource_for_files).parameters


@pytest.mark.parametrize("page", ["index.html", "statistics/index.html"])
def test_generated_info_page_is_excluded_from_the_entries(page: str) -> None:
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            "index.html": "<html>generated</html>",
            "statistics": {
                "index.html": "<html>generated</html>",
                "stats_hash": "hash",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert page not in entries
    assert "data.txt" in entries
    assert "statistics/stats_hash" in entries


@pytest.mark.parametrize("page", ["index.html", "statistics/index.html"])
def test_a_dvc_managed_generated_info_page_is_excluded_too(page: str) -> None:
    # A generated page is a build artefact whether or not somebody
    # `dvc add`ed it; manifesting it would put a regenerated page under
    # checksum control (#373).
    index_dvc = (
        "outs:\n"
        "- md5: 0123456789abcdef0123456789abcdef\n"
        "  size: 22\n"
        "  path: index.html\n"
    )
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "data.txt": "data",
            ".gitignore": "/index.html\nstatistics/index.html\n",
            "index.html": "<html>generated</html>",
            "index.html.dvc": index_dvc,
            "statistics": {
                "index.html": "<html>generated</html>",
                "index.html.dvc": index_dvc,
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert page not in entries


def test_an_html_data_file_at_another_path_is_manifested() -> None:
    # The old rule dropped every name ending in `html`, silently losing an
    # html file a resource carries as DATA (#373). No sidecar here: the file
    # is a plain, non-DVC resource file.
    proto = build_inmemory_test_protocol({
        "res": {
            GR_CONF_FILE_NAME: "",
            "report.html": "<html>report</html>",
            "docs": {
                "index.html": "<html>docs</html>",
            },
        },
    })
    res = proto.get_resource("res")
    entries = proto.collect_resource_entries(res)
    assert "report.html" in entries
    assert "docs/index.html" in entries


def _build_manifestless_tabix_grr(
    root: pathlib.Path, *, csi: bool = False,
) -> pathlib.Path:
    """Realize a tabix score GRR, then strip every generated artifact.

    This is the hand-authored GRR shape ``collect_all_resources``
    explicitly tolerates: a resource directory with no ``.MANIFEST``, no
    per-file state under ``.grr/`` and no repository ``.CONTENTS.json.gz``.
    """
    (
        a_grr()
        .with_resource(
            "s",
            a_position_score()
            .with_tabix(csi=csi)
            .with_zero_based()
            .with_score("value", "float")
            .with_data("""
                chrom  pos_begin  pos_end  value
                chr1   10         20       0.1
            """),
        )
        .build_repo(root)
    )
    (root / "s" / GR_MANIFEST_FILE_NAME).unlink()
    shutil.rmtree(root / "s" / ".grr")
    (root / GR_CONTENTS_FILE_NAME).unlink()
    return root


def test_open_tabix_file_does_not_build_a_manifest(
    tmp_path: pathlib.Path,
) -> None:
    """gain#430: opening a table must not md5-scan a manifest-less resource.

    Building a manifest from the read path would turn a pure read into a
    full-resource md5 scan that also writes ``.grr/*.state`` files.
    """
    root = _build_manifestless_tabix_grr(tmp_path / "grr")

    proto = build_fsspec_protocol("t", f"file://{root}")
    res = proto.get_resource("s")
    with res.open_tabix_file("data.txt.gz") as tabix:
        assert len(list(tabix.fetch("chr1", 10, 20))) == 1

    assert not (root / "s" / ".grr").exists()
    assert not (root / "s" / GR_MANIFEST_FILE_NAME).exists()


def test_open_csi_tabix_file_of_a_manifestless_resource(
    tmp_path: pathlib.Path,
) -> None:
    """gain#430: no ``.MANIFEST`` must not mean a hard-coded ``.tbi``.

    With no manifest to consult the read path has to find the ``.csi``
    some other way -- otherwise a manifest-less GRR directory keeps
    failing with the exact pre-fix ``index ... not found``.
    """
    root = _build_manifestless_tabix_grr(tmp_path / "grr", csi=True)
    assert (root / "s" / "data.txt.gz.csi").exists()
    assert not (root / "s" / "data.txt.gz.tbi").exists()

    proto = build_fsspec_protocol("t", f"file://{root}")
    res = proto.get_resource("s")
    with res.open_tabix_file("data.txt.gz") as tabix:
        assert len(list(tabix.fetch("chr1", 10, 20))) == 1

    assert not (root / "s" / ".grr").exists()
    assert not (root / "s" / GR_MANIFEST_FILE_NAME).exists()


def test_open_tabix_file_of_a_manifested_resource_does_not_probe(
    tmp_path: pathlib.Path,
    mocker: MockerFixture,
) -> None:
    """gain#430: the manifest answers -- probing would cost a round-trip.

    ``file_exists`` is a network round-trip per candidate on the http and
    s3 protocols, so it must stay off the manifest-backed read path.
    """
    root = tmp_path / "grr"
    (
        a_grr()
        .with_resource(
            "s",
            a_position_score()
            .with_tabix()
            .with_zero_based()
            .with_score("value", "float")
            .with_data("""
                chrom  pos_begin  pos_end  value
                chr1   10         20       0.1
            """),
        )
        .build_repo(root)
    )

    proto = build_fsspec_protocol("t", f"file://{root}")
    res = proto.get_resource("s")
    probe = mocker.spy(proto, "file_exists")

    with res.open_tabix_file("data.txt.gz") as tabix:
        assert len(list(tabix.fetch("chr1", 10, 20))) == 1

    assert probe.call_count == 0


def test_open_tabix_file_of_a_read_only_resource_directory(
    tmp_path: pathlib.Path,
) -> None:
    """gain#430: a shared read-only GRR mount must still be readable."""
    root = _build_manifestless_tabix_grr(tmp_path / "grr")

    (root / "s").chmod(0o555)
    try:
        proto = build_fsspec_protocol("t", f"file://{root}")
        res = proto.get_resource("s")
        with res.open_tabix_file("data.txt.gz") as tabix:
            assert len(list(tabix.fetch("chr1", 10, 20))) == 1
    finally:
        (root / "s").chmod(0o755)


def test_obtain_resource_file_lock_rejects_non_local_protocol() -> None:
    """#473: a lockfile only means something on a local filesystem.

    The lock used to degrade to a no-op context manager off ``file``, so
    every caller "acquired" it instantly and the mutual exclusion the
    caching protocol depends on did not exist. Refuse instead.
    """
    proto = build_inmemory_test_protocol({"one": {GR_CONF_FILE_NAME: ""}})
    res = proto.get_resource("one")

    with pytest.raises(NotImplementedError) as excinfo:
        proto.obtain_resource_file_lock(res, GR_CONF_FILE_NAME)

    assert "memory" in str(excinfo.value)


def test_obtain_resource_file_lock_on_a_local_protocol_locks(
    tmp_path: pathlib.Path,
) -> None:
    """The ``file`` scheme still gets a real, mutually exclusive lock."""
    setup_directories(tmp_path, {"one": {GR_CONF_FILE_NAME: ""}})
    proto = build_filesystem_test_protocol(tmp_path)
    res = proto.get_resource("one")

    with proto.obtain_resource_file_lock(res, GR_CONF_FILE_NAME):
        second = proto.obtain_resource_file_lock(
            res, GR_CONF_FILE_NAME, timeout=0.1)
        with pytest.raises(TimeoutError), second:
            pass
