# Worktree setup

## A new git worktree of gain

`git worktree add` does not check out the `test_fixtures/mini-GRR` submodule and does not create a venv. Run these commands from the root of the new worktree, in this order: initialise the submodule, sync, install the hooks.

```bash
git submodule update --init
uv sync --package gain-core --group dev --frozen
cp pre-commit pre-push "$(git rev-parse --git-path hooks)/"
```

- `--frozen` syncs from `uv.lock` as CI does (`core/Dockerfile`), so the local tools are the versions of CI. For the other workflows, see the block "you are setting up or repairing a development environment" of `CLAUDE.md`.
- In a worktree, `.git` is a file, so `.git/hooks/` does not exist. The hooks live in the shared git dir, which `git rev-parse --git-path hooks` names. One install covers each worktree of the clone.
- If the hooks are already installed, skip the `cp`. The `cp` replaces the hooks of every checkout of the clone with the copies of the current branch.
- Check the pytest version: `uv run --no-sync pytest --version` must print the version of `pytest` in `uv.lock`. If it does not, run the `uv sync` command again.
- `git worktree remove` refuses a worktree with the mini-GRR submodule checked out ("working trees containing submodules"). Run `git submodule deinit --all`, then `git worktree remove --force <path>`.
- Do not reuse the `.venv` of the main checkout. Its editable install points at the main checkout, not at the worktree.
- Each `uv sync` is exact: it removes the groups and extras that it does not name. `uv sync --group docs` drops pytest and the linters, and `uv sync --package gain-web-api --group dev` drops the dev group of `core`. When a branch touches both packages, run `uv sync --package gain-core --package gain-web-api --group dev`. Never re-sync while a test run uses the venv.
- An editable install reads its entry points from `entry_points.txt`, which only `uv sync` rewrites. After a pull or an edit that changes `[project.entry-points.*]` or moves an annotator module, sync again: a stale entry fails every annotator of the group, and `annotate_vcf -j 2` fails with `ModuleNotFoundError` while `-j 1` works.
- The root `.gitignore` ignores `VERSION` and `BUILD` at any depth, so `git add` skips a file of that name with no error.
- Run the pytest commands of the block "you are running or writing tests" of `CLAUDE.md` with the venv of the worktree. Prefix each `pytest` with `uv run --no-sync`, for example `cd core && uv run --no-sync pytest tests/small -q`. Or run `source ../.venv/bin/activate` in `core/` first. The commands of the block "you are about to commit, or want to predict the CI lint stage" of `CLAUDE.md` already carry the prefix.

To check that the setup is complete, run the info-pages tests. They fail when the mini-GRR submodule is not checked out:

```bash
cd core && uv run --no-sync pytest tests/small/genomic_resources/info_pages -q
```
