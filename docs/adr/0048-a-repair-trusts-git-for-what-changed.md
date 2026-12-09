# 48. A repair trusts git for what changed

- **Status:** accepted
- **Date:** 2026-12-09
- **Issues:** [gain#2559](https://github.com/iossifovlab/gain/issues/2559) (the
  epic), [gain#2560](https://github.com/iossifovlab/gain/issues/2560) (this
  slice)

## Context

`grr_manage repo-repair` checks every resource of a GRR on each run. On an
unchanged `grr_nygc_single_cell_demo` with 3,393 resources, the run takes 57 s
on piglet and up to 1m40s on bamdev3. Most of the time goes to the checks of
resources that did not change.

The GRRs that we repair are git repositories. Git tracks each
`genomic_resource.yaml`, `.MANIFEST`, statistics file, info page and `.dvc`
pointer. Git does not track the DVC data files or `.grr/`. On piglet,
`git status --porcelain -uall` takes 0.15 s on this GRR.

## Decision

In a git work tree, `repo-repair` is a **narrowed repair**. Git tells the
repair which files changed, and the repair checks only the resources that hold
them.

- The **repair baseline** is the file `.grr/repair_baseline.json` at the root
  of the GRR. It holds the HEAD commit, the gain version, the templates digest,
  the unbuilt resources and the uncommitted paths of the last successful
  repair. The uncommitted paths are the paths that the work tree changed
  against the HEAD commit when the repair ended.
- A changed file is a file of the diff from the baseline commit to HEAD. An
  uncommitted or an untracked file of the work tree is a changed file too, and
  so is an uncommitted path of the baseline. The repair checked the work tree with these uncommitted paths, so
  a `git checkout` that discards them is a change too. A path inside a `.grr/`
  directory is not a change, because the repair writes `.grr/` itself.
- A changed `.gitignore` picks each resource under its directory, because the
  manifest of a resource follows each `.gitignore` above it. A changed
  `.gitignore` above the root of the GRR picks each resource of the GRR.
- The repair also picks each resource whose `reference_genome` label names a
  picked resource, and each unbuilt resource of the baseline. The picked
  resource can be of any type, because a genome that changed its type still
  shows on the pages of its scores. A resource whose
  `reference_genome` label names a deleted or a moved genome is picked too. A
  label with a version, for example `genome(1.0)`, names only that version. A
  label without a version names each version of the genome.
- A deleted resource is a change: a changed path that no current resource
  holds and that is gone from the work tree names a deleted or a moved
  resource. A changed path that is still in the work tree, for example
  `docs/readme.md`, names no resource.
- A kind can set `page_fingerprint_enabled = False`, for example an
  annotation pipeline. The repair picks each resource of such a kind when it
  picks a resource, or when a changed path belonged to a deleted resource.
  The info pages of such a kind read other resources that the repair does not
  track. An annotation pipeline can also name a deleted resource.
- Each picked resource gets the checks of a **full repair**: the manifest
  state, the statistics hash and the page fingerprint.
- The repair is full with `--full`, `--force` or `--without-dvc`, outside a git
  work tree, when git ignores the GRR and when `git` is not on `PATH`. The
  repair is also full when the
  baseline is missing or its commit is not an ancestor of HEAD. A different
  gain version or templates digest in the baseline also gives a full repair.
- The repair writes the baseline only after a run that ends with
  `GRR <url> is consistent`, and never with `--dry-run`.
- The log names the mode in one line: `repair mode: narrowed against <sha>,
  picked N of M resources` or `repair mode: full (<reason>)`.

## Why this shape

- **The repair trusts git.** A data edit that git cannot see needs `--full`.
  An example is a DVC data file that someone overwrites in place without a
  change to its `.dvc` pointer. A check of the size and the timestamp of each
  file finds such an edit. That check is the scan that the narrowed repair
  removes.
- **The checks of a picked resource do not change.** Git only narrows the list.
  A picked resource that did not really change costs one check and writes
  nothing.
- **An unbuilt resource is not a failure.** A real run does not fail on a
  resource whose DVC payload is not in the checkout, and a failed run writes
  no baseline. So the baseline keeps the unbuilt resources, and each later
  narrowed repair picks them. A repair after `dvc pull` builds them, with no
  change in git.
- **A genome from another GRR needs `--full`.** The repair sees the changes of
  its own work tree only.

## Consequences

- An operator who edits data behind the back of git runs `repo-repair --full`.
- After a gain upgrade or a change of the page templates, the next repair is
  full by itself.
- A `git reset` or a rebase that drops the baseline commit gives a full repair.
