# Architecture Decision Records

An ADR records a decision that shaped this codebase: what was decided, what the
alternatives were, why this one won, and what it cost. It is written for the
maintainer who arrives later and asks "why on earth is it done this way" — the
answer should be findable in one place, not reconstructed from issue threads and
commit messages.

These are **internal engineering records**. They deliberately live outside
`docs/source/`, which is the published GAIn documentation site: an ADR is not user
documentation and should not be rendered into it. Nothing in the Sphinx toctree
references this directory.

## Convention

- One decision per file, markdown, named `NNNN-short-slug.md` with a zero-padded
  four-digit number allocated in order (`0001-`, `0002-`, …). Numbers are never
  reused, and a superseded ADR is not deleted — it gets its status changed and a
  pointer to whatever replaced it.
- Start with a `# N. Title` heading and a short metadata block: **Status** (one of
  `proposed`, `accepted`, `superseded by NNNN`, `deprecated`), **Date**, and the
  **Issues** the decision came out of.
- Then the substance. `0001` is the model to copy: *Context* (what the situation
  was, including the measurement if the decision was driven by one), *Decision*
  (what was chosen, stated flatly), the reasoning — including **why the decision
  was scoped the way it was**, which is usually the part a later reader most needs
  — and *Consequences* (what the project now has to live with).
- Write the cost honestly. If a change took several review rounds, or the fixes
  introduced regressions, that belongs in the record. An ADR that reads like the
  decision was obvious and the execution was clean is worse than no ADR: it tells
  the next author that a similar change is safe when the evidence says otherwise.

Write one when a decision is **non-obvious, expensive to reverse, or likely to be
re-litigated** — a new architectural seam, a deliberate restriction, a rejected
alternative that will look attractive again. Not for routine implementation
choices.

## ADRs and the module-header ledgers

Several packages in `gain` carry a long module docstring in their `__init__.py`
recording changes to that package's **public export surface** — a removed export,
a new optional capability, a name that no longer means what it used to. The one in
`gain/genomic_resources/genomic_position_table/` is the fullest example.

The two are not the same thing and must not duplicate each other:

| | Ledger (`__init__.py` docstring) | ADR (this directory) |
| --- | --- | --- |
| **Answers** | "what happened to this name, and what do I migrate to?" | "why is the system shaped this way?" |
| **Scoped to** | one package's public surface | one decision, wherever it reaches |
| **Read by** | someone whose import just broke | someone deciding whether to change or extend the design |

When a decision has both an export-surface consequence and a rationale, the ledger
records **the fact** — this name is new, this one is gone, here is what to call
instead — and **points to the ADR** for the reasoning. The reasoning is written
once, in the ADR.

The reason for that split is the same reason ADR `0001` exists at all: two records
of one decision will drift.

## Index

