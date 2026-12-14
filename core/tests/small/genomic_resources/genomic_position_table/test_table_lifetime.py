"""What a position table may hold, while it is closed and after it is dropped.

Two halves of one question, and this file holds both.  **Dropped**: a closed
and dropped table must be collectable -- nothing may pin it (gain#345, below).
**Closed**: a table that is closed but deliberately kept alive must hold only
what ``open()`` cannot rebuild, so that what a caching holder retains is a
shell rather than a copy of the file (gain#350 --
test_a_closed_table_releases_what_open_established and the two
retention-shape tests are the release policy stated on
``GenomicPositionTable.close()``, checked against all four backends, plus two
chromosome-MAPPED fixtures without which the base class's ``chrom_map`` and
``rev_chrom_map`` are ``None`` throughout and every question asked of them is
answered vacuously).  The check reads fields by VALUE, not identity, so a
helper object filled in place is not invisible to it, and it has tests of its
own -- test_the_release_check_sees_a_field_filled_in_place and its two
neighbours (gain#360).  The reopen half runs over two more fixture sets:
``header_mode: list`` (gain#361) and the multi-contig ones, whose region is
on the SECOND contig so a partial rebuild of the chromosome state is
distinguishable from a whole one (gain#360).

And a shell that **refuses to be read**: what a closed table answers is the
other side of what it releases, so it is pinned here too --
test_a_closed_table_refuses_its_file_chromosomes and
test_a_closed_table_refuses_a_chromosome_length hold every backend to one
``ValueError``, and the header-only fixture beside them holds the guard to
being about the missing handle rather than about an empty contig list, which an
open table may legitimately have (gain#358).  Both are asked over
``_LIFETIME_BACKENDS`` rather than the four bare backends, so the mapped
fixtures ask them through a populated ``chrom_map`` as well as a vacant one.
The in-memory ``get_chromosome_length``'s OPEN-table diagnostic -- which
contigs the message must name -- stays where its empty/unknown-contig policy
already lives, in test_inmemory_genomic_position_table.py.

The second half only matters because the first can be satisfied without it: a
table can be perfectly collectable and still be several megabytes that nobody
will ever read again, for as long as its holder lives.  An annotation pipeline
is exactly such a holder -- it keeps its scores for the whole run, closing and
reopening them around the reads.

**Why collectability is pinned at all.** The repair path builds a table
**per region task** --
``scan.do_min_max`` and ``scan.do_histogram`` each build a score
with ``build_score_from_resource``, so a whole-genome
``grr_manage resource-repair`` opens and drops thousands of tables in one
process.  Nothing in that path caps how many may be alive at once, because
nothing needs to: each one is closed and dropped before the next is built.  So
the only thing keeping the process bounded is that a dropped table is actually
*collected*, and that is what this file pins.

It is easy to break from a long way away.  ``@cache``/``@lru_cache`` on any
method of a table is enough on its own: ``functools`` keeps the memo dict on the
class-level function object and keys it by the call arguments, ``self``
included, so the decorator alone is a strong reference to every instance the
method was ever called on, held for the life of the process and never evicted
(gain#345 -- ``get_file_chromosomes`` carried exactly that, and
``_build_chrom_mapping`` calls it from ``open()``, so *every* opened table was
pinned).  A class-level registry, a bound method handed to a module-level
callback, or a self-referencing closure retained past ``close()`` would all do
the same.

None of those announce themselves.  The leak has no failure mode at all until
the process runs long enough for it to matter, and then it surfaces as repair
being OOM-killed, a very long way from the decorator that caused it -- which is
why a test asserts collectability directly rather than waiting for a memory
budget somewhere to be exceeded.

Asked of **all four backends**, not just bigWig: the retention mechanism is a
property of the table base class and its decorators, so a backend is not
special until it is measured to be.  bigWig is merely where it hurt first,
because its instances retained a contig dict (and, until the buffered fetch
strategy was removed, an interval buffer), and it is the backend whole-genome
repair scans.

**"All four backends" is itself pinned**, by
test_every_backend_in_the_tree_is_in_the_backend_list.  Every test here
parametrises over a hand-maintained list, so a backend absent from it is a
backend none of them ever instantiates -- and since #354 made ``close()``
concrete, a backend that never wrote one is no longer refused at construction
either, so nothing at all would report it (gain#359).  The sweep closes that:
it asks ``GenomicPositionTable.__subclasses__()`` what backends really exist
and fails the ones no fixture builds.
"""
from __future__ import annotations

import asyncio
import gc
import importlib
import inspect
import pathlib
import pkgutil
import textwrap
import weakref
from collections.abc import Callable, Sized
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest
from gain.genomic_resources.bigwig_scores import (
    extract_bigwig_value,
)
from gain.genomic_resources.genomic_position_table import (
    TabixGenomicPositionTable,
    build_genomic_position_table,
)
from gain.genomic_resources.genomic_position_table.record import (
    PAYLOAD,
    POS_BEGIN,
)
from gain.genomic_resources.genomic_position_table.table import (
    ContigExtent,
    GenomicPositionTable,
    PayloadKind,
)
from gain.genomic_resources.genomic_position_table.table_bigwig import (
    BigWigTable,
)
from gain.genomic_resources.genomic_position_table.table_inmemory import (
    InmemoryGenomicPositionTable,
)
from gain.genomic_resources.genomic_scores import (
    GenomicScore,
    PositionScore,
)
from gain.genomic_resources.score_def import (
    extract_column_value,
)
from gain.genomic_resources.testing import (
    build_filesystem_test_resource,
    setup_bigwig,
    setup_directories,
    setup_tabix,
    setup_vcf,
)
from gain.genomic_resources.testing.bigwig_score_builder import a_bigwig_score
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.table_score_builder import a_position_score

from .test_backend_record_contract import (
    _BACKENDS,
    Backend,
    _build_bigwig,
    _build_tabix,
    _build_tabular,
    build_every_backend,
)


def _build_mapped_tabular(
    tmp_path: pathlib.Path, *, tabix: bool,
) -> Backend:
    """A tabular score whose file contigs are PREFIXED into reference space.

    The four backend fixtures this file borrows from
    test_backend_record_contract.py all configure no ``chrom_mapping``, and a
    table without one never builds ``chrom_map``/``rev_chrom_map`` at all --
    they are ``None`` before its open, after it and after its close.  Every
    question this file asks about the chromosome map is therefore answered
    vacuously by those four: the release policy passes because the field was
    never populated, and the reopen check passes because a map that was never
    built cannot fail to be rebuilt.

    ``add_prefix: chr`` over a file whose contig is ``1`` is the cheapest
    resource that populates both maps, and it makes the two failures visible.
    A closed table that kept them would be caught, and -- the sharper half -- a
    reopened table that failed to rebuild them would answer
    ``unmap_chromosome('chr1') -> 'chr1'`` against a file that has no ``chr1``,
    and return no records at all.  A table that rebuilt them PARTIALLY is
    the ``_MULTI_CONTIG_BACKENDS`` fixtures' question, not this one's: on a
    single contig, the first entry of the map is the whole map.
    """
    return _build_tabular(tmp_path, tabix=tabix, add_prefix="chr")


def _build_mapped_inmemory(tmp_path: pathlib.Path) -> Backend:
    return _build_mapped_tabular(tmp_path, tabix=False)


def _build_mapped_tabix(tmp_path: pathlib.Path) -> Backend:
    return _build_mapped_tabular(tmp_path, tabix=True)


# The four backends, plus the two chromosome-MAPPED tabular fixtures that make
# the base class's ``chrom_map``/``rev_chrom_map`` non-vacuous.  Kept here
# rather than in _BACKENDS: that list is "every backend in the tree", which the
# record-contract file it lives in reads as an exhaustiveness claim, and a
# mapped in-memory table is not a sixth backend.
_MAPPED_BACKENDS = [
    pytest.param(
        _build_mapped_inmemory, extract_column_value,
        id="inmemory-mapped"),
    pytest.param(_build_mapped_tabix, extract_column_value, id="tabix-mapped"),
]
_LIFETIME_BACKENDS = [
    *_BACKENDS, *_MAPPED_BACKENDS,
]


