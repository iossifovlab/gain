"""The root ``CLAUDE.md`` stays under a byte cap (#2745).

Each agent in a gain checkout loads the whole guide at start. The
single-use blocks live under ``docs/agents/``, and ``CLAUDE.md`` keeps
one pointer line for each of them.
"""
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"
CAP_BYTES = 17_500
POINTER_COUNT = 16
POINTER = re.compile(r"^Read `(docs/agents/[^`]+\.md)`\.$")


def is_within_cap(path: pathlib.Path, cap: int) -> bool:
    """Say whether the file at ``path`` has at most ``cap`` bytes."""
    return path.stat().st_size <= cap


def test_claude_md_is_within_the_cap() -> None:
    assert CLAUDE_MD.exists(), (
        f"{CLAUDE_MD} is missing; the CI image must copy CLAUDE.md")

    assert is_within_cap(CLAUDE_MD, CAP_BYTES), (
        f"CLAUDE.md has {CLAUDE_MD.stat().st_size} bytes, the cap is "
        f"{CAP_BYTES}: move a single-use block to docs/agents/")


def test_a_file_one_byte_over_the_cap_is_rejected(
    tmp_path: pathlib.Path,
) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(b"x" * (CAP_BYTES + 1))

    assert not is_within_cap(path, CAP_BYTES)


def test_a_file_exactly_at_the_cap_is_accepted(
    tmp_path: pathlib.Path,
) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(b"x" * CAP_BYTES)

    assert is_within_cap(path, CAP_BYTES)


def test_each_pointer_names_a_file_that_exists() -> None:
    """Count the pointer lines of ``CLAUDE.md`` and check each target."""
    assert CLAUDE_MD.exists(), (
        f"{CLAUDE_MD} is missing; the CI image must copy CLAUDE.md")
    lines = CLAUDE_MD.read_text(encoding="utf-8").splitlines()

    targets = [
        match.group(1)
        for match in map(POINTER.match, lines)
        if match is not None
    ]

    assert len(targets) == POINTER_COUNT
    missing = [t for t in targets if not (REPO_ROOT / t).is_file()]
    assert not missing, (
        f"pointers name missing files {missing}; the CI image must copy "
        "docs/agents/")
