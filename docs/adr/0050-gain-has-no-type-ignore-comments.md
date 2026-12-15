# 50. Gain has no type-checker ignore comments

- **Status:** accepted
- **Date:** 2026-12-14
- **Issues:** [gain#2659](https://github.com/iossifovlab/gain/issues/2659) (the
  epic), [gain#2660](https://github.com/iossifovlab/gain/issues/2660) (the
  guard and this record)

## Context

Gain had 269 `type: ignore` comments and 24 `pyright: ignore` comments in 103
`.py` files. Nothing stopped a new one. `mypy.ini` sets
`warn_unused_ignores = True`, so mypy reports an ignore comment that hides no
error. Mypy accepts an ignore comment that hides a real error.

An ignore comment hides the error and also hides the cause. A later change
that makes the cause worse gets no report. The comment also hides each new
error on the same line.

Each package runs in CI in its own image, and that image holds only that
package. The `core` image also holds the repo-root `scripts/`.

## Decision

Gain has no type-checker ignore comments. A fix goes to the cause of the error.

The rule covers five ignore forms:

- a `type: ignore` comment, with or without an error code
- a `pyright: ignore` comment, with or without an error code
- a `mypy:` inline-config comment, for example `mypy: ignore-errors` or
  `mypy: disable-error-code=...`
- a `pyright:` file directive, for example `pyright: basic`
- the `no_type_check` decorator, also as `typing.no_type_check`

The usual fixes are these:

- A `cast` comes only after code that checks the type, for example an
  `isinstance` check or a schema validation.
- A test gives a wrong type on purpose through a variable of type `Any`.
- A test swaps a method with `monkeypatch.setattr` or
  `mocker.patch.object`. The test does not assign to the method.

The one exception is a `cast` in the typed `getLogger` shim of
`gain.logging`: that `cast` needs no check before it. The standard library
returns a `logging.Logger`, and the shim gives the gain type to it.

### The guard

`gain.testing.ignore_comments.find_ignore_comments` finds each ignore form in
the `.py` files under a directory. The function reads tokens with `tokenize`.
A comment form matches only right after a `#`, so a string, a docstring and
prose in a comment do not match. The docstring of `gain.logging` and a comment
in the spliceai `measure_onnx_contention` script name the form as text, and
neither is a match. The function raises an error on a file that `tokenize`
cannot read, because a skipped file could hide an ignore form.

Each of the five packages has a guard test, `test_ignore_comments_guard.py`,
in its test directory. The guard of `core` also scans `scripts/`. A guard in
`core` cannot see `web_api` or the plugins in CI, so each package has its own
guard. The shared code is in `gain.testing`, because each CI image installs
`gain-core`.

The guard test finds its roots from its own path, and it checks that each
root has a `pyproject.toml`. `gain.__file__` points into site-packages when
`gain` is not an editable install. A wrong index must fail, and must not pass
on an empty tree.

### The lists (removed in #2668)

Each guard test now calls
`gain.testing.ignore_comments.check_ignore_comments`. The guard fails on each
ignore form, with the file, the line and this ADR. No list exempts a file.

This section records how the epic got there. The files that had an ignore
form at the start of epic #2659 were in list files next to each guard test,
named `ignore_comments_<scope>.txt`. Each line held one path relative to the
repo root. `core` had one list for each later slice of the epic, so that the
slices ran in parallel without a merge conflict on one list file.

The guard test failed in four cases:

- A file had an ignore form, and no list named the file.
- A list named a file, and the file had no ignore form.
- A list of `core` named a file that belonged in another list of `core`.
- Two lines named the same file.

The second case made the lists a ratchet, as with the ratchet of #2084: the
lists could only get shorter. Each later slice removed the ignore forms of
its own list, then removed the list lines.

The slices #2661 to #2667 emptied each list, and #2668 removed the lists and
the list support.

## Rejected options

- **An ignore comment with an error code and a reason.** The code limits the
  error that the comment hides, but the comment still hides the cause. A
  reason in a comment is text that no tool checks, and it gets old.
- **No guard.** The rule then lives only in review. The count grew to 103
  files under review, so review alone does not hold the rule.

## Consequences

- A new ignore form fails the test suite of its package. The author fixes the
  cause, or the author changes this ADR.
- The lists held 103 files at the start. Until each later slice of epic #2659
  landed, those files kept their ignore forms.
- The guard covers only the five packages and `scripts/`. A `.py` file under
  `docs/` or `info_pages_e2e/` is not scanned.
- The guard does not check a `cast`. The rule for a `cast` lives in review.
- The `ignore_missing_imports` sections of `mypy.ini` are not ignore comments,
  and this rule does not cover them.
