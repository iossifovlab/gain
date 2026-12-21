# habit-hooks

## Running and configuring habit-hooks

habit-hooks coaches on code smells with its python and generic plugins (`.habit-hooks/config.toml`). It filters the findings through the committed snooze index `.habit-hooks/snooze.json`. A snoozed finding comes back when a branch changes its file, against `master`. The jscpd settings are in `.jscpd.json`.

```bash
uv sync --package gain-core --group dev --group habit  # installs deptry and habit-hooks
npm install -g jscpd@4                    # once per host
uv run habit-hooks --all                  # from the repo root
uv run --directory gain habit-hooks --all # from the directory that contains the gain checkout
```

- A plain `uv sync` removes habit-hooks, because habit-hooks is in the `habit` group of `gain-core`. `uv sync --package gain-core --group dev` without `--group habit` also removes habit-hooks. uv reads `default-groups` only from the workspace root, and the root has no `habit` group.
- habit-hooks is not in the `dev` group, because `scripts/conda_env.py` renders `dev` into `dev-environment.yml` and habit-hooks is on no conda channel.
- jscpd is not a Python package, so `uv sync` does not install it. Without jscpd on `PATH`, the run reports `incomplete-run`.
- Run habit-hooks from the repo root, or with `--directory`. `uv run --project gain habit-hooks` scans nothing and reports a pass.
- Rewrite the index only to record a new backlog: `uv run --no-sync habit-sensors --all | uv run --no-sync habit-snooze --snooze`.
