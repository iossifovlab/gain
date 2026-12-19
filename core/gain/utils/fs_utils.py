import datetime
import os
import posixpath
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from fsspec.core import url_to_fs

#: How long a presigned s3 url stays valid, in seconds -- and therefore how
#: long a pysam or pyBigWig handle opened on it does, since the library
#: re-requests that url on every seek. Every presign in gain passes this:
#: the GRR's ``_get_file_url`` and :func:`sign` below, whose callers may
#: hold the handle for the length of an import. The most SigV4 allows; see
#: ADR 0023 (gain#1398) for why the maximum and what a handle older than
#: this does.
S3_PRESIGN_EXPIRATION_SECONDS = 7 * 24 * 60 * 60


def is_s3url(path: str) -> bool:
    return path.startswith("s3://")


def abspath(filename: str) -> str:
    url = urlparse(filename)
    if url.scheme:
        return filename
    return os.path.abspath(filename)


def exists(filename: str) -> bool:
    fs, relative_path = url_to_fs(filename)
    return bool(fs.exists(relative_path))


def join(path: str, *paths: str) -> str:
    for i in range(len(paths) - 1, -1, -1):
        if urlparse(paths[i]).scheme:
            return str(os.path.join(*paths[i:]))
    return str(os.path.join(path, *paths))


def find_directory_with_a_file(
        filename: str,
        cwd: str | Path | None = None) -> Path | None:
    """Find a directory containing a file.

    Starts from current working directory or from a directory passed.
    """
    if cwd is None:
        curr_dir = Path(os.getcwd()).absolute()
    else:
        curr_dir = Path(cwd).absolute()

    pathname = curr_dir / filename
    if pathname.exists():
        return curr_dir

    for work_dir in curr_dir.parents:
        pathname = work_dir / filename
        if pathname.exists():
            return work_dir

    return None


def find_subdirectories_with_a_file(
    filename: str,
    cwd: str | Path | None = None,
) -> Sequence[Path]:
    """Find a list of subdirectories containing a file.

    Starts from current working directory or from a directory passed.
    """
    if cwd is None:
        curr_dir = Path(os.getcwd()).absolute()
    else:
        curr_dir = Path(cwd).absolute()

    result: list[Path] = []
    # Filesystem order, not sorted. A test that one bad resource does not
    # stop a sweep needs a good resource on both sides of it (aaa/, zzz/).
    for root, _dirs, files in curr_dir.walk(on_error=print):
        if filename in files:
            result.append(Path(root))
    return result


def modified(filename: str) -> datetime.datetime:
    """Return the modified timestamp of a file."""
    fs, relative_path = url_to_fs(filename)
    return cast(datetime.datetime, fs.modified(relative_path))


def containing_path(path: str | os.PathLike) -> str:
    """Return url to the resource that contains path.

    For file paths this is equivalent to the containing directory.
    For urls this is equivalent to the containing resource.
    """
    if not path:
        return str(path)
    url = urlparse(str(path))
    if url.scheme:
        if url.path:
            return os.path.dirname(path)
        return url.scheme + "://"
    return os.path.dirname(os.path.realpath(path))


def sign(filename: str) -> str:
    """Create a signed URL representing the given path.

    On s3 the url is presigned for :data:`S3_PRESIGN_EXPIRATION_SECONDS`.
    If the corresponding filesystem doesn't support signing then the
    filename is returned as is.
    """
    fs, relative_path = url_to_fs(filename)
    try:
        return cast(str, fs.sign(
            relative_path, expiration=S3_PRESIGN_EXPIRATION_SECONDS))
    except NotImplementedError:
        return filename


def copy(dest: str, src: str) -> None:
    """Copy a file or directory."""
    if os.path.isfile(src):
        dest_dirname = os.path.dirname(dest)
        if not os.path.exists(dest_dirname):
            os.makedirs(dest_dirname)
        shutil.copy(src, dest)
        return
    shutil.copytree(src, dest, dirs_exist_ok=True)


