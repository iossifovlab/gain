# pylint: disable=C0114,C0116
"""The process-wide memo of objects built from a resource or a file.

``config_memo_key`` is the one spelling of "config -> memo key": both
``GenomicResource.get_memo_key()`` and the two ``build_*_from_file``
factories use it (gain#938). ``Memo`` owns the check -> build -> store
sequence for all six memos, and makes a call wait only for a build of its
own key (gain#2832). ``WeakMemo`` is the variant that lets go of an object
with its last user (gain#2655).
"""
import contextlib
import datetime
import gc
import threading
import time
import weakref
from collections.abc import Callable, Hashable, Iterator

import pytest
from gain.genomic_resources.memo import Memo, WeakMemo, config_memo_key


class Built:
    """An object that a weak reference can point at."""


class Key:
    """A memo key that a weak reference can point at."""


class CollidingKey:
    """A memo key that counts its comparisons with other keys.

    All the keys have one hash, so a mapping that holds one of them
    compares it with each other key that a caller looks up.
    """

    comparisons = 0

    def __hash__(self) -> int:
        return 0

    def __eq__(self, other: object) -> bool:
        CollidingKey.comparisons += 1
        return self is other


def test_config_memo_key_accepts_a_config_json_cannot_spell() -> None:
    """A bare date and an int key next to a str key still give a key.

    ``json.dumps(config, sort_keys=True)`` raises on both: a date has no
    JSON spelling, and an int key cannot be sorted against a str one.
    The shared idiom has to be the robust one, and must still tell two
    such configs apart.
    """
    early = config_memo_key(
        {"released": datetime.date(2026, 8, 26), 1: "one"})
    late = config_memo_key(
        {"released": datetime.date(2026, 8, 27), 1: "one"})

    assert isinstance(early, str)
    assert early != late


def test_config_memo_key_ignores_the_order_keys_were_written_in() -> None:
    one_way = config_memo_key({"type": "basic", "meta": {"a": 1, "b": 2}})
    other_way = config_memo_key({"meta": {"b": 2, "a": 1}, "type": "basic"})

    assert one_way == other_way


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_two_threads_racing_on_one_key_build_once(
    memo_type: type[Memo],
) -> None:
    """A caller waits for a running build of its own key.

    The first build does not return until the second thread is calling
    into the memo, and then lingers a little; if the second caller did
    not wait, it would start a build of its own meanwhile.
    """
    memo: Memo[str, Built] = memo_type()
    builds: list[Built] = []
    first_build_started = threading.Event()
    second_caller_entering = threading.Event()

    def build() -> Built:
        built = Built()
        builds.append(built)
        first_build_started.set()
        second_caller_entering.wait(timeout=5.0)
        time.sleep(0.2)
        return built

    results: list[Built] = []

    def first_call() -> None:
        results.append(memo.get_or_build("key", build))

    def second_call() -> None:
        second_caller_entering.set()
        results.append(memo.get_or_build("key", build))

    first = threading.Thread(target=first_call, daemon=True)
    second = threading.Thread(target=second_call, daemon=True)
    first.start()
    assert first_build_started.wait(timeout=5.0)
    second.start()
    first.join(timeout=5.0)
    second.join(timeout=5.0)

    assert len(builds) == 1
    assert len(results) == 2
    assert results[0] is results[1] is builds[0]


@contextlib.contextmanager
def open_build(memo: Memo[str, Built], key: str) -> Iterator[None]:
    """Hold a build of ``key`` open on another thread for the block."""
    started = threading.Event()
    release = threading.Event()

    def build() -> Built:
        started.set()
        release.wait(timeout=10.0)
        return Built()

    builder = threading.Thread(
        target=memo.get_or_build, args=(key, build), daemon=True)
    builder.start()
    try:
        assert started.wait(timeout=5.0)
        yield
        assert builder.is_alive(), "the build ended inside the block"
    finally:
        release.set()
        builder.join(timeout=5.0)


def get_on_a_thread(
    memo: Memo[str, Built], key: str, build: Callable[[], Built],
) -> list[Built]:
    """Return the object of ``key``, or nothing when the call waits."""
    results: list[Built] = []
    caller = threading.Thread(
        target=lambda: results.append(memo.get_or_build(key, build)),
        daemon=True)
    caller.start()
    caller.join(timeout=2.0)
    return list(results)


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_stored_object_does_not_wait_for_the_build_of_another_key(
    memo_type: type[Memo],
) -> None:
    memo: Memo[str, Built] = memo_type()
    stored = memo.get_or_build("stored", Built)

    with open_build(memo, "slow"):
        results = get_on_a_thread(memo, "stored", Built)

        assert results == [stored]


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_builds_of_different_keys_do_not_wait_for_each_other(
    memo_type: type[Memo],
) -> None:
    memo: Memo[str, Built] = memo_type()
    built = Built()

    with open_build(memo, "slow"):
        results = get_on_a_thread(memo, "quick", lambda: built)

        assert results == [built]


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_builder_that_raises_stores_nothing_and_a_retry_builds(
    memo_type: type[Memo],
) -> None:
    memo: Memo[str, Built] = memo_type()
    built = Built()

    def raising_build() -> Built:
        raise RuntimeError("build failed")

    with pytest.raises(RuntimeError, match="build failed"):
        memo.get_or_build("key", raising_build)

    assert len(memo) == 0
    assert memo.get_or_build("key", lambda: built) is built