| # | Title | Status |
| --- | --- | --- |
| [0001](0001-bulk-read-path-for-statistics.md) | A specialized bulk read path for the statistics scan | accepted |
| [0002](0002-remove-bigwig-fetch-buffering.md) | Remove bigWig fetch buffering | accepted |
| [0003](0003-fragment-score-vocabulary.md) | The fragment score speaks two configuration vocabularies, permanently | superseded by 0010 |
| [0004](0004-core-test-hang-diagnostic.md) | A hung `core` test is diagnosed by faulthandler, not pytest-timeout | accepted |
| [0005](0005-fsspec-protocol-memo-rebuild.md) | Rebuilding a memoized fsspec protocol refreshes it, and may not reconfigure it | accepted |
| [0006](0006-resource-value-identity.md) | A genomic resource's value identity excludes its manifest and its protocol | accepted |
| [0007](0007-resource-query-pushdown.md) | The resource query is pushed into the FTS index, and absence reads as empty | accepted |
| [0008](0008-scan-owns-validation.md) | The statistics scan owns validation; reads never validate | accepted; decision 4's placement superseded by 0027 |
| [0009](0009-jenkins-pipeline-definition-trust.md) | Push access to `gain` is Jenkins controller access | accepted |
| [0010](0010-resource-file-name-containment.md) | Resource file names are contained by construction | accepted |
| [0011](0011-deprecate-cnv-collection-vocabulary.md) | The `cnv_collection` configuration vocabulary is deprecated, removed in 2027.1.0 | accepted |
| [0012](0012-group-search-skips-a-child-that-cannot-answer.md) | A group repository skips a child that cannot answer a search, and fails only when none can | accepted |
| [0013](0013-symlink-resolution-is-not-contained.md) | Symlink resolution inside a resource is not contained | accepted |
| [0014](0014-gain-owns-the-10x-readers.md) | gain owns the 10x readers, and the statistics build never reads the data matrix | accepted; `gex_only` clause superseded by 0015 |
| [0015](0015-a-10x-read-returns-the-whole-resource.md) | A 10x read returns the whole resource by default | accepted |
| [0016](0016-grr-content-is-trusted-by-authorship.md) | GRR content is trusted by authorship | accepted |
| [0017](0017-score-filtering-is-a-score-capability.md) | Record filtering is a genomic-score capability, not an annotator one | accepted; frozen-operator clause superseded by 0018 |
| [0018](0018-score-filter-grammar-extension.md) | The score filter's precedence is declared, and its names are narrow | accepted |
| [0019](0019-quota-limits-live-in-configuration-counters-live-in-rows.md) | Quota limits live in configuration, counters live in rows | accepted |
| [0020](0020-segments-are-value-aware-coverage-is-not.md) | Extended score statistics: segments are value-aware, coverage is not | accepted |
| [0021](0021-protocol-fault-tests-inject-at-the-filesystem-and-tier-by-observability.md) | Protocol fault tests inject at the filesystem, and tier by observability | accepted |
| [0022](0022-a-file-state-is-judged-by-the-stores-change-token.md) | A resource file state is judged by the store's change token | accepted |
| [0023](0023-url-credentials-are-redacted-at-the-handle.md) | Url credentials are redacted at the handle, and redaction preserves retryability | accepted |
| [0024](0024-a-bool-score-reads-its-cells-text.md) | A bool score reads its cell's text, and declares no NA sentinels | accepted |
| [0025](0025-binning-tool-writes-one-hdf5-matrix-from-a-fixed-grid.md) | `binning_tool` writes one HDF5 matrix from a fixed grid, and a query is always a search | accepted; D14 amended by 0038 |
| [0026](0026-annotation-output-spells-a-flag-yes-no.md) | Annotation output spells a flag `yes`/`no`, in every sink | accepted |
| [0027](0027-record-validation-is-a-registry-in-the-statistics-package.md) | Record validation is a registry in the statistics package | accepted |
| [0028](0028-a-test-may-not-grow-the-heap-past-its-own-budget.md) | A test may not grow the heap past its own budget | accepted |
| [0029](0029-wildcard-expandability-is-parser-policy.md) | Wildcard expandability is parser policy, pinned against the annotators | accepted |
| [0030](0030-the-description-renders-behind-a-shadow-root-on-purpose.md) | The resource page's description renders behind a shadow root, on purpose | accepted |
| [0031](0031-declaring-a-config-schema-obliges-a-type-to-run-it.md) | Declaring a config schema obliges a type to run it | accepted; D1, D2 and D6 amended by 0046 |
| [0032](0032-full-categorical-histograms-past-the-limit-are-gzipped.md) | Full categorical histograms past the limit are gzipped | accepted |
| [0033](0033-gain-grr-is-the-public-import-path-for-external-users.md) | `gain.grr` is the public import path for external users | accepted |
| [0034](0034-the-allele-plane-reads-a-declared-multiplicity.md) | The allele plane reads a declared multiplicity | accepted |
| [0035](0035-a-fragment-belongs-to-the-bin-of-its-start.md) | A fragment belongs to the bin of its start, and its grouping is declared | accepted; amended by 0037 |
| [0036](0036-objects-built-from-a-resource-are-memoised-on-its-memo-key.md) | An object built from a resource is memoised on its memo key, through one `Memo` | accepted |
| [0037](0037-a-fragment-can-be-binned-by-its-overlap-or-its-coverage.md) | A fragment can also be binned by its overlap or by its coverage, and an entry can name its tracks | accepted |
| [0038](0038-the-position-binner-folds-value-arrays-with-numpy.md) | The position binner folds value arrays with numpy, bit for bit | accepted |
| [0039](0039-the-task-graph-api-declares-the-graph-the-task-executors-and-the-task-caches.md) | The task graph API declares the graph, the task executors and the task caches | accepted |
| [0040](0040-gain-core-is-distributed-through-pypi-and-bioconda.md) | `gain-core` is distributed through PyPI and bioconda | accepted |
| [0041](0041-the-annotation-layer-may-call-the-binners.md) | The annotation layer may call the binners | accepted |
| [0042](0042-onnx-runtime-is-the-default-spliceai-backend.md) | ONNX Runtime is the default SpliceAI backend, and TensorFlow is optional | accepted |
| [0043](0043-the-search-index-carries-each-resources-labels-in-their-rendered-form.md) | The search index carries each resource's labels in their rendered form | accepted |
| [0044](0044-a-track-kind-replaces-the-binner.md) | A track kind replaces the binner | accepted |
| [0045](0045-a-grr-opts-into-the-extended-search-with-a-search-yaml-at-its-root.md) | A GRR opts into the extended search with a `search.yaml` at its root | accepted |
| [0046](0046-a-resource-kind-validates-with-a-pydantic-resource-config-model.md) | A resource kind validates with a pydantic resource config model | accepted |
| [0048](0048-a-repair-trusts-git-for-what-changed.md) | A repair trusts git for what changed | accepted |
| [0049](0049-conda-lock-is-the-default-build-and-uv-is-a-nightly-matrix.md) | `conda-lock` is the default build, and uv is a nightly matrix | accepted |
| [0050](0050-gain-has-no-type-ignore-comments.md) | Gain has no type-checker ignore comments | accepted |
| [0051](0051-a-liftover-chain-is-read-from-a-parquet-block-table-with-duckdb.md) | A liftover chain is read from a Parquet block table with DuckDB | accepted; the build in the repair amended by 0052 |
| [0052](0052-a-liftover-resource-declares-one-data-file-chain-or-parquet.md) | A liftover resource declares one data file, a chain file or a Parquet block table | accepted |

> **Note:** `0003` was allocated twice, by two changes that landed the same day.
> "Numbers are never reused" is a rule about not re-issuing a *retired* number;
> it does not license two live records sharing one, which makes `0003` fail to
> identify an ADR at all. The collision was resolved in gain#538 by moving the
> later-cited record — `resource-file-name-containment`, referenced only from
> this index — to `0009`, the next free number, and updating its two source
> citations. `fragment-score-vocabulary` kept `0003`: it is cited by name from
> `resource_types.py` and `fragment_score_annotator.py`. A new ADR takes the
> next number above the highest one in this index, so a new ADR must be added
> to the index in the same change.
