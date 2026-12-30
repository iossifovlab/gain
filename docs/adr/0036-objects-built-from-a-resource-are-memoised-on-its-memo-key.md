# 36. An object built from a resource is memoised on its memo key, through one `Memo`

**Status:** accepted
**Date:** 2026-10-06
**Issues:** [gain#938](https://github.com/iossifovlab/gain/issues/938) (this
record); [gain#912](https://github.com/iossifovlab/gain/issues/912) (root
resources collided in the resource memo, which put the config into
`get_memo_key()`); [gain#857](https://github.com/iossifovlab/gain/issues/857)
and [gain#1059](https://github.com/iossifovlab/gain/issues/1059) (the two
resource-keyed caches that deliberately do not follow this rule);
[gain#2655](https://github.com/iossifovlab/gain/issues/2655) (weak references for
liftover chains and gene models);
[gain#2808](https://github.com/iossifovlab/gain/issues/2808) (the
reference cycles that kept a closed pipeline);
[gain#2832](https://github.com/iossifovlab/gain/issues/2832) (a call waits only
for a build of its own key);
[ADR 0006](0006-resource-value-identity.md)

## Context

Before this record, four factories memoised an object they built from a resource
for the life of the process: `build_gene_models_from_resource`,
`build_gene_score_from_resource`, `build_gene_set_collection_from_resource` and
`build_liftover_chain_from_resource`. Two more memoised an object built from a
local file through a synthetic resource: `build_gene_models_from_file` and
`build_gene_set_collection_from_file`. The Decision states the lifetime that each
memo has now: gain#2655 changed it for liftover chains and gene models.

All six were written by hand, each as a module-level `dict`, a
`threading.Lock` (shared, in the gene-models and gene-set modules, between the
resource memo and the file memo) and the same "if the key is present return it,
otherwise build, store and return" body. The four resource memos keyed on
`GenomicResource.get_memo_key()`, which canonicalised the config with
`repr(_canonical_config(config))`; the two file memos keyed on
`json.dumps(config, sort_keys=True)` instead. Those are two spellings of one
thing, and the `json` one is the weaker: it raises on a bare date, which has no
JSON spelling, and on a number used as a key beside string ones, which cannot be
sorted. Both are legal in a parsed `genomic_resource.yaml`. The file memos'
configs are synthetic and cannot hold either today, so this was a latent
divergence, not a bug.

Meanwhile the rule for *what a cache over resources keys on* had been written
down three times, each time in a docstring beside the cache that departs from
it, and in the amendment to ADR 0006 — never in one place.

## Decision

**An object built from a resource is memoised on `get_memo_key()`** — the
resource's full id, its repository url and its canonical config. The reference
is strong and never evicted for gene scores and gene set collections, and weak
for liftover chains and gene models (see "Weak references for liftover chains
and gene models"). The config is in the key because a
resource at the repository root takes its whole meaning from it (gain#912); the
repository url is in it so that one resource reached through two repositories
is built once per repository. The key is finer than value identity
(ADR 0006), never coarser, so a miss costs a rebuild, not a wrong answer.

**An object built from a local file is memoised on the absolute file name plus
`config_memo_key()` of the synthetic config the factory builds.** That is the
same function `get_memo_key()` uses, so there is one spelling of "config → memo
key" for both. It lives in `gain.genomic_resources.memo`, beside the private
canonicalisation it wraps.

**The check → build → store sequence and its locks exist once**, in
`gain.genomic_resources.memo.Memo`. All six memos are `Memo` instances, three of
them of its subclass `WeakMemo`. A call waits only for a running build of its own
key (see "Which callers wait for a build"), so two callers racing on one key
build it once and receive the same object; a hit returns the stored object
itself (`is`). A `WeakMemo` makes that promise only while the program holds the
object. Each memo owns its own locks: the resource and file memos of one module
share none.

### Which callers wait for a build

**Amended in gain#2832.** Before, the build ran under the one lock of the memo,
so a call for a stored object waited for the build of any other object. The wait
was long for gene scores, because the constructor of `GeneScore` reads the whole
data file. The rule is now:

- A call for a stored object does not wait for a build.
- Builds of different keys do not wait for each other. The memo sets no limit on
  parallel builds. The memo of gene scores keeps every object, so a limit would
  lower only the temporary memory of the reads.
- A call for a key that another call builds waits for that build, and then
  returns its object.
- When a build raises, only its own caller gets the exception. A caller that
  waited then builds the object itself, because a failed read can succeed on the
  next call.

Each running build holds a lock of its key. The lock of the memo guards only the
mappings, and no build runs under it. The memo refers to the lock of a key
weakly, and only the calls for that key hold it. The entry, and its reference to
the key, thus go with the last call. A strong record of running builds would need
a cleanup on every exit path, and a missed one would keep a key or an exception
alive.

### Weak references for liftover chains and gene models

**Amended in gain#2655.** The chain memo (`_INMEMORY_CACHE`) and the two
gene-models memos (`_RESOURCE_CACHE`, `_FILE_CACHE`) are `WeakMemo` instances.
An entry stays while code outside the memo holds the object, and goes when the
last user drops it. The next build call builds the object again.

The reason is size. One loaded gene-models resource adds from 112 MiB (MANE 1.5)
to 2659 MiB (GENCODE 49 comprehensive ALL) to the process. A chain without a
block table adds from 39 to 483 MiB. A web backend that once opened a pipeline
kept these objects until it stopped, also after the pipeline left its cache.

Reference counts must release the object, with no run of the cyclic garbage
collector. Seven things had to change for that. gain#2655 changed the first
three, and gain#2808 added the last four:

- `Annotator.pipeline` is weak. A pipeline holds its annotators, so a strong
  reference back made a cycle.
- `GeneModelsImpl.get_statistics` caches on the instance. An `lru_cache` on the
  method belongs to the class and kept each instance with its gene models.
- `LRUPipelineCache.put_pipeline` holds a replaced pipeline until the new build
  under the same id ends, also when that build fails. A `Future` keeps its done
  callbacks, so the callback holds only a list, which it empties.
- `_run_redacting_url_credentials` deletes its local reference to the exception
  when it raises. The traceback of the exception holds the frame, so the local
  closed a cycle. The `StopIteration` at the end of each resource file ran this
  code, and the cycle kept the frames up to `AnnotationPipeline.open`. The `sync`
  function of `fsspec` also keeps the exception in its own frame, so each HTTP
  failure closed a second cycle. When the function rebuilds the exception, it
  clears the traceback of the original. When it raises the original, it clears
  the locals of the finished frames, and the traceback keeps its lines.
- `copy_resource_file` keeps the exception of a failed download only when no
  retry is left, and deletes the local when it raises. Before, a download that
  succeeded on a retry left the same cycle. It also clears the traceback of the
  exception before each retry, for the same `sync` frame. After the last attempt
  it clears only the locals of the finished frames, because the caller gets the
  exception. A failed publish needs this, because it does not pass
  `_run_redacting_url_credentials`.
- `_fetch_index_to_local` deletes its local reference to the converted exception
  when it raises. Before, a failed fetch of a remote index left the same cycle.
  It also clears the traceback of the original exception, for the same `sync`
  frame.
- `_load_annotator_factory_plugins` runs one `gc.collect()` after it loads the
  plugins. The first build of a process usually imports them, and third-party
  code, for example `pyparsing`, leaves exceptions in cycles during these imports.
  When a build ran the imports, the tracebacks kept its frames, and these frames
  held the first pipeline. This repo cannot change those cycles, so the collection
  removes them.

The collection runs when a process first loads the plugins, and not again after
that load. The first build usually loads them. The first call of
`get_available_annotator_types` or `register_annotator_factory` also loads them
when it comes before any build. The web editor calls
`get_available_annotator_types` in its requests, so an editor request can run
the collection. The plugin load has no lock, so parallel first loads can each run
one collection. Five parallel first builds ran three collections, and each took
at most 0.13 s.

The alternatives, and why each lost:

- *A count of users.* It needs a paired acquire and release in every annotator
  and command-line tool. One missed release keeps the object forever.
- *A size limit with LRU eviction.* The eviction of an object in use frees
  nothing, and the next build makes a second copy of up to 2.7 GB.
- *Annotators cleared in `close()`, in place of a weak `Annotator.pipeline`.* A
  web request can still read attributes of a closed pipeline.
- *`gc.collect()` after each close.* A full collection stops every thread of the
  backend while it walks the heap.
- *No hold in the pipeline cache.* Each edit of a temporary pipeline forces a
  new build, which could then load the same gene models again. That load took
  from 3 to 47 s.

The removal of a dead entry does not take the memo's lock. An object can die on
the thread that holds the lock, for example inside the predicate of `discard`,
and the lock is not reentrant.

### Two deliberate exceptions

- `GenomicScoreImplementation._REF_GENOME_CACHE` (gain#857) is keyed **weakly
  on the repository object**, then on genome id, and is not a `Memo`: a shared
  `ReferenceGenome` owns a backend whose `close()` any caller could trigger. Its
  reasoning is in its comment in `genomic_scores_impl/base.py`.
- `_ConfigValidatorCache` (gain#1059) is keyed **weakly on `GenomicResource`**
  by value: what it memoises is the normalisation of a config passed as an
  argument, not an object built from the resource. Its docstring in
  `resource_implementation.py` contrasts it with the four memos here, and
  ADR 0006's amendment records what it makes the resource dunders carry.

The annotation-config hashes (`_hash_params` in `annotation_config.py`) are not
memo keys at all — they hash annotator parameters for identity — and are out of
this rule's scope.

### Why it was scoped this way

The rule existed already; the original record consolidated the code that follows
it, without changing what any memo held or for how long. Eviction, a size bound
and weak references were each left out on purpose, as a behavioural decision of
its own. gain#2655 made that decision for chains and gene models only. The gene
score and gene set memos stay strong and unbounded.

The tests keep reaching the memos by their module names (`_FILE_CACHE`,
`_RESOURCE_CACHE`) through `Memo.clear()` and `len()`, and the gene-models test
conftest patches a fresh `WeakMemo` over each. A memo that captured its storage at
construction would have let a patched-in attribute go unnoticed while the tests
still passed; the factories therefore look the module attribute up at every
call. Each of the three isolation fixtures was checked by disabling it and
watching a test go red.

## Consequences

- There is one place to change how resource-built objects are cached, and one
  function to change how a config spells into a key. A change to
  `config_memo_key` now moves the keys of all six memos at once.
- A builder passed to `Memo.get_or_build` must not call back into the same memo.
  A call for the key that it builds waits for itself, because the lock of a key is
  not reentrant. Two builders that ask for the keys of each other wait for each
  other.
- A builder that raises stores nothing, as before.
- Parallel first builds of different objects each use memory at the same time.
- The gene score and gene set memos never evict. A long-lived process that builds
  from many distinct resources or files holds every result.
- A caller that drops a chain or gene models and builds them again pays for a
  second load, and receives a new object that is not loaded or open. Annotation
  does not pay: a pipeline holds its objects while it is open.
- An annotator does not keep its pipeline alive. `Annotator.pipeline` is `None`
  after the last holder of the pipeline drops it.
- The pickle state of an annotator holds the pipeline itself, because a weak
  reference does not pickle. A pickled or deep-copied pipeline gets annotators
  that point at the copy. Pickle the pipeline, not one annotator: an annotator
  that is unpickled alone has no holder for its pipeline, so its `pipeline` is
  `None`.
- A new strong reference cycle through an annotator, or a class-level cache of
  one, brings the retention back. The release tests turn the garbage collector
  off to catch it.
- The call that first loads the annotator plugins in a process pays for one full
  garbage collection. This call is usually the first build, but it can also be a
  call that lists or registers annotator types. In return, reference counts also
  free the first pipeline of a process.
- A release does not return all memory to the system. After the last reference
  to the 2659 MiB resource, 368 MiB stayed in the process.