def race_on_one_key[K: Hashable](
    memo: Memo[K, Built],
    key: K,
    first_build: Callable[[], Built],
    second_build: Callable[[], Built],
) -> dict[str, Built | BaseException]:
    """Return what the ``first`` and the ``second`` caller of ``key`` get.

    The first build stays open until the second caller enters the memo, and
    then for a short time more. Each thread catches its own exception. The
    traceback of an exception holds the returned dict, so a test that
    counts references empties the dict and does not only drop it.
    """
    outcomes: dict[str, Built | BaseException] = {}
    first_build_started = threading.Event()
    second_caller_entering = threading.Event()

    def held_first_build() -> Built:
        first_build_started.set()
        second_caller_entering.wait(timeout=5.0)
        time.sleep(0.2)
        return first_build()

    def call(name: str, build: Callable[[], Built]) -> None:
        try:
            outcomes[name] = memo.get_or_build(key, build)
        # The tests also raise KeyboardInterrupt. An exception that leaves
        # the thread does not reach the test, so the thread returns it.
        except BaseException as error:  # ruff: ignore[blind-except]
            outcomes[name] = error

    def second_call() -> None:
        second_caller_entering.set()
        call("second", second_build)

    first = threading.Thread(
        target=call, args=("first", held_first_build), daemon=True)
    second = threading.Thread(target=second_call, daemon=True)
    first.start()
    assert first_build_started.wait(timeout=5.0)
    second.start()
    first.join(timeout=5.0)
    second.join(timeout=5.0)
    assert not first.is_alive()
    assert not second.is_alive()
    return outcomes


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_caller_that_waited_for_a_failed_build_builds_itself(
    memo_type: type[Memo], error_type: type[BaseException],
) -> None:
    memo: Memo[str, Built] = memo_type()
    built = Built()
    events: list[str] = []

    def failing_build() -> Built:
        events.append("first build ends")
        raise error_type("build failed")

    def second_build() -> Built:
        events.append("second build starts")
        return built

    outcomes = race_on_one_key(memo, "key", failing_build, second_build)

    assert isinstance(outcomes["first"], error_type)
    assert outcomes["second"] is built
    assert events == ["first build ends", "second build starts"]


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_caller_waits_for_the_build_that_follows_a_failed_build(
    memo_type: type[Memo],
) -> None:
    """A third caller arrives while the second caller runs its own build."""
    memo: Memo[str, Built] = memo_type()
    built = Built()
    third_builds: list[Built] = []
    third_results: list[Built] = []
    third_caller_entering = threading.Event()

    def failing_build() -> Built:
        raise RuntimeError("build failed")

    def third_build() -> Built:
        third_builds.append(Built())
        return third_builds[-1]

    def third_call() -> None:
        third_caller_entering.set()
        third_results.append(memo.get_or_build("key", third_build))

    third = threading.Thread(target=third_call, daemon=True)

    def second_build() -> Built:
        third.start()
        third_caller_entering.wait(timeout=5.0)
        time.sleep(0.2)
        return built

    outcomes = race_on_one_key(memo, "key", failing_build, second_build)
    third.join(timeout=5.0)

    assert isinstance(outcomes["first"], RuntimeError)
    assert outcomes["second"] is built
    assert third_builds == []
    assert third_results == [built]


@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_held_exception_keeps_no_record_of_its_build(
    memo_type: type[Memo],
) -> None:
    """A record left behind is compared with the key of the next call."""
    memo: Memo[CollidingKey, Built] = memo_type()

    def failing_build() -> Built:
        raise RuntimeError("build failed")

    with no_cyclic_gc():
        with pytest.raises(RuntimeError, match="build failed") as held:
            memo.get_or_build(CollidingKey(), failing_build)
        comparisons_before = CollidingKey.comparisons
        memo.get_or_build(CollidingKey(), Built)

        assert held.value.__traceback__ is not None
        assert CollidingKey.comparisons == comparisons_before


