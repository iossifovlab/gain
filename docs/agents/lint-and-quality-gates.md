# Lint and quality gates

## Ruff suppressions and the module line cap

- Spell suppressions `# ruff: ignore[rule-name]` with the rule *name* (`unused-method-argument`, not `ARG002`). Ruff 0.16 deprecated the `# noqa` spelling and rule codes in `ruff.toml` selectors; the tree was converted in one pass, and CI flags a new old-style comment. The old code is kept in a trailing comment beside each `ruff.toml` entry for grepping.
- Ruff parses the literal directive text wherever it appears in a comment, so prose *mentioning* one emits an "Invalid directive" warning: write "the E402 directive". Ruff's fixer drops a trailing suppression when it reformats the statement under it (`web_api/web_annotation/asgi.py` bit us).
- **One module sits at exactly the 1500-line cap**: *any* added line, a comment included, turns the build UNSTABLE on `C0302`. `web_api/web_annotation/models.py` no longer does: the quota models moved to `web_annotation/quota_models.py` and `models` re-exports them. `# ruff: ignore[rule] -- why` keeps a suppression's reason at zero added lines. Anything that needs the space wants a module split or a deliberate `# pylint: disable=too-many-lines` (precedent: `genomic_resources/histogram.py`).

## Changing a public function, method or record

Sweep for callers with `git grep` from the repo root, with no path filter: the plugins, `scripts/` and fixture builders such as `spliceai_annotator/tests/corpus/build_corpus.py` call `gain` too, and CI never runs that builder. Other iossifovlab repos also call the public API, for example benchmark and demo scripts: run `gh search code --owner iossifovlab "<name>"`, and run the same query for a name that you know exists, because `gh search code` prints nothing on an auth or syntax error. Name each break of an outside caller in the PR body.

## The CRAP report and the CRAP gate

The Cov% column of `crap.txt` is branch coverage, not line coverage: crapper scores each function from the `BRDA` arcs of the `--cov-branch` LCOV report, and the arcs of a nested function count in the function around it. A function at 100% of its lines can still miss an arc, so count the arcs with `pytest --cov-branch --cov-report=lcov`.