def _open_scan_close(
    build: Callable[[pathlib.Path], Backend], tmp_path: pathlib.Path,
) -> weakref.ref:
    """Run one region task's worth of work, return a ref to its table.

    Deliberately the whole cycle a repair task performs -- build, open, scan,
    close -- and not merely construction: several of the ways a table gets
    pinned only fire on ``open()`` (``_build_chrom_mapping``) or on the first
    fetch, so a test that never opened one would miss them.
    """
    score, region = build(tmp_path)
    chrom, pos_begin, pos_end = region
    with score.open():
        # exercise the fetch path: some retention is only established once a
        # backend has parsed and buffered something
        list(score.fetch_region_segments_scores(
            chrom, pos_begin, pos_end, None))
    ref = weakref.ref(score.table)
    del score
    return ref


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_closed_and_dropped_table_is_collected(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """No table may outlive the score that owned it.

    The assertion is on the **weakref**, not on any memory figure: a byte
    threshold would be flaky and would only catch a leak once it was already
    large, whereas one surviving instance is already the bug -- the repair path
    creates them without bound, so a leak of one per task and a leak of ten
    thousand are the same defect caught at different times.
    """
    ref = _open_scan_close(build, tmp_path)
    gc.collect()

    assert ref() is None, (
        f"{type(ref()).__name__} survived close() and being dropped -- "
        f"something holds a strong reference to it. A whole-genome "
        f"resource-repair builds one table per region task, so anything "
        f"retaining them grows without bound (gain#345)."
    )


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_tables_do_not_accumulate_over_repeated_open_close_cycles(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The repair shape itself: many tables in sequence, none accumulating.

    The single-instance test above is the sharper statement, but it can be
    satisfied by a cache that happens to evict the one entry it holds.  This
    one asks the question repair actually asks -- does the *n*-th task leave
    anything behind -- and so also catches a bounded-but-large cache, which
    would still be several thousand live tables deep into a whole-genome run.
    """
    # a directory per round: the builders realize a resource on disk, and
    # rebuilding into one that is already populated fails
    refs = [
        _open_scan_close(build, tmp_path / f"round{i}")
        for i in range(5)
    ]
    gc.collect()

    alive = [r for r in refs if r() is not None]
    assert not alive, (
        f"{len(alive)} of {len(refs)} tables survived their open/close "
        f"cycle; repair would retain one per region task (gain#345)."
    )


def test_no_table_method_is_memoised_at_class_level() -> None:
    """Ban the specific decorator that caused gain#345, by name.

    The two tests above catch the *effect*, but only for the four backends
    they instantiate and only along the code path they exercise.  This one
    catches the cause on any method of any table class, including one whose
    call site a test never reaches -- ``functools`` marks every memoised
    wrapper with a ``cache_info`` attribute, so the ban is checkable directly.

    ``staticmethod``/``classmethod`` are unwrapped before the check because
    the descriptor hides the wrapper's attributes: neither keys on ``self``
    and so neither reproduces gain#345 on its own, but
    ``@staticmethod @lru_cache def f(table)`` takes a table as its argument
    and pins it exactly as the original did.

    Per-instance memoisation is unaffected and is the intended replacement:
    ``cached_property`` stores into the instance ``__dict__`` and a plain
    attribute set in ``open()`` is not a wrapper at all, so neither is caught
    here.
    """
    # __subclasses__ only sees classes whose module has been imported, so the
    # backend package is walked rather than left to whatever an earlier import
    # happened to pull in.  Without this the ban silently becomes vacuous for
    # exactly the case it exists to catch: a new backend in a module no test
    # in this file touches.  It used to import the four by name, which cannot
    # reach that new module either -- the walk can, and
    # test_the_backend_sweep_walks_the_backend_package guards it, so the ban
    # inherits a vacuity guard it never had (gain#359).
    _walk_the_backend_package()

    offenders = []
    for klass in [GenomicPositionTable, *_all_subclasses(GenomicPositionTable)]:
        for name, attr in vars(klass).items():
            target = getattr(attr, "__func__", attr)
            if hasattr(target, "cache_info"):
                offenders.append(f"{klass.__name__}.{name}")

    assert not offenders, (
        f"class-level memoisation on table method(s): {offenders}. "
        f"functools keeps the memo on the class and keys it by self, so this "
        f"pins every instance the method is called on for the life of the "
        f"process (gain#345). Memoise per instance instead -- cached_property, "
        f"or an attribute computed in open()."
    )


def _all_subclasses(klass: type) -> list[type]:
    subs = list(klass.__subclasses__())
    return subs + [s for sub in subs for s in _all_subclasses(sub)]


_BACKEND_PACKAGE = "gain.genomic_resources.genomic_position_table"


def _walk_the_backend_package() -> set[str]:
    """Import every module of the backend package; return their names.

    Walked rather than named one by one, because a hand-written module list
    is the one thing that cannot reach a backend added in a NEW module, and a
    backend added in a new module is exactly what the sweep below exists to
    catch.  The memoisation ban above walks for the same reason.
    """
    package = importlib.import_module(_BACKEND_PACKAGE)
    walked = set()
    for _finder, name, _ispkg in pkgutil.walk_packages(
            package.__path__, prefix=f"{package.__name__}."):
        importlib.import_module(name)
        walked.add(name)
    return walked


def _backend_package_modules_on_disk() -> set[str]:
    """The same module names, read off the filesystem instead of imported.

    An INDEPENDENT answer to what the package contains, which is what makes it
    usable as the walk's floor.  Derived rather than hand-listed for the
    reason the walk itself is: a list of four names cannot notice a fifth
    module, and noticing a fifth module is the whole job.

    It also sees one thing ``pkgutil`` cannot.  ``pkgutil``'s file finder
    skips a directory with no ``__init__.py``, so a backend under a NAMESPACE
    subpackage is invisible to the walk -- but it is on disk, so the two
    answers disagree and the guard fires.
    """
    package = importlib.import_module(_BACKEND_PACKAGE)
    root = pathlib.Path(package.__path__[0])
    return {
        ".".join((
            _BACKEND_PACKAGE, *path.relative_to(root).with_suffix("").parts,
        ))
        for path in root.rglob("*.py")
        if path.name != "__init__.py" and "__pycache__" not in path.parts
    }


def _qualified(klass: type) -> str:
    return f"{klass.__module__}.{klass.__name__}"


def _concrete_backends_in_the_tree() -> set[type]:
    """Every concrete ``GenomicPositionTable`` subclass this package ships.

    Two kinds of subclass are filtered out, both deliberately:

    * classes defined outside the backend package -- a test double is not a
      backend.  test_genomic_position_table.py's ``_OnlyFindsLengths`` is one,
      and whether it is imported at the moment this runs depends on collection
      order, so counting it would make the sweep pass or fail by test
      selection.  The filter is the PACKAGE and not the wider ``gain.``
      namespace so that it reaches exactly as far as the walk does: a
      ``gain.`` filter would admit a class from a module the walk never
      imports, and whether it was seen would again come down to what else the
      session happened to load.
    * ABSTRACT intermediates.  Introducing a shared abstract base between
      ``GenomicPositionTable`` and the concrete backends is a refactor, not a
      fifth backend, and must not have to be given a fixture.
    """
    _walk_the_backend_package()

    return {
        klass
        for klass in _all_subclasses(GenomicPositionTable)
        if klass.__module__.startswith(f"{_BACKEND_PACKAGE}.")
        and not inspect.isabstract(klass)
    }


def _undeclared_backends(
    attribute: str, member_type: type, *, own: bool,
) -> list[str]:
    """The concrete backends whose ``attribute`` is not a ``member_type``.

    The one shape of every "each backend declares X" sweep, so that a fifth
    backend is held to each declaration the moment it exists.  ``own`` is
    where the sweeps differ: a fact a subclass may rightly inherit
    (``chrom_length_source`` -- the VCF backend inherits the tabix probe and
    its claim with it) is read through the class, while one it must state
    for itself (``payload_kind`` -- the VCF backend yields a payload the
    tabix class does not) is read from the class's own namespace, so that
    an inherited member does not pass for a declaration.
    """
    return sorted(
        klass.__name__
        for klass in _concrete_backends_in_the_tree()
        if not isinstance(
            vars(klass).get(attribute) if own
            else getattr(klass, attribute, None),
            member_type)
    )


def test_the_backend_sweep_walks_the_backend_package() -> None:
    """The sweep's vacuity guard, and it guards the WALK.

    The walk is what discovers a backend nothing else imports, and it is the
    only thing that does, so both the sweep below and the memoisation ban
    above are worth exactly what it is worth.  Nothing downstream of it can
    report it broken: a dead walk leaves the four backends discoverable
    anyway, since the package ``__init__`` imports three of them and
    ``utils`` the fourth.  So a guard phrased as "the sweep still finds the
    four backends" passes with the walk entirely dead -- measured, and the
    reason this is phrased over module names instead (gain#359).

    The floor is read off the filesystem rather than written down, for the
    same reason the walk is a walk: four names cannot notice a fifth module.
    Both sides come from ``__path__``, so the count is asserted too -- a
    package that enumerated as empty would otherwise satisfy the comparison.
    """
    on_disk = _backend_package_modules_on_disk()
    assert on_disk, (
        f"no modules found on disk under {_BACKEND_PACKAGE}, so the floor "
        f"this guard compares against is empty and would accept any walk at "
        f"all. The package layout moved, or __path__ no longer points at it."
    )

    unreached = sorted(on_disk - _walk_the_backend_package())
    assert not unreached, (
        f"the sweep's package walk did not reach {unreached}, though those "
        f"modules are on disk in the package -- so the only thing that "
        f"discovers a backend nothing imports is blind to them, and both "
        f"test_every_backend_in_the_tree_is_in_the_backend_list and "
        f"test_no_table_method_is_memoised_at_class_level would pass without "
        f"ever seeing one. The usual cause is a subpackage with no "
        f"__init__.py, which pkgutil's file finder skips."
    )


def test_every_backend_in_the_tree_is_in_the_backend_list(
    tmp_path: pathlib.Path,
) -> None:
    """A backend nobody added a fixture for is a backend nothing tests.

    ``_BACKENDS`` is hand-maintained, and every release-policy test in this
    file parametrises over it (through ``_LIFETIME_BACKENDS``).  So a fifth
    backend that is simply not in the list is never instantiated by
    test_a_closed_table_releases_what_open_established,
    test_a_closed_and_dropped_table_is_collected or
    test_a_reopened_table_answers_exactly_as_before_it_was_closed -- and all
    three stay green while it leaks (gain#359).

    That hole is the one #354 opened by making ``close()`` concrete, and the
    ``genomic_position_table`` package ledger states what it costs an
    out-of-tree backend.  In here what matters is the division of labour:
    test_a_closed_table_releases_what_open_established catches a backend with
    no ``close()`` of its own AND one written without ``super().close()``, on
    any backend it is handed -- and handing it one is the only thing it cannot
    do for itself.  This is what hands it one.

    Asked of ``_BACKENDS`` and not ``_LIFETIME_BACKENDS``: the mapped fixtures
    build the same classes over a chromosome map and make no exhaustiveness
    claim of their own.
    """
    listed = {
        type(score.table): backend_id
        for backend_id, score in build_every_backend(tmp_path).items()
    }
    in_tree = _concrete_backends_in_the_tree()
    listed_classes = set(listed)

    # Qualified: two backends in different modules may share a class name, and
    # the module is also where the reader has to go next.
    unlisted = sorted(_qualified(klass) for klass in in_tree - listed_classes)
    assert not unlisted, (
        f"{unlisted} are position-table backends in the tree with no entry in "
        f"_BACKENDS, so no release-policy test ever instantiates one. Add a "
        f"builder returning an unopened score over a resource of that "
        f"backend's format, and a pytest.param for it in _BACKENDS "
        f"(test_backend_record_contract.py) -- the lifetime tests in this "
        f"file pick it up from there."
    )

    stale = sorted(
        f"{listed[klass]} ({_qualified(klass)})"
        for klass in listed_classes - in_tree
    )
    assert not stale, (
        f"_BACKENDS entries {stale} build tables that are not concrete "
        f"GenomicPositionTable subclasses shipped by gain -- the class was "
        f"moved out of the gain package, or the builder no longer returns a "
        f"score over that backend at all. Fix the builder or drop the entry. "
        f"(A backend made ABSTRACT does not reach here: building its fixture "
        f"above raises TypeError first.)"
    )


def test_every_backend_in_the_tree_declares_its_payload_kind() -> None:
    """The declaration is an obligation on every concrete backend, and it
    has to be the class's OWN: a backend that subclasses another inherits
    that one's kind, and the VCF backend shows the inherited kind can be
    wrong.  (The sweep's vacuity guard is
    test_the_backend_sweep_walks_the_backend_package.)
    """
    undeclared = _undeclared_backends("payload_kind", PayloadKind, own=True)

    assert undeclared == [], (
        f"backend(s) {undeclared} do not declare payload_kind; say what a "
        f"record's payload slot holds on that format")


def test_the_base_table_declares_no_payload_kind() -> None:
    """No default: a fresh subclass of the base is refused, not routed."""
    with pytest.raises(AttributeError, match="payload_kind"):
        _ = GenomicPositionTable.payload_kind


def test_the_base_declares_exactly_its_class_vars() -> None:
    """The base's ClassVars are pinned by equality, owed and optional apart.

    Two are owed -- a backend that has not stated them is refused, so the
    base gives them no default -- and the other two are defaulted.  A
    ClassVar that grows back after being retired (gain#1539 retired one
    that re-stated what ``payload_kind`` says; the ledger in the package
    ``__init__`` has it), or a new one, fails here by name, so adding a
    declaration to every backend is a deliberate act.
    """
    class_vars = {
        name
        for name, annotation in GenomicPositionTable.__annotations__.items()
        if "ClassVar" in str(annotation)
    }

    assert class_vars == {
        "COLUMN_KEY_SPELLINGS",
        "chrom_length_source",
        "payload_kind",
        "supports_value_arrays",
    }
    assert {
        name for name in class_vars
        if not hasattr(GenomicPositionTable, name)
    } == {"chrom_length_source", "payload_kind"}


# The fields a CLOSED table is still allowed to hold, each with the reason it
# is exempt.  This list is the release policy stated on
# ``GenomicPositionTable.close()``, written out as data: everything else a
# table picks up between construction and close is file-derived and must be
# released.
#
# It is an ALLOW-LIST on purpose.  A field added to a backend's ``open()`` or
# fetch path without a matching release fails
# test_a_closed_table_releases_what_open_established, and the only way to make
# that pass without releasing it is to name it here with a reason -- which is a
# decision recorded in a diff, rather than a field that quietly joined what a
# closed table retains.
#
# It is keyed by FIELD, so it cannot state a carve-out that depends on where
# the field's value came from.  ``header`` is that case: released under
# ``header_mode: file``, kept under ``list``.  No fixture here runs in list
# mode, so ``header`` is deliberately NOT on this list -- its list-mode
# retention is pinned by _CONFIGURED_HEADER_BACKENDS on the reopen test
# instead.  Adding a list-mode fixture to _LIFETIME_BACKENDS would need an
# entry here, and that entry would exempt the file-mode fixtures with it
# (gain#361).
_MAY_SURVIVE_CLOSE = {
    "chrom_key": "core column key: resolved from the definition and header",
    "pos_begin_key": "core column key: resolved from the definition and header",
    "pos_end_key": "core column key: resolved from the definition and header",
    "ref_key": "core column key: resolved from the definition and header",
    "alt_key": "core column key: resolved from the definition and header",
    "genomic_resource": (
        "the table's own resource -- the first of the three things the "
        "policy says a closed table keeps, handed in at construction. Its "
        "lazily loaded manifest memo is populated by the tabix and VCF "
        "open() paths, which the by-value snapshot sees one level down; that "
        "is the resource's state, not the table's (gain#360)."
    ),
    "definition": (
        "the table's own definition -- configuration, handed in at "
        "construction, never read from the file and never written to by the "
        "table (#502). Bounded by the config."
    ),
    "_last_call": (
        "the previous query's (chrom, pos_begin, pos_end) -- three values "
        "describing a CALL, not file content, and the tabix read cascade's "
        "own cursor. Bounded at three."
    ),
    "_window": (
        "the bigWig backend's adaptive fetch window: a records-per-call "
        "target from the config and a base-pair stride retuned from the "
        "record density each fetch observed. The stride IS file-derived, but "
        "density is a property of the resource, so it is kept across fetches "
        "on purpose (AdaptiveFetchWindow) -- and a close/reopen cycle is the "
        "same resource, so resetting it would make every reopened table "
        "re-converge from scratch. Two ints, bounded at two (gain#360)."
    ),
}


class _Constructed:
    """What a table held at construction: each field by identity and by shape.

    The release policy's baseline, taken before ``open()``.  Identity is what
    a rebound field shows; :func:`_shape` is what a field filled in place
    shows, and the reason it is needed is written there (gain#360).
    """

    def __init__(self, table: GenomicPositionTable) -> None:
        self.values = dict(vars(table))
        self.shapes = {
            name: _shape(value) for name, value in self.values.items()}

    def established_in(self, current: dict[str, object]) -> set[str]:
        """The fields ``current`` holds that construction did not.

        Rebound by the open, or the same object with a different shape.
        """
        return {
            name for name, value in current.items()
            if name not in self.values or self.values[name] is not value
            or _shape(value) != self.shapes[name]
        }

    def is_released(self, name: str, value: object) -> bool:
        """Whether a field the open/read established has been given up.

        Released means one of: ``None``; an empty container; or back to the
        shape the table was constructed with -- the three forms the backends'
        releases actually take (``self.parser = None``,
        ``self.records_by_chr = {}``, ``self.chroms = {}``, a helper reset to
        its initial numbers).  What they have in common is that the field no
        longer holds anything read out of the file.

        Shape, not ``==``: on an object without ``__eq__`` that is identity,
        which a helper reset in place passes trivially and a helper rebuilt
        afresh never does.  What shape cannot tell apart -- two non-empty
        containers of one size -- the still-holding sweep in
        :func:`_retained_after_close` reports regardless.
        """
        if value is None:
            return True
        if _held(value) == 0:
            return True
        return _shape(value) == self.shapes.get(name)


def _shape(value: object) -> object:
    """A cheap by-value fingerprint of what a field holds.

    Taken before ``open()`` and again after ``close()``, so that a field
    FILLED in place -- the same object, with more inside it -- reads as
    established and then as retained, where a diff of identities sees the
    same object twice (gain#360).  A primitive is itself.  A container is its
    size and nothing more, because what it holds is the payload and how much
    of it is the question -- a ``Sized`` helper's own scalar attributes are
    not read.  An object is its own attributes, each a leaf: deep enough to
    see a dict grow inside a helper or an int retuned from the file, shallow
    enough never to walk into the resource's repository (it does read one
    level into the resource itself, which is why ``genomic_resource`` is in
    ``_MAY_SURVIVE_CLOSE``).  Anything else -- a handle, a generator, a
    callable, whose state is a closure and not its ``__dict__`` -- is opaque,
    and unchanged for as long as it is the same object.

    Not a ``deepcopy``: the VCF backend's ``header`` is a pysam object that
    refuses to be copied at all, and a copy of an object that compares by
    identity would never equal the original.
    """
    if (isinstance(value, Sized) or callable(value)
            or not hasattr(value, "__dict__")):
        return _leaf(value)
    return {name: _leaf(attribute) for name, attribute in vars(value).items()}


def _leaf(value: object) -> object:
    """A field's fingerprint with no looking inside: itself, its size or id."""
    if value is None or isinstance(value, str | bytes | int | float):
        return value
    held = _held(value)
    if held is not None:
        return held
    return id(value)


def _held(value: object) -> int | None:
    """How many things a field holds, or ``None`` if it is not a container.

    ``len()`` and nothing cleverer, which is what makes this answerable for
    *anything* a backend might hold: a list, a dict, a ``Counter``, a ``Box``
    -- and a table's own helper objects, which define ``__len__`` precisely
    because they are collections (``LineBuffer`` is a deque of records).  A
    str/bytes is not a container of records and is excluded, as is anything
    whose ``len()`` refuses.
    """
    if isinstance(value, str | bytes) or not isinstance(value, Sized):
        return None
    try:
        return len(value)
    except TypeError:  # pragma: no cover - a Sized that will not measure
        return None


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_closed_table_releases_what_open_established(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The release policy, asked of every backend at once.

    A closed table holds only what ``open()`` does not rebuild -- its
    resource, its definition and its configured parameters -- and the check is
    the field NOBODY thought about: a new backend field, or a new one on the
    base class, arrives and is caught here on the day it is added, with
    ``_MAY_SURVIVE_CLOSE`` as the only escape and a written reason as its cost.

    Catching that field takes **two** questions, because a table acquires what
    it holds in two ways and either one alone is a hole big enough to drive the
    whole payload through:

    * what the open **established** -- the difference between the constructed
      table's attributes and the opened one's, by identity OR by
      :func:`_shape` -- must be released.  This is the question about handles
      and parsers, which are replaced wholesale, and since gain#360 about the
      helper object that is never replaced but filled: a plain object holding
      a dict, or an int retuned from the file, is the same object it was at
      construction, and only a by-value snapshot sees what happened to it.
      test_the_release_check_sees_a_field_filled_in_place is this question's
      own test, over a field shaped to slip an identity diff.
    * what the closed table still **holds** -- every attribute that is a
      container -- must be empty.  This is the question about payload, asked
      with no baseline at all: it catches what the snapshot never saw -- a
      backend that read the file in ``__init__`` -- and what a size cannot
      tell apart -- a non-empty container swapped for another of the same
      size -- which is what lets ``is_released`` compare shapes rather than
      values.

    And the table is **read** before it is closed, not merely opened -- twice
    over the same region.  The tabix line buffer and the read cascade's
    counters are populated by a fetch and by nothing before it, so an
    open-then-close test inspects them while they are still empty and finds
    them released whatever ``close()`` does or does not do.  The repeat is
    what reaches the state a second, nearby query establishes.

    This is also what makes the base class's own chromosome state -- the
    ``get_file_chromosomes`` memo, ``chrom_order`` and the maps
    ``_build_chrom_mapping`` builds -- everyone's problem rather than nobody's:
    it is established by ``open()`` on all four backends, so all four fail
    here if it survives a close.  The two ``-mapped`` fixtures are what make
    ``chrom_map``/``rev_chrom_map`` part of that: without a configured
    ``chrom_mapping`` both stay ``None`` from construction to close, and the
    policy holds for them vacuously.
    """
    score, region = build(tmp_path)
    table = score.table

    retained = _retained_after_close(table, region)

    assert not retained, (
        f"{type(table).__name__}.close() left {sorted(retained)} holding "
        f"what the open and the read took out of the file (sizes: "
        f"{ {name: size for name, size in retained.items() if size} }). "
        f"A closed table keeps only its resource, its definition and its "
        f"configured parameters -- release these in close(), or add them to "
        f"_MAY_SURVIVE_CLOSE with the reason they are exempt (gain#350)."
    )


def _retained_after_close(
    table: GenomicPositionTable, region: tuple[str, int, int],
) -> dict[str, int | None]:
    """Open, read twice, close; return what the closed table still holds.

    The release policy as a measurement: every field not named in
    ``_MAY_SURVIVE_CLOSE`` that the open or the read established and
    ``close()`` did not give up, mapped to how many things it holds (``None``
    for a field that is not a container).  Empty means the policy holds.
    """
    constructed = _Constructed(table)

    table.open()
    # READ, don't just open, and read TWICE: the buffers and counters below
    # exist only once a fetch has run through them, and some of them only
    # once a second, nearby query has been asked.
    assert list(table.get_records_in_region(*region)), (
        f"the fixture region yields no records from a "
        f"{type(table).__name__}: the fetch-path state this test exists to "
        f"inspect was never established")
    list(table.get_records_in_region(*region))

    established = constructed.established_in(vars(table))
    # guard against a vacuous pass: the base class's chromosome state is
    # established by every backend's open(), so it must be under test here
    assert {"chrom_order", "_file_chromosomes"} <= set(established), (
        f"{type(table).__name__}.open() no longer establishes the base "
        f"class's chromosome state; this test would be checking less than it "
        f"claims: {sorted(established)}")

    table.close()

    # the two questions: still holding anything, or established and not
    # given back -- ``_held`` is a positive size for the first and ``None``
    # for a non-container caught by the second
    return {
        name: _held(value)
        for name, value in vars(table).items()
        if name not in _MAY_SURVIVE_CLOSE
        and (_held(value)
             or (name in established
                 and not constructed.is_released(name, value)))
    }


def test_the_release_check_sees_a_field_filled_in_place(
    tmp_path: pathlib.Path,
) -> None:
    """The detector's own blind spot, closed: payload behind a plain object.

    A field created at construction and FILLED by ``open()`` -- never rebound
    -- is invisible to a diff of attribute identities, and a field with no
    ``__len__`` is invisible to a sweep of container sizes.  A plain object
    holding a dict is both at once, and it is how a closed table pinned a
    file's whole contig dict while the policy test stayed green (gain#360).
    Installed on the bigWig backend, whose ``chroms`` is the dict such a
    field would copy.
    """
    score, region = _build_bigwig(tmp_path)
    table = score.table
    # No backend declares the field, so it goes on by name.
    field = "_contig_index"
    setattr(table, field, SimpleNamespace())
    real_open = BigWigTable.open

    def open_and_pin_the_contigs(self: BigWigTable) -> BigWigTable:
        real_open(self)
        pinned = getattr(self, field)
        pinned.data = dict(self.chroms)
        return self

    with patch.object(BigWigTable, "open", open_and_pin_the_contigs):
        retained = _retained_after_close(table, region)

    assert "_contig_index" in retained, (
        f"a closed BigWigTable holds the file's contigs behind a field "
        f"open() filled in place, and the release check reports only "
        f"{sorted(retained)}")


def test_the_fetch_window_exemption_exempts_something_the_check_sees(
    tmp_path: pathlib.Path,
) -> None:
    """``_window``'s entry in ``_MAY_SURVIVE_CLOSE`` is load-bearing.

    The allow-list's cost is a written reason, and a reason is only paid for
    if the field would otherwise fail: an entry for a field the check cannot
    see is a decision nobody was asked to make, and an entry for a field that
    ``close()`` has since started releasing is stale.  So the live case of
    gain#360 is asked without its exemption -- the bigWig fetch window, a
    non-container retuned in place by the read and kept across the close on
    purpose -- and must be the one thing reported.
    """
    score, region = _build_bigwig(tmp_path)

    with patch.dict(_MAY_SURVIVE_CLOSE):
        del _MAY_SURVIVE_CLOSE["_window"]
        retained = _retained_after_close(score.table, region)

    assert retained == {"_window": None}, (
        f"without its _MAY_SURVIVE_CLOSE entry the bigWig fetch window "
        f"should be exactly what a closed table is reported holding; got "
        f"{retained}. If close() now resets it, drop the entry.")


def test_the_release_check_does_not_blame_the_resource_for_its_own_memo(
    tmp_path: pathlib.Path,
) -> None:
    """A by-value snapshot must not see the table's resource as payload.

    The resource is the first thing the policy says a closed table keeps,
    and :func:`_shape` reads one level into it -- where ``GenomicResource``
    keeps a lazily loaded manifest memo that the tabix and VCF ``open()``
    paths populate while resolving the index filename.  A fixture whose
    resource arrives with the memo empty (``build_genomic_resource`` without
    a manifest, or one that was ``invalidate()``d) would otherwise be told to
    "release" its own resource (gain#360 review).
    """
    score, region = _build_tabix(tmp_path)
    score.table.genomic_resource.invalidate()

    retained = _retained_after_close(score.table, region)

    assert not retained, (
        f"the release check reports {sorted(retained)} on a table whose "
        f"resource loaded its manifest during open(): the resource is the "
        f"table's, not the file's, and it is not the closed table's to release")


@pytest.mark.parametrize("tabix", [False, True], ids=["inmemory", "tabix"])
def test_a_closed_table_releases_the_header_it_read_off_the_file(
    *, tabix: bool, tmp_path: pathlib.Path,
) -> None:
    """Under ``header_mode: file`` the header is file content, and goes.

    Both tabular backends read their column names off the file in ``open()``
    and again on every reopen, so a closed table that keeps them holds file
    content for nothing.  Asked by MODE, beside the generic release test,
    so that it stays standing if ``header`` ever re-enters
    ``_MAY_SURVIVE_CLOSE`` -- the note there says why an entry by field name
    would exempt this case with it (gain#361).
    """
    score, _ = _build_tabular(tmp_path, tabix=tabix)
    table = score.table
    table.open()
    assert table.header is not None, "fixture: open() read no header"

    table.close()

    assert table.header is None, (
        f"{type(table).__name__}.close() kept the header it read off the "
        f"file: {table.header!r}")


@pytest.mark.parametrize("error", [
    pytest.param(ValueError("refused"), id="exception"),
    pytest.param(asyncio.CancelledError(), id="base-exception"),
])
@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_failed_open_releases_what_it_had_established(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    error: BaseException,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raise from ``open()``'s setup releases what the open established.

    The release policy's other half, asked of every backend at once.  Every
    file-backed ``open()`` acquires its handle first and then does the setup
    that can refuse the table; nothing above ``open()`` has been told the
    table is open when that setup raises, so no caller will ever ``close()``
    it -- the release is ``open()``'s own job
    (``GenomicPositionTable._releasing_on_raise``, gain#627).

    The raise is injected at ``_build_chrom_mapping``, which every backend
    calls after its acquire, and the fields the open had established by then
    are read at the moment of the raise -- that is what makes the pass
    non-vacuous: a backend that established nothing before raising would
    have nothing to leak, and this says so.  A ``CancelledError`` is the
    ``BaseException`` a dask-cancelled open arrives as; a guard that sees
    only ``Exception`` leaks on it.
    """
    score, _region = build(tmp_path)
    table = score.table
    constructed = _Constructed(table)
    at_raise: dict[str, object] = {}

    def raise_after_snapshot() -> None:
        at_raise.update(vars(table))
        raise error

    monkeypatch.setattr(table, "_build_chrom_mapping", raise_after_snapshot)

    with pytest.raises(type(error)) as raised:
        table.open()

    assert raised.value is error
    established = constructed.established_in(at_raise)
    assert established - {"_build_chrom_mapping"}, (
        f"{type(table).__name__}.open() established nothing before "
        f"_build_chrom_mapping; this test would be checking nothing")
    retained = sorted(
        name for name, value in vars(table).items()
        if name in established
        and not constructed.is_released(name, value)
        and name not in _MAY_SURVIVE_CLOSE
        and name != "_build_chrom_mapping"
    )
    assert not retained, (
        f"{type(table).__name__}.open() raised after establishing "
        f"{retained} and left them held: nothing above open() will close "
        f"a table it was never told is open, so open() must release what it "
        f"acquired before re-raising (gain#627).")


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_an_open_table_answers_its_contigs_out_of_chrom_order(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """``chrom_order`` is the contig list, on every backend, not beside it.

    The release policy above holds every backend to giving ``chrom_order`` up
    on close, and :meth:`GenomicPositionTable.close` documents what that buys:
    that ``get_chromosomes`` refuses once it is released.  That sentence is
    only true while ``chrom_order`` is what ``get_chromosomes`` reads -- a
    backend answering from a field of its own would satisfy the release test
    (it gives ``chrom_order`` up like everyone else) while making the
    documented consequence false, and would go on refusing, or not, for
    reasons of its own.

    That is not hypothetical: the tabix family did exactly this between
    gain#1173 and gain#1303, holding the projection in a private list while
    ``chrom_order`` was built by every open and read by nobody.

    Asserted as **identity**, not equality, and that is what gives this test
    teeth.  Equality holds vacuously across every fixture here: none of them
    configures a ``chrom_mapping: filename``, and without one the base class's
    list and the tabix projection agree elementwise -- so an equality version
    of this test passes against the pre-gain#1303 implementation, measured, and
    states nothing.  Identity fails against it, because a backend answering
    from a list of its own hands back a different object however equal.

    Identity is also the contracted behaviour rather than an implementation
    detail: the package ledger records that ``get_chromosomes()`` returns the
    STORED list and that callers must copy before mutating, which is precisely
    the promise that there is no defensive copy between the two.
    """
    score, _region = build(tmp_path)
    table = score.table

    table.open()
    try:
        contigs = table.get_chromosomes()

        assert contigs, (
            f"the {type(table).__name__} fixture opens onto no contigs at "
            f"all; this test would hold vacuously")
        assert contigs is table.chrom_order, (
            f"{type(table).__name__}.get_chromosomes() answers {contigs} out "
            f"of state of its own while chrom_order holds "
            f"{table.chrom_order}: the refusal documented on close() is not "
            f"the one this backend actually makes (gain#1303)")
    finally:
        table.close()


@pytest.mark.parametrize("build,_score_line", _MAPPED_BACKENDS)
def test_the_mapped_fixtures_really_build_a_chromosome_map(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """Keep the ``-mapped`` fixtures from decaying into ordinary ones.

    Everything the two tests above claim about ``chrom_map``/``rev_chrom_map``
    rests on these fixtures actually configuring a ``chrom_mapping``: a table
    with none never builds either map, and both tests then pass for those
    fields without checking anything at all.  That is exactly the hole the
    ``-mapped`` fixtures were added to close, and it would reopen silently --
    a builder rename, a dropped ``with_chrom_mapping`` -- so the premise is
    asserted rather than assumed.
    """
    score, region = build(tmp_path)
    table = score.table
    with table:
        assert table.chrom_map, "fixture builds no chromosome map"
        assert table.rev_chrom_map, "fixture builds no reverse chromosome map"
        # and the mapping is the one that MATTERS: reference space differs
        # from the file's, so a lost map cannot answer by accident
        assert table.unmap_chromosome(region[0]) != region[0]


def _read_region(
    score: GenomicScore, region: tuple[str, int, int],
) -> tuple[list[tuple], list]:
    """Read one region twice over: as records, and as score values.

    Only the five DECODED record slots are compared, not the payload: a
    payload is the backend's own object -- a ``pysam.TupleProxy``, a
    ``(VariantRecord, allele index)`` pair -- and two reads of the same file
    hand back two different such objects, which compare unequal (or, for the
    proxies, not at all).  What the payload MEANS is instead compared through
    ``fetch_region_segments_scores``, the read the score layer actually
    performs: it resolves each score value out of the payload, so identical
    values are
    identical payload reads.
    """
    chrom, pos_begin, pos_end = region
    records = [
        record[:PAYLOAD]
        for record in score.table.get_records_in_region(
            chrom, pos_begin, pos_end)
    ]
    values = list(score.fetch_region_segments_scores(
        chrom, pos_begin, pos_end, None))
    return records, values


def _read_then_close(
    score: GenomicScore, region: tuple[str, int, int],
) -> tuple[list[tuple], list]:
    """The first read of a reopen check: open, read, close, return the read.

    Guarded against a region that yields nothing, because a reopen compared
    against an empty read is a reopen compared against nothing.
    """
    score.open()
    before = _read_region(score, region)
    assert before[0], "the fixture region yields no records: nothing compared"
    score.close()
    return before


def _build_inmemory_configured_header(tmp_path: pathlib.Path) -> Backend:
    return _build_tabular(tmp_path, tabix=False, configured_header=True)


def _build_tabix_configured_header(tmp_path: pathlib.Path) -> Backend:
    return _build_tabular(tmp_path, tabix=True, configured_header=True)


# Under ``header_mode: list`` the header is configuration -- set at
# construction, never rebuilt by ``open()`` -- and a name-addressed score
# resolves against it on every ``open()``.  A close() that released it
# regardless of where it came from would leave the table reopenable and the
# score over it not: these two go red on the ValueError the score raises
# against a header-less table (gain#361).  Kept off _LIFETIME_BACKENDS,
# because the retained header would need a _MAY_SURVIVE_CLOSE entry -- see
# the note there.
_CONFIGURED_HEADER_BACKENDS = [
    pytest.param(
        _build_inmemory_configured_header, extract_column_value,
        id="inmemory-list"),
    pytest.param(
        _build_tabix_configured_header, extract_column_value,
        id="tabix-list"),
]


def _build_multi_contig_tabular(
    tmp_path: pathlib.Path, *, tabix: bool,
) -> Backend:
    """A mapped two-contig tabular score, with its region on the SECOND.

    Every other fixture here has one contig and one record, and against
    those a reopen that rebuilt only the first entry of the chromosome state
    is indistinguishable from a correct one: it reproduces the first read
    exactly (gain#360).  Two contigs, mapped -- so that the state a
    half-rebuild loses is the base class's own ``chrom_map`` -- and a region
    on the contig a half-rebuild would lose.
    """
    return _build_tabular(tmp_path, tabix=tabix, add_prefix="chr", contigs=2)


def _build_multi_contig_inmemory(tmp_path: pathlib.Path) -> Backend:
    return _build_multi_contig_tabular(tmp_path, tabix=False)


def _build_multi_contig_tabix(tmp_path: pathlib.Path) -> Backend:
    return _build_multi_contig_tabular(tmp_path, tabix=True)


def _build_multi_contig_bigwig(tmp_path: pathlib.Path) -> Backend:
    """A two-contig bigWig, region on the second: its contig dict, rebuilt."""
    return _a_bigwig_score(tmp_path, 2), ("chr2", 5, 5)


# Fixtures whose region lies BEYOND the first contig, so the reopen check
# can tell a whole rebuild of the chromosome state from a partial one.  The
# two mapped tabular ones put the base class's ``chrom_map`` under that
# question; the bigWig one puts its own ``chroms`` dict there, which is the
# contig state gain#350 was about.
_MULTI_CONTIG_BACKENDS = [
    pytest.param(
        _build_multi_contig_inmemory, extract_column_value,
        id="inmemory-mapped-multi"),
    pytest.param(
        _build_multi_contig_tabix, extract_column_value,
        id="tabix-mapped-multi"),
    pytest.param(
        _build_multi_contig_bigwig, extract_bigwig_value,
        id="bigwig-multi"),
]


@pytest.mark.parametrize("build,_score_line", _MULTI_CONTIG_BACKENDS)
def test_the_multi_contig_fixtures_read_beyond_the_first_contig(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The fixture guard: the region's contig is not the table's first.

    What makes the multi-contig fixtures worth having; a region on the first
    contig would be answered by a half-rebuilt chromosome state exactly as by
    a whole one.
    """
    score, region = build(tmp_path)
    with score.open():
        chromosomes = score.table.get_chromosomes()
        assert len(chromosomes) > 1, "fixture has one contig"
        assert region[0] in chromosomes[1:], (
            f"the fixture region is on {region[0]!r}, which is not beyond "
            f"the first of {chromosomes}")


@pytest.mark.parametrize("build,_score_line", [
    *_LIFETIME_BACKENDS, *_CONFIGURED_HEADER_BACKENDS,
    *_MULTI_CONTIG_BACKENDS,
])
def test_a_reopened_table_answers_exactly_as_before_it_was_closed(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """Releasing state on close() must cost a reopened table nothing.

    The other half of the release policy, and the half that makes it safe: a
    closed table is a table that has given up everything it read, so the only
    thing standing between it and being *wrong* on reopen is that ``open()``
    rebuilds all of it.  Asked as open -> read -> close -> open -> read on
    every backend, comparing the two reads, because the failure this guards
    against is silent -- a field released but not rebuilt does not raise, it
    answers with less (an empty contig list yields no records at all, a
    half-rebuilt chromosome map drops the records of the contigs it lost).

    That last failure is only reachable on the ``_MULTI_CONTIG_BACKENDS``
    fixtures -- on one contig, a map rebuilt down to its first entry is the
    whole map -- and
    test_a_reopen_that_rebuilds_only_the_first_contig_is_caught shows it
    reached.
    """
    score, region = build(tmp_path)
    before = _read_then_close(score, region)

    score.open()
    after = _read_region(score, region)
    score.close()

    assert after == before, (
        f"{type(score.table).__name__} answered differently after a close/"
        f"reopen cycle: {after} != {before}. open() must rebuild everything "
        f"close() releases (gain#350).")


@pytest.mark.parametrize("build,_score_line", _MULTI_CONTIG_BACKENDS)
def test_a_reopen_that_rebuilds_only_the_first_contig_is_caught(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The reopen check's own test: a half-rebuilt chromosome map fails it.

    The failure the reopen check's docstring claims to catch, made to happen:
    after the close, ``get_file_chromosomes`` -- the seam every backend's
    ``_build_chrom_mapping`` derives ``chrom_order`` and the maps from -- is
    made to answer with the first contig only, so the reopen rebuilds a
    one-entry map, and the second read, on the second contig, must not
    reproduce the first.  On the single-contig fixtures it would (gain#360).

    Today the second read does not answer with less, it REFUSES: every
    backend raises ``ValueError`` on a contig its rebuilt chromosome state
    does not know -- the tabular ones from the table, the bigWig one from the
    score layer's contig guard above a table whose own ``chroms`` still knows
    it.  The reopen check fails either way, and which of the two it is
    belongs to the unknown-contig contract, not here -- so a refusal is
    recorded as "not the same answer" rather than pinned, and any other
    exception propagates.
    """
    score, region = build(tmp_path)
    table = score.table
    before = _read_then_close(score, region)

    real_get_file_chromosomes = type(table).get_file_chromosomes

    def only_the_first_contig(self: GenomicPositionTable) -> list[str]:
        file_chromosomes: list[str] = real_get_file_chromosomes(self)
        return file_chromosomes[:1]

    with patch.object(
            type(table), "get_file_chromosomes", only_the_first_contig):
        score.open()
        try:
            after: object = _read_region(score, region)
        except ValueError as refused:
            after = refused
        finally:
            score.close()

    assert after != before, (
        f"{type(table).__name__} reopened over a one-contig chromosome map "
        f"and answered a region on the second contig exactly as before: "
        f"{after}. The multi-contig fixture is not reaching beyond the first "
        f"contig, so the reopen check cannot fail the way it claims to.")


def _a_mapped_vcf_table(tmp_path: pathlib.Path) -> GenomicPositionTable:
    """A ``vcf_info`` table whose file contig ``chr1`` maps to ``1``.

    The mapping is what makes the answer *checkable*: without one, the file's
    contigs and the reference-space names a caller is handed are the same
    strings, and a table answering from the file rather than from the mapping it
    no longer has looks identical to one answering correctly.
    """
    setup_directories(tmp_path, {"genomic_resource.yaml": textwrap.dedent("""
        tabix_table:
            filename: data.vcf.gz
            format: vcf_info
            chrom_mapping:
                del_prefix: chr
    """)})
    setup_vcf(tmp_path / "data.vcf.gz", textwrap.dedent("""
##fileformat=VCFv4.1
##INFO=<ID=A,Number=1,Type=Integer,Description="Score A">
##contig=<ID=chr1>
#CHROM POS ID REF ALT QUAL FILTER INFO
chr1   5   .  A   T   .    .      A=1
    """))
    res = build_filesystem_test_resource(tmp_path)
    assert res.config is not None
    return build_genomic_position_table(res, res.config["tabix_table"])


def test_a_closed_vcf_table_does_not_answer_its_contigs_from_the_file(
    tmp_path: pathlib.Path,
) -> None:
    """Releasing the chromosome state must not make a closed VCF table LIE.

    Reads through the OPEN table first and then closes, so what is asked about
    is a table that HAS answered and then gave its answer up -- the state a
    table closed without ever being read never reaches.  A closed VCF table
    refuses, exactly as its three siblings do (gain#350).

    **What this protected, and where that moved.**  It used to reach the VCF
    ``_load_file_chromosomes`` guard: ``get_chromosomes()`` went through the
    ``get_file_chromosomes`` memo, and the VCF backend is the one
    implementation that opens the resource's ``.vcf.gz`` *itself* and so could
    still produce an answer after a close -- an answer with no chromosome map
    left to map it through, giving ``['chr1']`` where an open table says
    ``['1']``.  Since gain#1303 ``get_chromosomes()`` reads ``chrom_order`` and
    refuses off that, so this no longer reaches that guard and cannot be what
    keeps it honest.  Verified: deleting the guard leaves this test passing.

    The guard itself is still covered, by
    ``test_a_never_opened_vcf_table_does_not_answer_its_contigs_either`` and
    ``test_a_closed_table_refuses_its_file_chromosomes[vcf]``, both of which
    ask ``get_file_chromosomes()`` directly.  What is left here is the
    narrower claim in the name, and it is worth keeping because no other test
    asks a *closed* VCF table -- as opposed to a never-opened one -- for its
    contigs.
    """
    table = _a_mapped_vcf_table(tmp_path)

    table.open()
    assert table.get_chromosomes() == ["1"]
    table.close()

    with pytest.raises(ValueError, match="not open"):
        table.get_chromosomes()


def test_a_never_opened_vcf_table_does_not_answer_its_contigs_either(
    tmp_path: pathlib.Path,
) -> None:
    """The other state that has no handle, and the same refusal.

    ``VCFGenomicPositionTable._load_file_chromosomes`` guards
    ``self.pysam_file``, which is ``None`` both AFTER a close and BEFORE the
    first open -- so refusing covers the never-opened table too.  That is a
    change from when this backend re-opened the resource itself and was the one
    implementation able to answer its contigs with no open table at all, and
    only the after-close half of it was pinned (gain#350, gain#358).

    Worth a test of its own because the two states reach the guard by different
    routes: a closed table has been through ``close()``, which released the
    chromosome map the answer would have been mapped through, while a
    never-opened one never built one -- and a guard written against the
    released state alone (an emptied map, an emptied memo) would let this one
    past and hand back the FILE's contigs where an open table hands back
    reference-space names.
    """
    table = _a_mapped_vcf_table(tmp_path)

    with pytest.raises(ValueError, match="vcf table not open"):
        table.get_file_chromosomes()


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_closed_table_refuses_its_file_chromosomes(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """One answer to a closed ``get_file_chromosomes()``, from every backend.

    What a closed table does when read is the contract gain#358 settles: it
    **refuses** the reads that depend on what ``open()`` took out of the file,
    and the file's own contigs are the first of them.  Three backends already
    refused, each guarding the handle ``open()`` establishes and ``close()``
    drops.  The in-memory one instead handed back the scanned-contigs list that
    its ``close()`` empties -- ``[]``, which
    :meth:`GenomicPositionTable.get_file_chromosomes` then memoised as the
    answer for the rest of the table's life, and which a caller cannot tell
    from an open table over a file with no records.

    Asked of every backend at once so that a future one cannot quietly
    diverge, and asked of the memoising **public** method rather than the
    ``_load_file_chromosomes`` hook behind it, because that is the read a
    caller performs -- and caching the wrong answer is half of what made the
    in-memory divergence hard to see.
    """
    score, _region = build(tmp_path)
    table = score.table

    table.open()
    assert table.get_file_chromosomes(), (
        f"the fixture yields no file contigs from a {type(table).__name__}: "
        f"a closed table refusing them would prove nothing")
    table.close()

    with pytest.raises(ValueError, match="not open"):
        table.get_file_chromosomes()


def _a_header_only_inmemory_table(
    tmp_path: pathlib.Path,
) -> GenomicPositionTable:
    """An in-memory table over a file with a header and no data rows."""
    builder = (
        a_position_score()
        .with_score("s_float", "float")
        .with_data("chrom  pos_begin  s_float\n")
    )
    repo = a_grr().with_resource("pos", builder).build_repo(tmp_path)
    return PositionScore(repo.get_resource("pos")).table


def test_an_open_inmemory_table_with_no_data_rows_answers_no_contigs(
    tmp_path: pathlib.Path,
) -> None:
    """An empty contig list is an ANSWER, and only a closed table refuses.

    The trap in the test above's fix, stated as its own case.  The in-memory
    backend's contigs are scanned off the data rows, so a file with a header
    and nothing under it legitimately has none -- and a guard written as "the
    scanned list is empty" would refuse this open table, which is a live read
    path (a resource repaired before its data is written, a chrom_mapping that
    covers no file contig).  Emptiness describes two states at once; the open
    handle describes exactly one, which is why it is what
    ``_load_file_chromosomes`` keys on (gain#358).
    """
    table = _a_header_only_inmemory_table(tmp_path)

    with table:
        assert table.get_file_chromosomes() == []
        assert table.get_chromosomes() == []


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_closed_table_refuses_a_chromosome_length(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The same refusal, said the same way, for a contig's length.

    ``get_chromosome_length`` is the other read every backend implements over
    file-derived state, and the one whose diagnostics are built out of it: each
    implementation answers an unknown contig by naming the contigs the table
    does have, which is itself a read a closed table refuses.  So a closed
    table must be turned away by the *first* guard, before any of that -- and
    with a ``ValueError`` naming the resource, as
    :meth:`GenomicPositionTable.close` states and the sibling
    ``get_file_chromosomes`` test above pins for the other read.

    bigWig is why this is parametrised rather than written once: it guarded
    with a bare ``assert`` where its siblings raise, so a closed
    ``get_chromosome_length`` gave a message-less ``AssertionError`` -- and,
    under ``python -O`` which strips the assert, fell through into the
    contig-naming branch and raised out of the middle of it (gain#358).
    """
    score, region = build(tmp_path)
    chrom = region[0]
    table = score.table

    table.open()
    assert table.get_chromosome_length(chrom) > 0, (
        f"the fixture yields no length for {chrom} from a "
        f"{type(table).__name__}: a closed table refusing it would prove "
        f"nothing")
    table.close()

    with pytest.raises(ValueError, match="not open"):
        table.get_chromosome_length(chrom)


@pytest.mark.parametrize("build,_score_line", _LIFETIME_BACKENDS)
def test_a_closed_table_refuses_to_find_a_chromosome_length(
    build: Callable[[pathlib.Path], Backend],
    _score_line: object,
    tmp_path: pathlib.Path,
) -> None:
    """The tri-state hook refuses a closed table too, on every backend.

    The stakes are higher here than for the raising wrapper above, which is why
    this is pinned separately rather than left to follow from it.  The hook's
    other answers include ``ContigExtent.EMPTY`` -- "this contig holds no
    records" -- and that is NOT an error: a caller acts on it by skipping the
    contig and moving on.  So a backend that let a closed table fall through to
    its no-records branch would report every contig of a table nobody opened as
    empty, and a whole-genome statistics run would skip the entire genome and
    then record a fresh ``stats_hash`` claiming it had scanned it.

    A refusal is the only answer that cannot be mistaken for data.
    """
    score, region = build(tmp_path)
    chrom = region[0]
    table = score.table

    table.open()
    found = table.find_chromosome_length(chrom)
    assert not isinstance(found, ContigExtent), (
        f"the fixture yields no length for {chrom} from a "
        f"{type(table).__name__}: a closed table refusing it would prove "
        f"nothing")
    table.close()

    with pytest.raises(ValueError, match="not open"):
        table.find_chromosome_length(chrom)


def _an_inmemory_score(
    tmp_path: pathlib.Path, n_records: int,
) -> PositionScore:
    """Build an in-memory position score over ``n_records`` rows."""
    rows = "\n".join(
        f"1  {pos}  0.5" for pos in range(1, 10 * n_records + 1, 10))
    builder = (
        a_position_score()
        .with_score("s_float", "float")
        .with_data(f"chrom  pos_begin  s_float\n{rows}")
    )
    repo = a_grr().with_resource("pos", builder).build_repo(tmp_path)
    return PositionScore(repo.get_resource("pos"))


@pytest.mark.parametrize("n_records", [10, 2000])
def test_a_closed_inmemory_table_retains_no_records(
    n_records: int,
    tmp_path: pathlib.Path,
) -> None:
    """What a closed in-memory table costs must not scale with its file.

    The in-memory backend loads the WHOLE file into ``records_by_chr``, so
    until it releases them a closed table costs one live record tuple per row
    of the file -- and that is not merely untidy, because a closed score is
    not necessarily a dropped one.  A holder that keeps a score past a close
    would pin every record of its file for as long as it lives.

    Parametrised over two file sizes two orders of magnitude apart, and
    asserting the same number for both, because the claim is about the
    *shape* of the retention (constant, not proportional) rather than about
    any one file.  ``open()`` rebuilds ``records_by_chr`` from the raw file
    regardless, so the retained copy was never read.
    """
    score = _an_inmemory_score(tmp_path, n_records)
    with score.open():
        assert len(list(score.table.get_all_records())) == n_records
    table = cast(InmemoryGenomicPositionTable, score.table)

    retained = sum(len(recs) for recs in table.records_by_chr.values())
    assert retained == 0, (
        f"a closed in-memory table still holds {retained} of its "
        f"{n_records} records; open() rebuilds them from the file, so the "
        f"retention buys nothing and a cached closed score pins the whole "
        f"file (gain#350)")


def test_an_inmemory_scan_in_flight_when_close_lands_raises(
    tmp_path: pathlib.Path,
) -> None:
    """A full scan straddling close() must fail loudly, not come back short.

    The same hazard the bigWig fetch loop guards against, arriving at the
    in-memory backend by the same route: ``close()`` now empties
    ``records_by_chr``, and ``get_all_records`` re-reads that dict once per
    contig -- *after* ``get_chromosomes()`` has been evaluated into the
    for-loop's own list, which the release cannot reach.  So a scan interrupted
    by a close resumes over a contig list it still has and a record store that
    is now empty, and runs to a clean end: a shorter result set that is
    indistinguishable from a complete one at the call site.

    Consuming a scan lazily outside the block that opened the table is easy to
    write by accident -- ``gen = score.fetch_region_segments_scores(
        ...)`` inside a
    ``with``, ``list(gen)`` after it -- and the in-memory backend is the one
    that can answer such a read at all, having the records in hand rather
    than a closed file handle.  For an annotation read a silently truncated
    scan is wrong data rather than an error.
    """
    builder = (
        a_position_score()
        .with_score("s_float", "float")
        .with_data("""
            chrom  pos_begin  s_float
            1      10         0.5
            1      20         0.5
            2      10         0.5
            2      20         0.5
        """)
    )
    repo = a_grr().with_resource("pos", builder).build_repo(tmp_path)
    table = PositionScore(repo.get_resource("pos")).table

    table.open()
    assert len(list(table.get_all_records())) == 4

    records = table.get_all_records()
    # consume contig 1 entirely, so the scan is suspended between contigs --
    # exactly where the next records_by_chr lookup happens
    assert [next(records)[POS_BEGIN], next(records)[POS_BEGIN]] == [10, 20]

    table.close()

    with pytest.raises(AssertionError, match="in flight"):
        list(records)


def _a_bigwig_score(
    tmp_path: pathlib.Path, n_contigs: int,
) -> PositionScore:
    """Build a bigWig position score over ``n_contigs`` contigs.

    One interval per contig, each with its own value, so that a read
    misdirected to another contig answers with a different number.
    """
    contigs = [f"chr{i}" for i in range(1, n_contigs + 1)]
    builder = (
        a_bigwig_score()
        .with_score("score", "float")
        .with_data("\n".join(
            f"{chrom}  0  10  {0.5 / i}"
            for i, chrom in enumerate(contigs, start=1)))
        .with_chrom_lens(dict.fromkeys(contigs, 1000))
    )
    repo = a_grr().with_resource("bw", builder).build_repo(tmp_path)
    return PositionScore(repo.get_resource("bw"))


@pytest.mark.parametrize("n_contigs", [1, 200])
def test_a_closed_bigwig_table_retains_no_contigs(
    n_contigs: int,
    tmp_path: pathlib.Path,
) -> None:
    """What a closed bigWig table costs must not scale with its file either.

    ``BigWigTable.chroms`` is the file's whole contig dictionary -- one entry
    per contig, which on a real hg38 track is ~600 of them, and on an
    assembly with unplaced scaffolds a good deal more.  ``open()`` reads it
    back off the handle unconditionally, so a closed table that keeps it is
    holding a copy nothing will ever read.

    Parametrised over two contig counts for the same reason as the in-memory
    test above: the claim is that the retention is constant rather than
    proportional to the file, which one file size cannot state.
    """
    score = _a_bigwig_score(tmp_path, n_contigs)
    with score.open():
        assert len(score.table.get_chromosomes()) == n_contigs
    table = cast(BigWigTable, score.table)

    assert len(table.chroms) == 0, (
        f"a closed bigWig table still holds {len(table.chroms)} contigs; "
        f"open() reads the contig dict off the handle every time, and every "
        f"reader of it is already behind an `assert self._bw_file is not "
        f"None` (gain#350)")


def test_a_bigwig_fetch_in_flight_when_close_lands_raises(
    tmp_path: pathlib.Path,
) -> None:
    """A fetch straddling close() must fail loudly, not come back short.

    Consuming a fetch lazily outside the block that opened the table is easy
    to write by accident -- ``gen = score.fetch_region_segments_scores(
        ...)`` inside a
    ``with``, ``list(gen)`` after it.  Whatever the fetch does then, it must
    not be *silently* short: a truncated score list is indistinguishable from
    a complete one at the call site, and for an annotation read that is wrong
    data rather than an error.

    The handle is what says the table is still usable, and the fetch checks it
    once per chunk rather than once on entry -- a close landing between two
    chunks is exactly what a lazily-consumed fetch produces.  The rule
    outlived the buffered strategy this was originally written against
    (gain#345): there is no retained state to resume from any more, but a
    generator mid-walk still has to notice.
    """
    chrom_lens = {"chr1": 100_000}
    data = "\n".join(
        f"chr1  {i * 10}  {i * 10 + 10}  0.5" for i in range(5_000))
    builder = (
        a_bigwig_score()
        .with_score("score", "float")
        .with_data(data)
        .with_chrom_lens(chrom_lens)
        # A small records-per-call budget, so the region below spans MANY
        # chunks.  A walk that fits in one chunk has already read everything
        # it will yield by the time close() lands, and finishing it is
        # correct -- the guard is about chunks still to fetch.
        .with_fetch_size(50)
    )
    repo = a_grr().with_resource("bw", builder).build_repo(tmp_path)
    table = PositionScore(repo.get_resource("bw")).table

    table.open()
    # Interrupt the walk PART WAY: pulling a single record leaves the
    # generator suspended with chunks still to fetch.
    records = table.get_records_in_region("chr1", 21, 50_000)
    next(records)

    table.close()

    with pytest.raises(AssertionError, match="in flight"):
        list(records)


def test_a_reopened_bigwig_table_reads_the_current_file(
    tmp_path: pathlib.Path,
) -> None:
    """A reopened table answers from the file it has now, not the one it had.

    ``BigWigTable`` used to buffer fetched intervals and key that buffer by
    **region**, not by file or by open handle -- and a buffer hit never fell
    through to the file, so a table reopened over changed data answered from
    the old data, silently (gain#345).  ``open()`` discarding the buffer was
    the fix; removing the buffer outright is what makes the bug unreachable.

    Kept as a regression test rather than deleted with the buffer: it states
    the property directly, in terms no implementation detail owns, so it
    still fails if caching is ever reintroduced without an invalidation rule.
    Driven against the **table** and reopening WITHOUT an intervening
    ``close()``, which is what makes it a test of ``open()``.
    """
    chrom_lens = {"chr1": 1000}
    builder = (
        a_bigwig_score()
        .with_score("score", "float")
        .with_data("chr1  0  100  0.11")
        .with_chrom_lens(chrom_lens)
    )
    repo = a_grr().with_resource("bw", builder).build_repo(tmp_path)
    table = PositionScore(repo.get_resource("bw")).table

    def values_at(begin: int, end: int) -> list[float]:
        return [
            rec[PAYLOAD]
            for rec in table.get_records_in_region("chr1", begin, end)
        ]

    table.open()
    assert values_at(5, 10) == [pytest.approx(0.11)]
    assert values_at(20, 30) == [pytest.approx(0.11)]

    # same table object, different data underneath, and NO close()
    setup_bigwig(next(tmp_path.rglob("*.bw")), "chr1  0  100  0.99",
                 chrom_lens)

    table.open()
    after = values_at(20, 30)
    table.close()

    assert after == [pytest.approx(0.99)], (
        f"reopened table served {after} -- the previous open's intervals, "
        f"not the current file (gain#345)."
    )


def test_a_reopened_tabix_table_does_not_answer_from_the_old_buffer(
    tmp_path: pathlib.Path,
) -> None:
    """open() must not serve the previous open's buffered lines.

    The tabix twin of the bigWig test above, and the same silent failure: the
    #346 bug, never given to this backend.  ``TabixGenomicPositionTable``
    buffers the lines it reads and keys that buffer -- through ``_last_call``,
    the read cascade's own cursor -- by **region**, not by open handle.  A
    buffer hit never falls through to the file, so a table reopened over changed
    data answered any query landing in the retained span from the OLD data,
    with no error to attach a report to.

    Driven against the **table**, reopening WITHOUT an intervening ``close()``,
    which is what makes this a test of ``open()``.  Routed through
    ``GenomicScore`` it would prove nothing: ``score.open()`` early-returns on
    an already-open score, so the only second open reachable through it is the
    ``with`` block's ``close()`` -- and ``close()`` clears the buffer too.  That
    variant passes with the ``open()`` discard removed, which is exactly why it
    is not the test written here.
    """
    builder = (
        a_position_score()
        .with_score("s_float", "float")
        .with_data("""
            chrom  pos_begin  pos_end  s_float
            1      1          100      0.11
        """)
        .with_tabix()
    )
    repo = a_grr().with_resource("pos", builder).build_repo(tmp_path)
    table = cast(
        TabixGenomicPositionTable,
        PositionScore(repo.get_resource("pos")).table)

    def values_at(begin: int, end: int) -> list[float]:
        # the payload is the raw tabix row; s_float is its 4th column, after
        # chrom then pos_begin then pos_end -- so payload index 3
        return [
            float(rec[PAYLOAD][3])
            for rec in table.get_records_in_region("1", begin, end)
        ]

    table.open()
    # A single buffered fetch warms both the buffer and _last_call: unlike
    # bigWig, tabix buffers on the FIRST query (the range is under
    # BUFFER_MAXSIZE), so no second, nearby query is needed to reach the buffer.
    assert values_at(20, 30) == [pytest.approx(0.11)]
    assert table.buffer, "buffer not warm: the test would prove nothing"

    # same table object, different data underneath, and NO close()
    tabix_path = next(tmp_path.rglob("data.txt.gz"))
    setup_tabix(
        tabix_path,
        "#chrom  pos_begin  pos_end  s_float\n1  1  100  0.99",
        seq_col=0, start_col=1, end_col=2, force=True)

    table.open()
    after = values_at(20, 30)
    table.close()

    assert after == [pytest.approx(0.99)], (
        f"reopened table served {after} -- the previous open's buffered "
        f"lines, not the current file (#346)."
    )


def test_a_tabix_close_that_fails_partway_leaves_it_open_not_unmapped(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A close() that raises mid-teardown must leave it open, not unmapped.

    ``TabixGenomicPositionTable.close()`` does two things whose order matters:
    it releases the base class's chromosome state (``super().close()``) and it
    closes the pysam handle.  Release that state first and let the handle close
    then raise, and the table is left with a LIVE handle and no map -- open by
    every check a caller can make, yet no longer able to answer its contigs in
    reference space (gain#358).  Ordered handle-first, a partial failure
    instead leaves the table "still open": the map is intact and
    ``get_chromosomes()`` still answers in reference space.

    Forced by making the line-iterator close raise -- the step that in the old
    ordering sat between ``super().close()`` and the handle close, i.e. inside
    the very window the reorder closes.  The fixture maps file contig ``1`` to
    ``chr1``, so a table answering from the file (map gone) says ``['1']`` where
    a still-mapped one says ``['chr1']``.
    """
    score, region = _build_mapped_tabix(tmp_path)
    table = cast(TabixGenomicPositionTable, score.table)
    table.open()
    # read so a fetch cursor exists, then answer contigs off the open table
    list(table.get_records_in_region(*region))
    assert table.get_chromosomes() == ["chr1"]

    class _RaisingCloser:
        def close(self) -> None:
            raise OSError("teardown boom")

    monkeypatch.setattr(table, "line_iterator", _RaisingCloser())

    with pytest.raises(OSError, match="teardown boom"):
        table.close()

    # The map itself, asked FOR ITSELF.  The behavioural assertion below states
    # the same invariant, but only ever indirectly: it goes through whatever
    # get_chromosomes() happens to read, and what that is has changed twice --
    # a private memo in front of the map (gain#1173), then chrom_order itself
    # (gain#1303).  Under the buggy ordering it now fails by RAISING rather
    # than by answering the file's own contig names, since super().close()
    # releases chrom_order along with the map.  Both are failures and either
    # would do, but neither says which piece of state went missing.  This one
    # does, and it holds whatever sits in front of it.
    assert table.rev_chrom_map is not None, (
        "a close() that raised mid-teardown released the chromosome map while "
        "the pysam handle was still live (gain#358)")

    # still open, not open-but-unmapped: the chromosome map survived the failed
    # teardown, so the contigs are reference-space names, not the file's own
    assert table.get_chromosomes() == ["chr1"], (
        "a close() that raised mid-teardown released the chromosome map while "
        "the pysam handle was still live -- get_chromosomes() then answers "
        "from the file's contigs (gain#358)")
