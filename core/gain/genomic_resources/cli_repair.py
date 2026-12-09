"""The narrowed repair of ``grr_manage repo-repair``.

In a git work tree a repair checks only the resources that changed since
the repair baseline. The repair baseline is a JSON file in the ``.grr``
directory at the root of the GRR. It holds the HEAD commit, the gain
version and the templates digest of the last successful repair, the
resources that the repair could not build because their DVC payload was
not in the checkout, and the paths that the work tree changed against the
HEAD commit when the repair ended.

A narrowed repair picks four groups of resources:

* each resource that holds a path that git reports as changed: the diff
  from the baseline commit to HEAD, the uncommitted and the untracked
  files of the work tree, and the uncommitted paths of the baseline;
* each resource whose ``reference_genome`` label names a picked resource
  of any type, or a resource that a changed path held and that is gone;
* each unbuilt resource of the baseline;
* when it picks any resource, or when a changed path belonged to a
  deleted resource, each resource whose implementation sets
  ``page_fingerprint_enabled = False``: the info pages of such a resource
  read other resources that the repair does not track.

A changed ``.gitignore`` picks each resource under its directory, and a
changed ``.gitignore`` above the root of the GRR picks each resource. A path
inside a ``.grr`` directory is not a change. Another path that no
resource holds picks nothing, unless the path is gone from the work tree:
a gone path can name a deleted resource. A narrowed repair trusts git: a
data edit that git cannot see needs ``--full``.

The files of the whole repository are ``.CONTENTS.json.gz``,
``.CONTENTS.sqlite3.gz``, the root ``index.html`` and ``about.html``.
When git reports no change at all, the baseline has no unbuilt resource
and each of these files is present, a narrowed repair does not scan the
GRR and writes none of them. Any change, a deleted resource or an edit
of ``about.md`` too, rebuilds them from one full scan.

The repair is full with ``--full``, ``--force`` or ``--without-dvc``,
outside a git work tree, when git ignores the GRR, when ``git`` is not on
``PATH`` and when no baseline can be used.
"""
import dataclasses
import json
import os
import pathlib
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Sequence

from gain import __version__, logging
from gain.genomic_resources import get_resource_implementation_builder
from gain.genomic_resources.fsspec_errors import GRR_INTERNAL_DIR
from gain.genomic_resources.fsspec_protocol import FsspecReadWriteProtocol
from gain.genomic_resources.repository import (
    GenomicResource,
    ReadWriteRepositoryProtocol,
)
from gain.genomic_resources.repository_ids import (
    GR_CONTENTS_FILE_NAME,
    GR_INDEX_FILE_NAME,
    GR_SQLITE_META_FILE_NAME,
    parse_resource_id_version,
)
from gain.genomic_resources.utils import read_resource_id_label
from gain.templates import templates_digest
from gain.templates.static_assets import repository_static_file_names

logger = logging.getLogger("grr_manage")

REPAIR_BASELINE_FILE_NAME = "repair_baseline.json"

# A full SHA-1 or SHA-256 object name. The baseline commit goes to git as
# an argument, so a value that git could read as an option is refused.
_COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclasses.dataclass(frozen=True)
class RepairBaseline:
    """What the last successful repair of a GRR in a git work tree saw.

    Attributes
    ----------
    commit
        The HEAD commit of the work tree when the repair started.
    gain_version
        The version of gain that ran the repair.
    templates_digest
        The digest of the page templates, see ``templates_digest``.
    unbuilt
        The ids of the resources that the repair could not build, because
        their DVC payload was not in the checkout.
    uncommitted
        The paths that the work tree changed against ``commit`` when the
        repair ended, relative to the root of the GRR. The repair checked
        the work tree with these changes, so a later discard of them is a
        change too.
    """

    commit: str
    gain_version: str
    templates_digest: str
    unbuilt: tuple[str, ...] = ()
    uncommitted: tuple[str, ...] = ()


def baseline_path(root: pathlib.Path) -> pathlib.Path:
    """Return the path of the repair baseline of the GRR at ``root``."""
    return root / GRR_INTERNAL_DIR / REPAIR_BASELINE_FILE_NAME


