# GAIn

The annotation engine and genomic resource framework behind GPF. This file
records the language the project uses for its own domain — the terms a
maintainer must get right to read the code or write an issue about it.

It is grown a term at a time, as ambiguities are actually hit and resolved.
It is not a glossary of everything in `gain`, and it deliberately excludes
general programming concepts. Reasoning behind decisions lives in
[`docs/adr/`](docs/adr/README.md), not here.

## Language

### Repositories

**Genomic Resource Repository (GRR)**:
A store of versioned genomic resources, addressed by id and served over a
storage protocol (directory, HTTP, S3, in-memory).
_Avoid_: repo, database, GRR instance

**Group repository**:
A GRR whose contents are the union of its **children**, each itself a GRR.
_Avoid_: composite repo, aggregate repo, multi-GRR

**Child**:
One GRR directly under a **group repository**. A child may itself be a group,
so the structure is a tree.
_Avoid_: sub-repo, member, source

**Resource**:
One versioned, self-describing unit of a GRR — a score, a genome, a gene model
— configured by its `genomic_resource.yaml`.
_Avoid_: dataset, asset, entry

**Builder**:
A function in `gain.grr` that turns a **resource** into the typed object that
reads it, for example `build_score_from_resource_id`. Builders come in pairs:
one takes a resource id and a **GRR**, the other a `GenomicResource` already
in hand. The data-frame and AnnData loaders are not builders: they read the
data at once and return a pandas or anndata object. "Factory" is an
acceptable synonym, and the modules that define some builders carry it in
their names (`repository_factory`, `gene_models_factory`).
_Avoid_: constructor

**Implementation builder**:
The callable registered for one resource type under the
`gain.genomic_resources.implementations` entry-point group. It takes a
`GenomicResource` and returns that type's resource implementation: the class
that describes the resource, computes its statistics and renders its **info
pages**.
_Avoid_: builder (unqualified), factory, plugin

### Describing a resource

**Resource config**:
The content of the `genomic_resource.yaml` of one resource, as its author wrote
it. Its `type` names the resource kind, and the kind decides which keys it can
have.
_Avoid_: resource schema, resource yaml, resource definition (which names a
GRR definition)

**Normalized resource config**:
A **resource config** after validation: defaults are filled in and values are
coerced to their declared types. The implementation of the resource keeps it,
and the statistics hash of a score is built from it. Two resource configs that
differ only in what validation fills in give the same normalized resource
config.
_Avoid_: validated document, schema document

**Resource config model**:
The pydantic model that validates the **resource config** of one resource kind
and produces its **normalized resource config**. It is a validation engine
only: the implementation keeps the normalized resource config as a plain dict,
not the model.
_Avoid_: schema, validator, config schema

**Label**:
One free-form key/value pair under a resource's `meta.labels`, authored by
whoever curates the resource. Values are whatever YAML made of them, so a label
is compared in its rendered form. A list value is a set of **alternatives**: a
clause holds if it holds for any element, and the resource is found by a term
search for any of them.
_Avoid_: tag, attribute, annotation (which means variant annotation here), metadata

**Search index**:
The `.CONTENTS.sqlite3.gz` artefact a GRR publishes alongside its
resources, built by `grr_manage`. It holds the FTS5 table that a term search
runs against, and the **labels** of each resource in their rendered form. It is
a **separate artefact from the resources** and nothing forces it to be current.
_Avoid_: contents db, FTS, catalogue

**Resource list**:
A CSV or JSON file of the resources that one view of a GRR's root `index.html`
lists. Each record holds the resource's id, type, version, size in bytes,
summary and **labels**, and the JSON form also names the repository and the
search that selected the resources.
_Avoid_: export, dump, catalogue, download

**Info page**:
One of the two HTML pages that `grr_manage` generates inside each resource:
the resource page `index.html` and the statistics page
`statistics/index.html`. An info page is derived from the resource, so a
repair regenerates it and the manifest does not list it.
_Avoid_: summary page, index page, resource info