def tabix_index_filename(tabix_filename: str) -> str | None:
    """Given a Tabix/VCF filename returns a tabix index filename if exists."""
    if not exists(tabix_filename):
        raise OSError(f"tabix file '{tabix_filename}' not found")

    tbi_index_filename = f"{tabix_filename}.tbi"
    if exists(tbi_index_filename):
        return tbi_index_filename

    csi_index_filename = f"{tabix_filename}.csi"
    if exists(csi_index_filename):
        return csi_index_filename

    return None


def glob(path: str) -> list[str]:
    """Find files by glob-matching."""
    fs, relative_path = url_to_fs(path)
    return cast(list[str], fs.glob(relative_path))


def endswith_ci(filename: str, suffixes: str | tuple[str, ...]) -> bool:
    """Case-insensitively test a filename's suffix.

    The one place the "a suffix means the same thing whatever its case"
    rule is written down.  It exists because the alternative -- each site
    lowering the name itself -- is what gain#348 was: two places deciding
    the same thing about the same file from suffix vocabularies that had
    silently drifted apart, one of them case-sensitive.

    ``suffixes`` must be given in lower case; they are matched against the
    lowered filename.
    """
    return filename.lower().endswith(suffixes)


def find_ci(filename: str, substring: str) -> int:
    """Case-insensitively locate ``substring``, or return -1.

    The position-returning companion to :func:`endswith_ci`, for a caller
    that has to splice the original filename at the match rather than just
    test it.  Implemented with a regex rather than ``lower().find()`` so the
    index is an offset into the filename as GIVEN: lower-casing is not
    guaranteed to preserve length, and the caller rebuilds a name from this
    offset.
    """
    match = re.search(re.escape(substring), filename, re.IGNORECASE)
    return -1 if match is None else match.start()


COMPRESSED_EXTENSIONS = (".gz", ".bgz")


def is_compressed_filename(filename: str) -> bool:
    """Check if a file is compressed by its extension."""
    return filename.endswith(COMPRESSED_EXTENSIONS)


def compression_suffix(filename: str) -> str | None:
    """Return the compression suffix (.gz/.bgz) of a filename, or None."""
    for ext in COMPRESSED_EXTENSIONS:
        if filename.endswith(ext):
            return ext
    return None


def strip_compression_suffix(filename: str) -> str:
    """Return the filename without its compression suffix, if any."""
    suffix = compression_suffix(filename)
    return filename[:-len(suffix)] if suffix else filename


def read_bytes(url: str) -> bytes:
    """Return the content of the file at ``url``."""
    fs, path = url_to_fs(url)
    with fs.open(path, "rb") as infile:
        content: bytes = infile.read()
    return content


def write_bytes(url: str, content: bytes) -> None:
    """Write ``content`` to the file at ``url``.

    The parent directory is created when it is missing, as
    ``fsspec.open`` does in a write mode.
    """
    fs, path = url_to_fs(url)
    fs.makedirs(posixpath.dirname(path), exist_ok=True)
    with fs.open(path, "wb") as outfile:
        outfile.write(content)


def rm_file(path: str) -> None:
    """Remove a file."""
    fs, relative_path = url_to_fs(path)
    fs.rm_file(relative_path)


def _handle_env_variables(envdict: dict[str, Any] | None = None) -> None:
    """Handle filesystem-related environment variables.

    Passing certain settings as env variables is useful in certain scenarios
    like running on k8s. However certain fsspec settings canNOT be
    passed as env vars - see:
     * https://github.com/fsspec/s3fs/issues/432
     * https://github.com/fsspec/filesystem_spec/issues/1130

    To work around this issue we have our own set of environment variables. On
    module import we get these env variables and set the appropriate config
    variables for fsspec.
    """
    envdict = cast(
        dict[str, Any], envdict if envdict is not None else os.environ)
    if "S3_ENDPOINT_URL" not in envdict:
        return
    endpoint_url = envdict["S3_ENDPOINT_URL"]

    from fsspec.config import conf  # pylint: disable=import-outside-toplevel
    conf["s3"] = conf.get("s3", {})
    conf["s3"]["client_kwargs"] = conf["s3"].get("client_kwargs", {})
    client_kwargs = conf["s3"]["client_kwargs"]
    if "endpoint_url" not in client_kwargs:
        client_kwargs["endpoint_url"] = endpoint_url


_handle_env_variables()