def _a_list(value: object) -> list:
    if not isinstance(value, list):
        raise TypeError(f"{value!r} is not a list")
    return value


def read_baseline(root: pathlib.Path) -> RepairBaseline | None:
    """Read the repair baseline of the GRR at ``root``.

    Return ``None`` when there is no baseline. Raise ``ValueError`` when
    the file cannot be read as a baseline.
    """
    path = baseline_path(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        baseline = RepairBaseline(
            commit=str(data["commit"]),
            gain_version=str(data["gain_version"]),
            templates_digest=str(data["templates_digest"]),
            unbuilt=tuple(str(item) for item in _a_list(data["unbuilt"])),
            uncommitted=tuple(
                str(item) for item in _a_list(data["uncommitted"])))
    except (OSError, TypeError, KeyError, json.JSONDecodeError) as err:
        raise ValueError(f"cannot read {path}: {err}") from err
    if _COMMIT_PATTERN.fullmatch(baseline.commit) is None:
        raise ValueError(
            f"cannot read {path}: {baseline.commit!r} is not a commit id")
    return baseline


def write_baseline(root: pathlib.Path, baseline: RepairBaseline) -> None:
    """Write ``baseline`` as the repair baseline of the GRR at ``root``."""
    path = baseline_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    # Remove a symlink at the temporary path, so that the write cannot
    # follow it out of the GRR.
    temp.unlink(missing_ok=True)
    temp.write_text(
        json.dumps(dataclasses.asdict(baseline), indent=2) + "\n",
        encoding="utf-8")
    temp.replace(path)


@dataclasses.dataclass(frozen=True)
class RepairPlan:
    """The resources that a repair checks, and where it saves its baseline.

    Attributes
    ----------
    resources
        The picked resources, in the order of the scan of the GRR.
    root
        The root directory of a GRR in a git work tree, or ``None``: then
        the repair writes no baseline.
    head
        The HEAD commit of the work tree when the repair started.
    git
        The path of the ``git`` executable.
    unchanged
        ``True`` when git reports no change since the repair baseline,
        the baseline has no unbuilt resource and each file of the whole
        repository is present: the repair then checks no
        resource and writes no file of the whole repository.
    """

    resources: Sequence[GenomicResource]
    root: pathlib.Path | None = None
    head: str | None = None
    git: str | None = None
    unchanged: bool = False

    def save_baseline(self, unbuilt: Iterable[str]) -> None:
        """Save the baseline of a repair that ended consistent.

        When git cannot list the changes of the work tree, remove the
        baseline instead: the next repair is then full.
        """
        if self.root is None or self.head is None or self.git is None:
            return
        try:
            paths = _changed_paths(self.git, self.root, self.head)
        except _GitError as err:
            logger.warning("%s", err)
            baseline_path(self.root).unlink(missing_ok=True)
            return
        write_baseline(self.root, RepairBaseline(
            commit=self.head,
            gain_version=__version__,
            templates_digest=templates_digest(),
            unbuilt=tuple(sorted(set(unbuilt))),
            uncommitted=tuple(sorted(filter(_is_change, paths)))))


class _GitError(Exception):
    """A git command failed."""


def _git(git: str, root: pathlib.Path, *args: str) -> str:
    # The C locale keeps the messages of git in English: plan_repair
    # reads the stderr of git.
    result = subprocess.run(
        [git, "-C", str(root), *args],
        env={**os.environ, "LC_ALL": "C"},
        capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise _GitError(
            f"git {' '.join(args)} exited with {result.returncode}: "
            f"{result.stderr.strip()}")
    return result.stdout


def _git_succeeds(git: str, root: pathlib.Path, *args: str) -> bool:
    result = subprocess.run(
        [git, "-C", str(root), *args],
        capture_output=True, text=True, check=False)
    return result.returncode == 0


def _is_ancestor(git: str, root: pathlib.Path, commit: str) -> bool:
    return _git_succeeds(
        git, root, "merge-base", "--is-ancestor", commit, "HEAD")


def _is_ignored(git: str, root: pathlib.Path) -> bool:
    return _git_succeeds(git, root, "check-ignore", "-q", ".")


def _git_changes(
    git: str, root: pathlib.Path, commit: str, *diff_options: str,
    specs: Sequence[str] = (),
) -> list[str]:
    """Return the NUL-separated outputs of the three git change queries.

    They are the diff from ``commit`` to HEAD, the uncommitted changes and
    the untracked files, each limited to the pathspecs ``specs``.
    """
    tail = ("--", *specs) if specs else ()
    diff = ("diff", "--name-only", "-z", "--no-renames", *diff_options)
    return [
        _git(git, root, *diff, commit, "HEAD", *tail),
        _git(git, root, *diff, "HEAD", *tail),
        _git(git, root, "ls-files", "--others", "--exclude-standard", "-z",
             *tail),
    ]


def _changed_paths(
    git: str, root: pathlib.Path, commit: str,
) -> set[str]:
    """Return the changed paths under ``root``, relative to ``root``."""
    outputs = _git_changes(git, root, commit, "--relative")
    paths = {
        path for output in outputs for path in output.split("\0") if path}
    if _ancestor_gitignore_changed(git, root, commit):
        # The manifests follow a .gitignore above the GRR too.
        paths.add(".gitignore")
    return paths


def _ancestor_gitignore_changed(
    git: str, root: pathlib.Path, commit: str,
) -> bool:
    """Tell if a ``.gitignore`` above ``root`` in the work tree changed."""
    prefix = _git(git, root, "rev-parse", "--show-prefix").strip("/\n")
    parts = prefix.split("/") if prefix else []
    specs = [
        ":(top)" + "/".join([*parts[:end], ".gitignore"])
        for end in range(len(parts))]
    if not specs:
        return False
    outputs = _git_changes(git, root, commit, specs=specs)
    return any(output.strip("\0\n") for output in outputs)


def _resources_of_paths(
    paths: Iterable[str], resources: Sequence[GenomicResource],
) -> set[str]:
    """Return the full ids of the resources that hold ``paths``.

    A changed ``.gitignore`` picks each resource under its directory: the
    manifest of a resource follows each ``.gitignore`` above it in the GRR.
    """
    by_dir = {res.get_full_id(): res for res in resources}
    picked: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if GRR_INTERNAL_DIR in parts:
            continue
        if parts[-1] == ".gitignore":
            prefix = "/".join(parts[:-1])
            picked.update(
                res_id for res_id in by_dir
                if not prefix or res_id.startswith(f"{prefix}/"))
        # ``end == 0`` gives the id ``""`` of a resource at the GRR root.
        for end in range(len(parts) - 1, -1, -1):
            res_dir = "/".join(parts[:end])
            if res_dir in by_dir:
                picked.add(res_dir)
                break
    return picked


def _missing_resource_ids(
    root: pathlib.Path, paths: Iterable[str],
    resources: Sequence[GenomicResource],
) -> set[tuple[str, tuple[int, ...]]]:
    """Return the ids that a gone path held by no current resource can
    name.

    A deleted or a moved resource leaves such paths. A path that is still
    in the work tree under ``root`` names no deleted resource. Each parent
    directory of a gone path is a candidate: an id and a version, ``(0,)``
    for a directory without a version suffix.
    """
    full_ids = {res.get_full_id() for res in resources}
    candidates: set[tuple[str, tuple[int, ...]]] = set()
    for path in paths:
        parts = path.split("/")
        if GRR_INTERNAL_DIR in parts or os.path.lexists(root / path):
            continue
        dirs = ["/".join(parts[:end]) for end in range(len(parts))]
        if any(res_dir in full_ids for res_dir in dirs):
            continue
        for res_dir in dirs[1:]:
            try:
                res_id, version = parse_resource_id_version(res_dir)
            except ValueError:
                continue
            candidates.add((res_id, version or (0,)))
    return candidates


def _genome_dependents(
    picked: set[str], gone: set[tuple[str, tuple[int, ...]]],
    resources: Sequence[GenomicResource],
) -> set[str]:
    """Return the resources whose ``reference_genome`` names a picked
    resource, or an id and a version in ``gone``.

    The picked resource can be of any type: a genome that changed its type
    is no longer a genome, but the pages of its scores still show it.
    A label without a version names each version of its id: a change of
    any version can change the version that the label resolves to. A label
    with a version names only that version.
    """
    genomes = {
        (res.resource_id, res.version) for res in resources
        if res.get_full_id() in picked}
    genomes |= gone
    if not genomes:
        return set()
    dependents = set()
    for res in resources:
        label = read_resource_id_label(res, "reference_genome")
        if label is None:
            continue
        try:
            label_id, label_version = parse_resource_id_version(label)
        except ValueError:
            continue
        if any(
                label_id == genome_id
                and label_version in (None, genome_version)
                for genome_id, genome_version in genomes):
            dependents.add(res.get_full_id())
    return dependents


def _has_page_fingerprint(res: GenomicResource) -> bool:
    """Tell if the info pages of ``res`` follow a page fingerprint.

    A resource whose type has no implementation that the lookup can find
    gets ``False``: an unregistered type, or a type that makes the lookup
    raise. The repair then picks it with any change, and the repair of
    the resource reports the failure.
    """
    try:
        builder = get_resource_implementation_builder(res.get_type())
    except Exception:  # ruff: ignore[blind-except] -- a bad type in a config
        return False
    if builder is None:
        return False
    return bool(getattr(builder, "page_fingerprint_enabled", True))


def _local_root(proto: ReadWriteRepositoryProtocol) -> pathlib.Path | None:
    if isinstance(proto, FsspecReadWriteProtocol) and proto.scheme == "file":
        return pathlib.Path(proto.root_path)
    return None


def _full(
    scan: Callable[[], Sequence[GenomicResource]], reason: str,
    root: pathlib.Path | None = None, head: str | None = None,
    git: str | None = None,
) -> RepairPlan:
    logger.info("repair mode: full (%s)", reason)
    return RepairPlan(scan(), root, head, git)


class _NeedsFullRepair(Exception):
    """Carry the reason why a repair checks every resource."""


def plan_repair(
    proto: ReadWriteRepositoryProtocol,
    scan: Callable[[], Sequence[GenomicResource]], *,
    full_reason: str | None,
) -> RepairPlan:
    """Pick the resources that ``repo-repair`` checks.

    ``scan`` returns all the resources of the GRR. A narrowed repair that
    finds no change does not call it and returns a plan with
    ``unchanged`` set. ``full_reason`` names the option that asks for a
    full repair, or is ``None``.
    """
    root = _local_root(proto)
    if root is None:
        return _full(scan, "the GRR is not a local directory")
    try:
        git, head = _git_head(root)
    except _NeedsFullRepair as err:
        return _full(scan, str(err))
    if full_reason is not None:
        return _full(scan, full_reason, root, head, git)
    try:
        baseline, paths = _changes_since_baseline(git, root)
    except _NeedsFullRepair as err:
        return _full(scan, str(err), root, head, git)
    if _is_unchanged(root, baseline, paths):
        logger.info(
            "repair mode: narrowed against %s, picked 0 resources",
            baseline.commit)
        logger.debug("picked resources: ")
        return RepairPlan((), root, head, git, unchanged=True)

    resources = scan()
    selected = _pick(root, baseline, paths, resources)
    logger.info(
        "repair mode: narrowed against %s, picked %d of %d resources",
        baseline.commit, len(selected), len(resources))
    logger.debug(
        "picked resources: %s",
        ", ".join(res.get_full_id() for res in selected))
    return RepairPlan(selected, root, head, git)


#: The files of the whole repository that a repair writes, the static
#: assets that the pages load included.
_REPOSITORY_FILES = (
    GR_CONTENTS_FILE_NAME, GR_SQLITE_META_FILE_NAME,
    GR_INDEX_FILE_NAME, "about.html",
    *repository_static_file_names(),
)


def _is_unchanged(
    root: pathlib.Path, baseline: RepairBaseline, paths: Iterable[str],
) -> bool:
    """Tell if a narrowed repair has nothing to check or to write.

    git reports no change outside each ``.grr`` directory, the baseline
    has no unbuilt resource and each file of the whole repository is
    present: git cannot see a deleted file that it ignores.
    """
    return (
        not baseline.unbuilt
        and not any(map(_is_change, paths))
        and all((root / name).is_file() for name in _REPOSITORY_FILES))


def _is_change(path: str) -> bool:
    """Tell if ``path`` is outside each ``.grr`` directory."""
    return GRR_INTERNAL_DIR not in path.split("/")


def _git_head(root: pathlib.Path) -> tuple[str, str]:
    """Return the git executable and the HEAD commit of the GRR at ``root``.

    Raise ``_NeedsFullRepair`` when git cannot narrow the repair.
    """
    git = shutil.which("git")
    if git is None:
        raise _NeedsFullRepair("git is not on PATH")
    try:
        inside = _git(git, root, "rev-parse", "--is-inside-work-tree")
    except _GitError as err:
        if "not a git repository" in str(err):
            raise _NeedsFullRepair(
                "the GRR is not in a git work tree") from err
        logger.warning("%s", err)
        raise _NeedsFullRepair("git cannot read the work tree") from err
    if inside.strip() != "true":
        raise _NeedsFullRepair("the GRR is not in a git work tree")
    if _is_ignored(git, root):
        # git lists no change of an ignored file: a narrowed repair would
        # pick nothing.
        raise _NeedsFullRepair("git ignores the GRR")
    try:
        head = _git(git, root, "rev-parse", "--verify", "HEAD").strip()
    except _GitError as err:
        raise _NeedsFullRepair("the git work tree has no commit") from err
    return git, head


def _changes_since_baseline(
    git: str, root: pathlib.Path,
) -> tuple[RepairBaseline, set[str]]:
    """Return the repair baseline and the paths changed since it.

    Raise ``_NeedsFullRepair`` when no usable baseline exists.
    """
    try:
        baseline = read_baseline(root)
    except ValueError as err:
        logger.warning("%s", err)
        raise _NeedsFullRepair(
            "the repair baseline cannot be read") from err
    if baseline is None:
        raise _NeedsFullRepair("no repair baseline")
    reason = _baseline_mismatch(git, root, baseline)
    if reason is not None:
        raise _NeedsFullRepair(reason)
    try:
        paths = _changed_paths(git, root, baseline.commit)
    except _GitError as err:
        logger.warning("%s", err)
        raise _NeedsFullRepair(
            "git cannot list the changed files") from err
    paths.update(baseline.uncommitted)
    return baseline, paths


def _pick(
    root: pathlib.Path, baseline: RepairBaseline, paths: set[str],
    resources: Sequence[GenomicResource],
) -> list[GenomicResource]:
    """Pick the resources that the changed ``paths`` and ``baseline`` name."""
    picked = _resources_of_paths(paths, resources)
    gone = _missing_resource_ids(root, paths, resources)
    picked |= _genome_dependents(picked, gone, resources)
    picked.update(
        res.get_full_id() for res in resources
        if res.resource_id in baseline.unbuilt)
    if picked or gone:
        # The page fingerprint does not cover what the info pages of such
        # a resource read, so any change can make its pages stale. A
        # deleted resource is a change too: a page can name it.
        picked.update(
            res.get_full_id() for res in resources
            if not _has_page_fingerprint(res))
    return [res for res in resources if res.get_full_id() in picked]


def _baseline_mismatch(
    git: str, root: pathlib.Path, baseline: RepairBaseline,
) -> str | None:
    """Return why ``baseline`` cannot narrow a repair, or ``None``."""
    if not _is_ancestor(git, root, baseline.commit):
        return "the baseline commit is not an ancestor of HEAD"
    if baseline.gain_version != __version__:
        return "the gain version differs from the baseline"
    if baseline.templates_digest != templates_digest():
        return "the templates digest differs from the baseline"
    return None