**Page fingerprint**:
A digest of everything the **info pages** of one resource were rendered from:
the resource's manifest and statistics, the page templates and the static
files that gain ships, and the other resources the pages
read, such as the reference genome that a score's label
resolves to. Each info page carries its own fingerprint. A repair renders the
pages again only when the fingerprint differs or `--force` is given. The
`repo-info` and `resource-info` commands ignore the fingerprint and always
render the pages. A new version of gain does not change the fingerprint by
itself: if the new code changes what the pages show, the operator renders
them again with `--force` or `repo-info`. A **narrowed repair** checks the
fingerprint only of the resources that it picks.
_Avoid_: info hash, page hash

**Narrowed repair**:
A repair that checks only three groups of resources. The first group is the
resources that git reports as changed since the **repair baseline**. The
second group is the resources whose info pages can read a changed resource.
It holds each resource whose `reference_genome` label names a changed
resource. After any change, it also holds each resource of a kind without a
page fingerprint. The third group is the resources that the last run could not build.
_Avoid_: incremental repair, git repair, fast repair

**Full repair**:
A repair that checks every resource. It runs with `--full`, `--force` or
`--without-dvc`, outside a git work tree, or when no baseline can be used.

**Repair baseline**:
The commit, the gain version, the templates digest, the unbuilt resources and
the uncommitted paths that the last successful repair saved in `.grr/`.

**Column vocabulary**:
The set of column names one GRR's **search index** publishes. It is
**per-repository**: one column per **label** key found at build time, plus the
fixed **non-label columns**. Two children of a group routinely have almost
disjoint vocabularies.
_Avoid_: schema, index fields

**Non-label column**:
An index column that names a field of the resource rather than a label —
`full_id`, `id`, `type`, `description`, `summary`, and an implementation's
contributions such as `score_ids`. Enumerated as `GR_INDEX_NON_LABEL_COLUMNS`.
These are the *closest* thing to a portable **column vocabulary**, but none is
unconditional: an index's columns are the union of what its resources
contributed, so the score fields exist only where the GRR holds a score
resource, and a GRR whose every resource failed to index has no `contents`
table at all.
_Avoid_: builtin column, system column

### Liftover

**Liftover chain**:
A resource that maps the positions of one genome assembly to another. It holds aligned blocks, grouped into chains, each chain with a score. Its data file is a UCSC chain file or a **block table**.

**Block table**:
The table of a **liftover chain** with one row for each aligned block: its source interval, its target interval on the forward strand of the target, its strand, its chain score and its chain. A curator makes it from a UCSC chain file, and it then is the data file of the resource. A chain whose blocks overlap on the source side cannot have one.
_Avoid_: block index, chain index

### Annotation

**Annotator factory**:
The callable registered under the `gain.annotation.annotators` entry-point
group for one annotator type. It takes a pipeline and an `AnnotatorInfo` and
returns a built annotator. A **builder** turns a **resource** into the object
that reads it; an annotator factory turns a configuration into an annotator.
_Avoid_: factory (unqualified), builder, plugin (which is the package that
registers one or more annotator factories)

**Region fold**:
The one value per attribute that a score annotator answers for an
annotatable's span, reduced from every overlapping score record by the
attribute's aggregator. A substitution that the annotator reads at one
position is not a fold. An exactly matched VCF allele reads the lines keyed to
the allele, not a span, so it is not a fold either. On an
`allele_multiplicity: many` resource the annotator reduces those lines by each
attribute's aggregator, but the region length cutoff does not apply to that
reduction. Under the `mode: region` override, the allele score annotator folds
every `VCFAllele`, substitutions included.
_Avoid_: region aggregation, region path, region mode (the `mode` setting of
an allele score annotator picks the fold for every VCF allele and is not the
fold itself)

**Allele key**:
The identity of one allele as annotation output spells it:
`chrom:pos:ref:alt`, or a bare `chrom:pos` when the reference or the
alternative is absent, followed by `:` and the values of the
`include_attributes` scores when there are any. The `allele` attribute of an
allele score annotator answers the distinct allele keys of the lines it
selected: two lines of one allele give one key, unless an appended score
differs between them. An aggregator on the `allele` attribute reduces these
keys, not the lines, so `count` counts alleles and not rows.
_Avoid_: allele id, variant key, allele string