def test_discard_drops_only_the_keys_the_predicate_accepts() -> None:
    memo: Memo[str, str] = Memo()
    built: list[str] = []

    def builder(key: str) -> Callable[[], str]:
        def build() -> str:
            built.append(key)
            return key
        return build

    for key in ("keep-a", "drop-b", "keep-c", "drop-d"):
        memo.get_or_build(key, builder(key))
    built.clear()

    dropped = memo.discard(lambda key: key.startswith("drop-"))

    assert dropped == 2
    for key in ("keep-a", "keep-c", "drop-b", "drop-d"):
        memo.get_or_build(key, builder(key))
    assert built == ["drop-b", "drop-d"]


@contextlib.contextmanager
def no_cyclic_gc() -> Iterator[None]:
    """Turn the cyclic garbage collector off for the block."""
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def test_a_weak_memo_returns_a_held_object_again() -> None:
    memo: WeakMemo[str, Built] = WeakMemo()

    held = memo.get_or_build("key", Built)

    assert memo.get_or_build("key", Built) is held
    assert len(memo) == 1


def test_a_weak_memo_builds_a_dropped_object_again() -> None:
    memo: WeakMemo[str, Built] = WeakMemo()
    builds: list[str] = []

    def build() -> Built:
        builds.append("key")
        return Built()

    with no_cyclic_gc():
        held = memo.get_or_build("key", build)
        del held
        entries_after_the_drop = len(memo)
        rebuilt = memo.get_or_build("key", build)

    assert entries_after_the_drop == 0
    assert isinstance(rebuilt, Built)
    assert builds == ["key", "key"]


def test_a_weak_memo_clears_held_objects() -> None:
    memo: WeakMemo[str, Built] = WeakMemo()
    held = [memo.get_or_build(key, Built) for key in ("a", "b")]

    memo.clear()

    assert len(memo) == 0
    assert memo.get_or_build("a", Built) is not held[0]


def test_a_weak_memo_discards_only_the_keys_the_predicate_accepts() -> None:
    memo: WeakMemo[str, Built] = WeakMemo()
    keys = ("keep-a", "drop-b", "keep-c", "drop-d")
    held = {key: memo.get_or_build(key, Built) for key in keys}

    dropped = memo.discard(lambda key: key.startswith("drop-"))

    assert dropped == 2
    assert len(memo) == 2
    again = {key: memo.get_or_build(key, Built) for key in keys}
    assert [key for key in keys if again[key] is held[key]] == [
        "keep-a", "keep-c"]


def test_a_discard_survives_an_entry_that_goes_while_it_walks() -> None:
    """The predicate drops an object whose key it has already accepted."""
    memo: WeakMemo[str, Built] = WeakMemo()
    keys = ("drop-a", "keep-b", "drop-c")
    held = {key: memo.get_or_build(key, Built) for key in keys}

    def doomed(key: str) -> bool:
        if key == "drop-c":
            del held["drop-a"]
        return key.startswith("drop-")

    with no_cyclic_gc():
        dropped = memo.discard(doomed)

    assert dropped == 1
    assert len(memo) == 1
    assert memo.get_or_build("keep-b", Built) is held["keep-b"]


def test_a_builder_may_drop_the_last_reference_to_another_object() -> None:
    """The object dies on the thread that runs a build of the memo."""
    memo: WeakMemo[str, Built] = WeakMemo()
    held = {"old": memo.get_or_build("old", Built)}

    def build() -> Built:
        del held["old"]
        return Built()

    def build_new() -> None:
        held["new"] = memo.get_or_build("new", build)

    builder = threading.Thread(target=build_new, daemon=True)
    with no_cyclic_gc():
        builder.start()
        builder.join(timeout=5.0)

    assert not builder.is_alive()
    assert list(held) == ["new"]
    assert len(memo) == 1


def test_a_weak_memo_releases_an_object_that_a_second_caller_waited_for(
) -> None:
    memo: WeakMemo[Key, Built] = WeakMemo()
    builds: list[str] = []

    def build() -> Built:
        builds.append("build")
        return Built()

    with no_cyclic_gc():
        key = Key()
        outcomes = race_on_one_key(memo, key, build, build)
        built = outcomes["first"]
        shared = outcomes["second"] is built
        key_ref, built_ref = weakref.ref(key), weakref.ref(built)
        del key, built
        outcomes.clear()

        assert builds == ["build"]
        assert shared
        assert built_ref() is None
        assert key_ref() is None
        assert len(memo) == 0


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("memo_type", [Memo, WeakMemo])
def test_a_memo_releases_the_key_of_failed_builds(
    memo_type: type[Memo], error_type: type[BaseException],
) -> None:
    memo: Memo[Key, Built] = memo_type()

    def failing_build() -> Built:
        raise error_type("build failed")

    with no_cyclic_gc():
        key = Key()
        outcomes = race_on_one_key(memo, key, failing_build, failing_build)
        failures = [type(outcome) for outcome in outcomes.values()]
        key_ref = weakref.ref(key)
        del key
        outcomes.clear()

        assert failures == [error_type, error_type]
        assert key_ref() is None
        assert len(memo) == 0
