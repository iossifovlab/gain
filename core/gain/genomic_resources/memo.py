"""Process-wide memos of objects built from a resource or a local file.

Gene models, gene scores, gene set collections and liftover chains are
expensive to build and are shared by every caller in a process. Each
factory keeps one memo; a resource-built object is keyed on
``GenomicResource.get_memo_key()``, a file-built one on the file name and
``config_memo_key()`` of the synthetic config it builds.

The memos of gene scores and gene set collections are a ``Memo``, which
keeps each object for the life of the process. The memo of liftover chains
and the two memos of gene models are a ``WeakMemo``: these objects take
hundreds of MiB each, so a ``WeakMemo`` keeps one only while the program
holds it. The rule, the reasons, and the two resource-keyed caches that
deliberately do not follow it are recorded in ADR 0036 (``docs/adr/``).
"""
from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping, MutableMapping
from contextlib import suppress
from operator import itemgetter
from threading import Lock
from typing import Any
from weakref import WeakValueDictionary


def _canonical_config(value: Any) -> Any:
    """Return ``value`` with the order it was written in taken out.

    A mapping becomes a tuple of pairs sorted by key, so two configs
    differing only in the order their keys were written canonicalise
    alike; a sequence keeps its order. Keys are stringified first, a bare
    number being a legal yaml key that cannot be sorted against a string
    one, and the sort looks at the key alone, so values of unrelated
    types are never compared. Leaves are returned untouched: the caller
    ``repr``\\ s the result, so a value with no JSON spelling -- a bare
    date -- needs no handling of its own.

    The result is not injective. Two keys that differ only until they are
    stringified collapse together, as do a mapping and a sequence of
    pairs that canonicalise alike; neither is reachable from a parsed
    ``genomic_resource.yaml``. A config holding itself recurses until the
    stack runs out.
    """
    if isinstance(value, Mapping):
        return tuple(sorted(
            ((str(key), _canonical_config(val)) for key, val in value.items()),
            key=itemgetter(0)))
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_config(val) for val in value)
    return value


def config_memo_key(config: Any) -> str:
    """Return the memo-key spelling of a resource config.

    Two configs differing only in the order their keys were written get
    the same key. Any value a parsed yaml can hold is accepted, including
    a bare date and a number used as a key beside string ones.
    """
    return repr(_canonical_config(config))


class Memo[K: Hashable, V]:
    """A thread-safe memo from a key to a built object.

    ``get_or_build`` returns the object stored under a key, building and
    storing it first on a miss. The build runs under the memo's lock, so
    two callers racing on one key build it once and both receive the very
    same object; a builder must therefore not call back into the same
    memo. The memo never evicts on its own: objects are held by strong
    reference until ``clear`` drops them all, or ``discard`` drops the
    ones whose key a predicate accepts. ``WeakMemo`` is the variant that
    holds its objects by weak reference.
    """

    def __init__(self) -> None:
        self._built: MutableMapping[K, V] = {}
        self._lock = Lock()

    def _keys(self) -> list[K]:
        return list(self._built)

    def get_or_build(self, key: K, build: Callable[[], V]) -> V:
        """Return the object memoised under ``key``, building it if absent.

        A builder that raises leaves nothing stored under ``key``.
        """
        with self._lock:
            # One lookup, not a test and then a lookup: an entry of a
            # WeakMemo can go between the two.
            with suppress(KeyError):
                return self._built[key]
            built = build()
            self._built[key] = built
            return built

    def clear(self) -> None:
        """Drop every memoised object."""
        with self._lock:
            self._built.clear()

    def discard(self, doomed: Callable[[K], bool]) -> int:
        """Drop every memoised object whose key ``doomed`` accepts.

        Returns
        -------
        int
            The number of objects dropped.
        """
        with self._lock:
            dropped = 0
            for key in [key for key in self._keys() if doomed(key)]:
                # The entry of a WeakMemo can go after its key was listed.
                with suppress(KeyError):
                    del self._built[key]
                    dropped += 1
            return dropped

    def __len__(self) -> int:
        return len(self._built)


class WeakMemo[K: Hashable, V](Memo[K, V]):
    """A ``Memo`` that keeps an object only while the program holds it.

    The memo holds its objects by weak reference. While any caller holds
    an object, each ``get_or_build`` of its key returns that same object.
    The entry goes when the last reference outside the memo goes, and the
    next ``get_or_build`` builds the object again. ``V`` must support weak
    references.

    The removal of a dead entry does not take the memo's lock. An object
    can die on the thread that holds the lock, for example inside a
    builder, and the lock is not reentrant.
    """

    def __init__(self) -> None:
        super().__init__()
        self._built: WeakValueDictionary[K, V] = WeakValueDictionary()

    def _keys(self) -> list[K]:
        # ``valuerefs`` copies the entries in one step. An iteration over
        # the keys can raise when an object dies on another thread.
        return [ref.key for ref in self._built.valuerefs()]