**Region length cutoff**:
The longest annotatable that a score annotator folds. Past it the annotator
declines the fold before it reads a record, logs a warning and answers no
value for every attribute. A declined region and an unscored region give the
same output and differ only in the log (gain#264). The position and allele
score annotators apply the cutoff to every fold, the `mode: region` override
included. The reduction of the lines of an exactly matched allele is not a
fold, so the cutoff does not apply to it. The fragment score annotator has no
cutoff. The effect annotator has a cutoff of the same name that answers a
coarse CNV effect instead.
_Avoid_: region cutoff, length limit, maximum region length

**Track attribute**:
An attribute of a `tracks_annotator`. It is the value of one
**track** of the annotator's **entries** over an annotatable, which the
annotator bins as one bin. Its name is
`<prefix>_<entry_index>_<track_index>`. Every track of the entries is a
track attribute.
_Avoid_: grouped attribute, per-group column

**SpliceAI backend**:
One of the shipped ways that the SpliceAI annotator runs its five-model
ensemble: `tensorflow`, `onnx`, `onnx-fused` or `torch`. The `backend:` key of
the annotator config chooses it, then `SPLICEAI_BACKEND`, then the default
`onnx`. A backend is a part of the annotator. An **inference runtime** is not a
backend.
_Avoid_: runtime, engine

**Inference runtime**:
The library that runs a neural network model: TensorFlow, ONNX Runtime or
PyTorch. A runtime measurement runs one model through one runtime outside the
annotator. The `torch` SpliceAI backend uses the PyTorch runtime (ADR 0047).
_Avoid_: backend

### Searching

**Search term**:
The `-s` filter, handed to FTS5 as a `MATCH` expression. Its grammar is FTS5's,
not gain's.
_Avoid_: search string, query (reserved for **resource query**), keyword

**Column filter**:
The FTS5 syntax `name: value` inside a **search term**, restricting the match to
one index column. Valid only against an index whose **column vocabulary** has
that column.
_Avoid_: field search, scoped term

**Resource query**:
The `-q` filter: gain's own wildcard language, an id glob plus optional **label
clauses**, parsed by `ResourceQuery`. Unlike a **search term**, it is
independent of any **column vocabulary**.
_Avoid_: wildcard query, filter expression

**Label clause**:
One condition on one label inside a **resource query** — `key = value` or
`value in key`. Held as data rather than a closure, so whichever engine
evaluates it, `matches` is the only definition of the comparison.
_Avoid_: predicate, label filter

**Extended search**:
The dialog on a GRR's root `index.html` where a reader picks values of
**facets**. Values of one facet are **alternatives** of each other, and the
facets, the search term and the type must all hold. A GRR without a
`search.yaml` at its root has no extended search.
_Avoid_: advanced search, faceted search, filters

**Facet**:
A **label** key that a GRR's `search.yaml` offers in the **extended search**,
shown with its values and the number of resources that each value would give.
_Avoid_: filter, category, label filter

### Tabular score statistics

**Segment**:
A maximal run of touching-or-overlapping table rows of a tabular score
carrying **equal values** — the row's *scanned* score-column tuple compares
equal, NA equal to NA, floats exactly as stored (ADR 0020). Scanned means
the columns the statistics scan fetches: every declared score except those
with a null histogram. Value-aware and per-resource: a touching row that
differs in any scanned score column starts a new segment, and a run of NA
rows is a segment. Not a table row as stored, and not a **fragment**: a
fragment is a stored observation with its own extent, a segment is computed
from rows — deliberately the opposite view.
Defined for **position scores only**: a kind whose rows can overlap has no
segments, by decision rather than by deferral (ADR 0020, amended by
gain#926), and builds no runs at all.
_Avoid_: interval, region (reserved for query regions), run, block, same-value
region

**Covered position**:
A position spanned by at least one table row — **value-blind**, union
semantics, computed independently of **segments**. Σ segment lengths can
exceed the covered count wherever different-valued rows overlap, so neither
statistic may be derived from the other (ADR 0020).
Defined for **position scores only**, and for the same reason **segments**
are: the union is a genuine measure of what a resource covers exactly when
its rows are pairwise disjoint. The other two kinds have none at all, and
their info pages render no Coverage section rather than one permanently
reading "not computed":
an **allele score** because its rows are points, so there is no span to
union — the distinct-position count it once kept in place of one is gone
(gain#1118);
a **fragment score** because its rows deliberately overlap, so the union of
their spans counts neither fragments nor completeness in any way that
compares across resources (gain#1127). Its **fragments** are the honest
statistic and it keeps those.
_Avoid_: covered base, coverage depth (nothing here counts how many rows
span a position), breadth

**Fragment**:
A stretch of DNA mapped onto the reference genome — `(chrom, pos_begin,
pos_end)` — carrying its own characteristics: the scores a **fragment score**
attaches to it. An ATAC-seq fragment and a copy-number call are both
fragments; copy-number variants are the most common thing stored this way,
not the only thing (ADR 0003). A fragment score's table stores one fragment
per row, and that is the whole of the row's role — the fragment is the thing,
the row is how it is written down. Fragments are observations, not derived
runs, so they overlap, nest and duplicate freely: each is its own fragment,
and its length is its own span, `pos_end - pos_begin + 1`. That is the
deliberate opposite of a **segment**, which is *computed* by merging
equal-valued rows. Only a fragment score publishes fragment statistics — a
count and a **length record** of the fragments (gain#1544), in a file of their
own. Its **own** statistic since gain#1127:
it used to ride inside the covered-position one, which meant a fragment score
could not stop publishing covered positions without losing its fragment counts
too. Nothing publishes fragment *segments*, and nothing will: they would need
an exact run algebra fragments do not have, and no consumer question survives
that the fragment count and lengths cannot already answer (ADR 0020, amended
by gain#848 and closed by gain#926; a fragment score has no coverage to help
answer it either, since gain#1127).
_Avoid_: row (how a fragment is stored, not what it is — and every kind has
table rows), interval (the coordinates without the attached scores), CNV,
call, event (each narrower than the thing)

**Allele class**:
What an allele-score row's ref/alt pair is, classified VCF-anchored as one of
exactly five values — **substitution**, **insertion**, **deletion**,
**complex**, **other** (ADR 0020). Every pair classifies, so the five counts
sum to the row count. Alleles are upper-cased first; anything then outside
`ACGT` is **other**.
_Avoid_: variant type, allele type (the annotation layer's `Annotatable.Type`
is a different vocabulary, with `SMALL_INSERTION`/`SMALL_DELETION` spellings
and no **other**), effect

**Substitution**:
An allele class: strictly one reference base to one alternative base, the
identity pair included. Never a multi-base event — that is what keeps the 4×4
ref→alt matrix exact. Not to be confused with an allele score's
`substitutions` **mode** (`allele_score_mode`), which selects how a whole
resource is *read* — a property of the score, not a classification of any
one of its rows. It is opt-in: an `allele_score` reads in `alleles` mode
unless it says otherwise.
_Avoid_: SNV, SNP (both read as "one variant" rather than one class of row),
MNV (an MNV is **complex**)

**Insertion** / **Deletion**:
The two anchored allele classes: a single reference base the alternative
starts with, or its mirror image. Anchoring is strict — `AT→ATG` lengthens
but is **complex**, because its reference is not a single base. The length
is how many bases the alternative adds over the reference, *signed*:
positive for an insertion, negative for a deletion.
_Avoid_: indel (names the pair, not either class), small insertion, small
deletion (nothing here is classified by size)

**Complex**:
The allele class for everything the anchored rules do not match — MNVs and
unanchored indels alike — carrying both alleles' lengths rather than one
length. Those two lengths are published as a **complex grid**: a sparse
`(len_ref, len_alt) → count` map whose cells are *exact* lengths, each clamped
at 64, so a cell on the diagonal is an MNV of exactly that many bases (ADR
0020 as amended by gain#779). Not a **length record**: that holds one length
per item, clamped at 8192, and a grid of two lengths clamped that high would
be a field of white; and never the fixed log2 bins the charts are drawn on —
those would merge a 2→3 complex into the same cell as a 3bp MNV.
_Avoid_: other (a different class), MNV, substitution of length n, complex
histogram (it is a two-dimensional map, not a binned histogram)

**Length record**:
What a statistic stores about one group of lengths — a position score's
**segments**, a fragment score's **fragments**, an allele score's insertions
and its deletions: an exact `length → count` map clamped at 8192 (the key *at*
the clamp means "that long or longer") beside `count`, `sum`, `min` and `max`
taken on the unclamped lengths, so min, max and the mean stay exact however
far the tail runs and only a median landing past the clamp degrades — to a
floor, which the page prints as one. Stored once, for the whole resource: a
chromosome keeps its counts but not its length record; tabled on the info
page as count / min / max / mean / median; charted on the fixed log2
**ladder** derived from the map at render time, so picture and numbers cannot
drift (ADR 0020, amended by gain#1118, gain#1543, gain#1544 and gain#2433). A
statistics file built before its kind stored the record carries only the
count, and the page reads "not computed" for the lengths until the resource
is rebuilt.
_Avoid_: length histogram (the stored log2 ladder every kind has now left;
the ladder is what the *chart* is drawn on, not what is stored), length
distribution, indel lengths (one group, not the record)

**Other**:
The allele class for a ref/alt pair that does not parse as alleles: `N`, a
symbolic allele, `*`, an empty string, or a row whose table configures no
ref or alt column at all. Counted rather than dropped.
_Avoid_: unknown, invalid, unclassified, error (a row here is well-formed
data the classification declines to interpret, not a fault)

**Only score**:
The one score of a score resource that defines exactly one, whatever its
family: a bigWig, a one-column position score, a gene score with a single
column. It is what a histogram accessor reads when the caller names no score
id. A resource with several scores, or none, has no only score, and such a
call is refused with the ids it does define.
_Avoid_: default score (the default-annotation attribute, a different
choice), first score, primary score, implicit score

### Score tables

**Payload kind**:
What the last slot of a table's record (the `PAYLOAD` slot of the record
contract in `genomic_position_table/record.py`) holds, declared by each backend
as the class attribute `payload_kind` (a `PayloadKind` member): a **row** —
a raw tabular row whose cells a score addresses by column index or header
name (tabix, in-memory); a **variant** — a pysam variant and its INFO
proxies, whose score is an INFO field addressed by key (VCF); or the
**value** itself, the one score a bigWig carries, addressed by nothing. A
fact about the *format*, declared once on the backend and read by the score
layer, which routes every per-format decision on it (`PayloadKind`'s
docstring lists them). It is each backend's *own* declaration, never an
inherited one: the VCF backend subclasses the tabix one and yields a
different payload.
_Avoid_: score addressing (names the consequence, not the fact the table
owns), table kind / table type (the class hierarchy, which the VCF backend
shows is not the same thing), is_vcf / is_bigwig

### ann_data resources

**Data matrix**:
The `X` of an **ann_data resource** — the values, and effectively all of its
bytes. A **matrix-free read** never materialises it.
_Avoid_: the matrix, expression matrix (it is not always expression), counts

**Axis table**:
One of an ann_data resource's two per-axis tables — `obs`, one row per
observation (cell), and `var`, one row per variable (feature). These are what
the `describe_obs` / `describe_var` statistics summarise.
_Avoid_: annotation (reserved for variant annotation), metadata, cell table

**Describe statistic**:
The table of per-column summaries (count, mean, spread, extremes, quartiles,
most frequent value) of one table: a data_frame resource's table, or one
**axis table** of an ann_data resource. It is stored with the resource and
shown on its summary page. The same table gives the same describe statistic on
every machine that builds it.
_Avoid_: describe (unqualified), stats, summary

**Feature type**:
The value of an ann_data resource's `var["feature_types"]` — `Gene Expression`,
`Peaks`, `Antibody Capture`, … A resource may carry several. Decides what a
gene-expression-only read keeps.
_Avoid_: modality, assay (which is a **label** key here)

**Matrix-free read**:
A read that materialises a resource's **axis tables** and its shape, but never
its **data matrix**. What the statistics build uses; the reason its cost is the
sidecars rather than the matrix.
_Avoid_: lazy read (nothing is deferred — the matrix is never read), backed read
(that is h5ad's on-disk `X`, a different thing)

**Sidecar** (of a 10x resource):
One of the two non-matrix members of the matrix-market **triple** — the
barcodes and the feature table. The config names only the matrix, so the
sidecars are *resolved*, and they are statistics inputs: editing the barcodes
has to invalidate the build the way editing the matrix does.

**Triple layout**:
Which names a 10x **triple**'s three members carry. **Two independent axes,
and conflating them is what made an uncompressed CellRanger v3 resource
unreadable:**
- *generation* — v2 calls the feature table `genes.tsv` and it has no
  **feature type** column; v3 calls it `features.tsv` and it does. Decided by
  probing for `genes.tsv`, which is what scanpy itself does.
- *compression* — whether the members are gzipped. CellRanger v3 gzips them;
  STARsolo writes the same v3 layout in plain text.

A resource states its own layout, so it is resolved from the manifest and is
never a config key.
_Avoid_: "the v3 layout" for the compressed one specifically — that is a v3
layout that happens to be gzipped

**Feature-barcode matrix** / **probe-barcode matrix**:
The two kinds of 10x HDF5 (`10x_h5`) file, told apart by whether the features
carry a `gene_id` dataset. A feature-barcode file's **features** are measured
directly; a probe-barcode file's are probes, each *targeting* a gene, so the
gene id and the probe id are two different things and a read reports both.
**Every `10x_h5` resource we have is feature-barcode**, and gain's own reader
refuses the other kind rather than reading it (ADR 0014).
_Avoid_: calling either "the 10x h5 format" — the distinction is the whole
reason a read of one is not a read of the other

### Binning

**Track**:
One column of the `binning_tool` output matrix, or one **track attribute** of
a `tracks_annotator`. Row *j* of `/tracks` describes column *j* of
`/values`. A track belongs to one **entry**, named by its `entry_index`, and
has a `track_index` among the tracks of that entry. The file does not store a track name. The kind-specific part of a track
is its `entry_def`.
_Avoid_: series

**Selector**:
The `/tracks` field that picks a track within its resources: the score id of a
position-score track, the group of a fragment track. It is a column of the
`binning_tool` output, not a filter on resources. A filter on resources is a
**resource query**.
_Avoid_: group (for a position-score track), filter

**Track label**:
The display name of a **track**, returned by `track_labels` in
`gain.binning.h5_reader`. The file does not store it. The function builds it
from `resource_ids`, **selector** and `entry_def`. For a position-score
track the base is the resource id, or `<name>/<resource id>` when the entry has
a `name`. For a pooled fragment track the base is the `name`, or the resource
query when there is no `name`, followed by `:<selector>`. For an unpooled
fragment track the base is the resource id, or `<name>/<resource id>`,
followed by `:<selector>`. The label ends with `:<aggregator>` when
`entry_def` has an aggregator. Every **track** in a set of equal labels gets
`#<position>` appended, where the position is the row of the **track** in the
DataFrame.
_Avoid_: track name (the name of an entry is the optional `name` in
`entry_def`)

**Entry**:
One item of the `tracks` list of a run definition or of a
`tracks_annotator`. An entry names a **track kind** and the resources
that it reads, and it makes one or more **tracks**.
_Avoid_: track kind (the kind that reads an entry), binner, job, task

**Track kind**:
The kind of an **entry**, for example `position_score_tracks` or
`fragment_score_tracks`. A track kind reads the resources of an entry and
makes its **tracks**. The name of the kind without its `_tracks` suffix is the
`entry_type` of each of its tracks.
_Avoid_: binner, binner kind, binner type

**Group**:
The fragments that one fragment **track** reduces. The name of the group is
the **selector** of the track.
_Avoid_: class (a cell class is one source of groups), cluster

**Grouping**:
The rule that puts each fragment of an **entry** into a **group**. A *cell grouping* finds the group of the cell
barcode of the fragment in a cell metadata table. A *value grouping* uses the
value of a text score of the fragment as the group. A *constant group* puts
every fragment into one named group. When an entry gives no grouping, the
labels of its resources select a cell grouping or the constant group `all`.
The fragment score annotator does not group.
_Avoid_: classification, cell typing

**Contribution**:
What one fragment adds to its bin of a fragment **track**: the value of a
numeric score of the fragment, or a constant, which is 1 when the **entry**
gives none. The `value` key of an entry sets it.
_Avoid_: value (a score value is any value of a score), weight

**Fragment mode**:
The rule that decides which fragments reach a bin of a fragment **track**,
and how much each one weighs. `fragment_start` takes the fragments that start
in it. `fragment_length` takes the fragments that overlap it, each weighted by
the overlap in base pairs. `coverage_profile` takes the depth at each of its
bases, and an uncovered base adds the uncovered value. The fragment score
annotator has no fragment mode: it takes each overlapping fragment once. The
`mode` of an allele score annotator is a different setting.
_Avoid_: region mode, aggregate mode

### Task graph

**Task graph**:
A directed acyclic graph of **tasks** that GAIn's drivers build and a
**task executor** runs: the statistics build of `grr_manage`, the parallel runs of
`annotate_tabular` and `annotate_vcf`, and the binning tool.
_Avoid_: DAG, job graph, workflow

**Task**:
One node of a **task graph**: a function with its arguments, the tasks it
depends on, and the files it reads and writes. A script adds one with
`create_task`. A resource implementation builds one as a `TaskDesc` with
`make_task` and adds it with `add_task`.
_Avoid_: job, step, node

**Task executor**:
The object that runs a **task graph**, yielding each task as it completes.
GAIn ships three: sequential, process pool and dask.
_Avoid_: executor (unqualified), runner, scheduler, backend

**Task cache**:
The object a **task executor** asks whether a **task** must run or can be skipped,
and that records the outcome of each task. The file form keys on file
modification times; the no-op form runs every task.
_Avoid_: task status, task progress, flag files

**Task status directory**:
The directory a file **task cache** writes its records to, named by
`--task-status-dir`.
_Avoid_: task progress dir, cache dir, status dir

### Named clusters

**Cluster definition**:
The `type`, `params` and worker count that build one dask cluster for the
task graph. A file passed with `-c` holds one cluster definition without a
name.
_Avoid_: cluster config, cluster configuration

**Named cluster**:
A **cluster definition** stored under a name in the named cluster file and
selected by that name with `-N`.
_Avoid_: named dask cluster, cluster profile

## Relationships

- A **group repository** has one or more **children**; each child is a **GRR**,
  possibly another group.
- A **GRR** holds many **resources**; a **resource** carries zero or more
  **labels**.
- A **GRR** publishes at most one **search index**, whose **column vocabulary**
  is one column per **label** key plus the **non-label columns**.
- A **search term** may contain **column filters**, which bind it to one
  **column vocabulary**. A **resource query** contains **label clauses**, which
  bind it to nothing.
- A **search term** and a **resource query** conjoin when both are supplied.
- A **segment** merges touching-or-overlapping *equal-valued* rows of one
  **resource**'s table; a **covered position** is spanned by *any* row, values
  ignored. Segments are value-aware, coverage is not, and the two coincide
  only where no different-valued rows overlap. Both are **position score**
  statistics and neither other kind has either. An **allele score** has
  neither because its rows are points, so there is nothing to merge and
  nothing to union (gain#1118). A **fragment score** has neither because
  its rows overlap: merging them is not wanted, and unioning them measures
  nothing (gain#1127). What a fragment score has instead is **fragments**.
- The **regions** a contig is scanned in own the rows whose `pos_begin` falls
  inside them, and measure those rows whole. So the regions partition the
  contig's **fragments**, and every statistic that sums over rows is
  independent of how the contig was split. **Covered positions** ride the
  same partition: a union is additive across regions only when no two rows
  share a position, which is exactly the case for the one kind that is
  coverage-scanned (gain#1127, gain#1175).
- Every allele-score row has exactly one **allele class**, so the counts of
  **substitution**, **insertion**, **deletion**, **complex** and **other** sum
  to the row count. **Segments** and **covered positions** describe *where* a
  score holds data; allele classes describe *what* its rows are.
- A **coverage fraction** measures **covered positions** against a **contig
  universe** — every contig of the **resource**'s labelled reference genome, or
  failing that every contig its table declares. The universe is *not* the
  contigs the score touched, so the contigs of it with no **covered positions**
  are real and are reported together as the **untouched contigs**. A universe
  that cannot bound what it must yields no fraction at all: raw counts.
- An **ann_data resource** is a **resource** whose content is one **data matrix**
  and the two **axis tables** describing its axes; every row of `var` carries a
  **feature type**, and one resource may hold several.
- A **matrix-free read** yields the **axis tables** and the shape and nothing
  else. It is the only read the statistics build needs.

## Example dialogue

> **Dev:** "`-s 'assay_term_name: \"ATAC-seq\"'` works against encode but blows
> up on the group. Is the label missing from the other GRR?"
>
> **Maintainer:** "Careful — you're using a **column filter**, not a **label
> clause**. It reads the other child's **column vocabulary**, and that
> vocabulary has no `assay_term_name` column, so FTS5 rejects the whole
> expression as malformed. Nothing has been asked about labels yet."
>
> **Dev:** "So no resource over there carries the label?"
>
> **Maintainer:** "That doesn't follow either. A **search index** is a separate
> artefact from the resources — if it was published before a curator added the
> label, the resources serve it and the index has no column for it. 'No column'
> and 'no resource carries the key' are different claims."
>
> **Dev:** "And `-q '*[assay_term_name=\"ATAC-seq\"]'` returns 369 across the
> whole group."
>
> **Maintainer:** "Right, because a **label clause** is evaluated against
> `meta.labels`, and ADR 0007 made that independent of any **column
> vocabulary**. Same question, two spellings, and only one of them survives a
> group."

## Flagged ambiguities

- **"Searching by label" means two different mechanisms** — resolved: a **label
  clause** in a **resource query** (evaluated against `meta.labels`,
  vocabulary-independent) versus a **column filter** in a **search term**
  (evaluated against an index column that merely happens to be named after a
  label key, vocabulary-dependent). Only the first is portable across a
  **group repository**. See ADR 0007 and ADR 0012.

- **"The label is not present in this GRR" means three different things** —
  resolved, and they are not interchangeable:
  1. no resource in it carries the key;
  2. its **search index** has no column of that name;
  3. its index *predates* the label, so the resources serve it and the index
     does not.

  (2) does not imply (1) — that conflation was the gain#634 bug — and only (2)
  is what makes a **column filter** fail.

- **"The search failed"** — resolved: distinguish a filter *this GRR* cannot
  answer (a missing column, a missing index) from one *nobody* can answer (a
  malformed **search term**). Under ADR 0012 the first is a skipped **child**
  and the second is an error.

- **"Annotation" means two unrelated things once an ann_data resource is
  involved** — resolved: variant annotation (the pipeline, the annotators)
  versus an ann_data **axis table**. AnnData's own vocabulary calls `obs` and
  `var` annotations, which is where the collision comes from; in this repo only
  the first is *annotation*, and the second is an **axis table**. The `ann_data`
  implementation predates this entry and still says "annotation table" in
  places.

- **"The three SpliceAI backends" means two different sets**, resolved: the
  **SpliceAI backends** (`tensorflow`, `onnx`, `onnx-fused` and, since ADR 0047,
  `torch`, each a five-model ensemble inside the annotator) versus the three
  **inference runtimes** (TensorFlow, ONNX Runtime, PyTorch, each running one
  model alone).
  A GPU comparison of PyTorch, TensorFlow and ONNX Runtime compares runtimes
  (gain#2471).
