# 46. A resource kind validates with a pydantic resource config model

- **Status:** accepted
- **Date:** 2026-12-03
- **Issues:** [gain#893](https://github.com/iossifovlab/gain/issues/893) (the
  epic: the port from cerberus to pydantic);
  [gain#2569](https://github.com/iossifovlab/gain/issues/2569) (this record,
  the liftover chain and the shared parts);
  [gain#2572](https://github.com/iossifovlab/gain/issues/2572) (gene scores,
  decisions 9 to 11);
  [gain#2573](https://github.com/iossifovlab/gain/issues/2573) (position and
  fragment scores, decision 12);
  [gain#2574](https://github.com/iossifovlab/gain/issues/2574) (allele
  scores, decision 13); the other slices
  [gain#2570](https://github.com/iossifovlab/gain/issues/2570) and
  [gain#2571](https://github.com/iossifovlab/gain/issues/2571), and
  [gain#2575](https://github.com/iossifovlab/gain/issues/2575) (the removal of
  cerberus)
- **Amends:** [ADR 0031](0031-declaring-a-config-schema-obliges-a-type-to-run-it.md),
  decisions 1, 2 and 6, for the time of the port

## Context

Each validating resource kind runs its resource config through cerberus.
`ResourceConfigValidationMixin.validate_and_normalize_schema` runs the schema
of `get_schema()` and returns the normalized resource config. Epic gain#893
moves each kind to a pydantic resource config model, one kind in each slice.
The liftover chain is the first kind, because its schema is small. Every leaf
is a string or a mapping, and no field has a default.

Three terms apply here. A **resource config** is the content of the
`genomic_resource.yaml` of one resource. The **normalized resource config** is
the resource config after validation, with defaults filled in. A **resource
config model** is the pydantic model that validates the resource config of one
kind.

ADR 0031 says that a type that inherits the mixin runs its declared schema
(decision 1). It says that a type that validates through another vocabulary
does not inherit the mixin (decision 2). It also says that a content sweep of
the published resources comes before a type switches validation on
(decision 6). A port by slices conflicts with each of the three decisions.

## Decision

**1. A class declares a resource config model or a cerberus schema.** The
mixin has a class attribute `resource_config_model`. When a class sets it,
`validate_and_normalize_schema` runs the model. Otherwise it runs the schema of
`get_schema()`. Reason: `ScoreResource.__init__` validates for both gene
scores and genomic scores, and gain#2572 ports gene scores before the genomic
scores. A dispatch in the shared code lets one family run two paths.

**2. The implementation keeps the normalized resource config as a plain
dict**, from `model_dump(exclude_unset=True)`, not the model. Reason: the code
reads `self.config` as a dict, and the statistics hash of a score is built
from it. A key that the author left out stays out, and an explicit `null`
stays `null`, as with cerberus. A field with a default is the exception:
decision 13.

**3. The base model holds `type` and `meta` only.** `BaseResourceConfig` in
`gain.genomic_resources.resource_config_model` states the rules of
`get_base_resource_schema()`. The required `filename` is a separate part,
`RequiredFilename`, that a kind adds at the top level or to the model of a
nested block. Reason: not every kind has a file, and a position score needs
`filename` inside `table`.

**4. The models are strict.** Each model forbids unknown keys, except the
`meta` block, which keeps them. Reason: cerberus does no coercion, and a lax
model accepts configs that are refused today. An example is a YAML integer
where the schema wants a string.

**5. A refusal on the model path is `MalformedResourceError`**, with the
message prefix `Invalid configuration: <resource id>`. No
`pydantic.ValidationError` reaches the caller, and `cli_errors.py` does not
change. Reason: ADR 0031 decision 4 fixes one wording for every config
refusal.

**6. The log line of a refusal keeps the prefix of the schema path**,
`Resource <id> of type <type> has an invalid configuration.`, then the
location and the message of each pydantic error, for example
`filename: Field required`. Reason: an operator reads the same line for both
paths, and a test can pin it.

**7. The memo of gain#1059 answers both paths.** `CONFIG_VALIDATOR_CACHE`
keeps the normalized resource config of each resource and class, with
`document_for` and `remember_document`. On the cerberus path,
`validate_and_normalize_schema` builds a fresh `Validator` from `get_schema()`
for each call that the memo does not answer. Nothing keeps a schema or a
validator between calls
([gain#2586](https://github.com/iossifovlab/gain/issues/2586)). Reason: after
gain#2572, gain#2573 and gain#2574, only one kind stays on cerberus: the
enrichment backgrounds of gpf (until iossifovlab/gpf#1500). A `Validator` for
the position score schema takes 0.57 ms to build, and one validation with a
kept validator takes 1.21 ms. The validator cache then saves 0.57 ms for each of fewer than 100
resources, and its thread rules and tests are not worth that. The cost until
those slices merge is accepted: a walk of the 7,922 position scores of
grr_encode takes about 4.5 s more.

**8. A model states an `excludes` rule as one model validator.** The
validator runs before the fields and counts the keys of the input that the
rule names. It refuses the input when two or more of the keys are present, and
its message names the keys. The validator does not read the values. Reason:
cerberus checks the presence of a key, so today `filename` next to
`add_prefix: ""` is refused. The `chrom_mapping` block of gene models
([gain#2571](https://github.com/iossifovlab/gain/issues/2571)) is the first
rule of this kind. Its model, `ChromMapping` in
`gain.genomic_resources.chrom_mapping_config`, is shared with the `table`
block of genomic scores, because the two cerberus blocks are identical.

**9. An integer field refuses a bool.** A model states a cerberus
`integer` field as `StrictInt`. Cerberus accepts a bool in an `integer`
field, and the model refuses it. Gene scores are the first kind with this
difference: `label_rotation: true`, `displayed_values_count: true` and `true`
as an item of `value_order` are accepted by cerberus and refused by the
model. Reason: the maintainer chose the strict models of decision 4 over a
copy of a cerberus quirk. A bool in an integer field is a mistake of the
author. A check at triage of gain#2572 found no bool in these fields in the
27 published gene scores.

**10. A `number` field is an int or a float that keeps its type.** A model
states a cerberus `number` field as `StrictInt | StrictFloat`, the type
`ConfigNumber` of `gain.genomic_resources.score_config_model`. Reason:
cerberus `number` accepts an int or a float, refuses a bool and keeps the
type. A pydantic `float` turns `100` into `100.0`, and the histogram code
passes `number_of_bins` to `np.zeros`, which refuses a float. For the same
reason, the equivalence test and the comparison script compare the type of
each value, not only `==`, because `100 == 100.0`.

**11. A field with `allowed` values and `dependencies` rules on it becomes
a union of models, picked by that field.** The `histogram` of a score
definition is a union of three models, picked by `type`: `number`,
`categorical` and `null`. Each model holds only the keys of its type. The
model refuses a key under a type that does not list it. The
models live in `gain.genomic_resources.score_config_model`, because the
genomic scores of gain#2573 and gain#2574 use them too. Reason: the
maintainer chose the union in item 4 of the
[grilling decisions of 2026-12-03 on gain#893](https://github.com/iossifovlab/gain/issues/893#issuecomment-7371784888),
not in decision 4 of this record. The union states the `dependencies` rules as
types, and a reader sees the keys of each type in one class.

**12. An aggregator name matches a registered aggregator exactly.** The
`aggregator` of a score entry accepts the name of each aggregator of
`AGGREGATOR_CLASS_DICT`, or `name(...)` for a parametrized aggregator. The
model refuses a name with a trailing newline, for example `"count\n"` or
`"join(x)\n"`. Cerberus accepts these names. The type `AggregatorName` of
`gain.genomic_resources.genomic_score_config_model` states the rule, and it
reads the registry, so a new aggregator needs no edit of the model. Reason:
the regexes of `AGGREGATOR_SCHEMA` end in `$`, and in a Python regex `$` also
matches before a trailing newline. Nobody chose to allow the newline, and
gain#261 states the rule as an exact name. A sweep at triage of gain#2573
found no such name in the 10,777 published position and fragment score
configs. The same sweep found no bool in an integer field of these configs,
so decision 9 refuses none of them either.

**13. A model states a cerberus default in the model, and the normalized
resource config holds the default value.** A field with a cerberus `default`
uses `filled_default(default=...)` of
`gain.genomic_resources.resource_config_model`.
When the config leaves the key out or gives `null`, the model fills the
default before it validates the fields. The normalized resource config then
holds the key with the default value, as the cerberus path gives it. For
`merge_vcf_scores` of an allele score, an absent key and `null` both give
`False`. Reason: the code and the statistics hash read the normalized
resource config, and a plain pydantic default does not reach it, because
`normalize_with_model` dumps with `exclude_unset`. The maintainer chose no
deviation from cerberus here. A sweep at triage of gain#2574 found 37 of the
39 published allele score configs without `merge_vcf_scores`, 2 with `true`
and none with `null`. The model and cerberus can put a filled key at
different places in the top level. No hash reads the order of the top level.

### Amendments to ADR 0031

**Decisions 1 and 2.** The cerberus schema of a ported class stays in the
code until gain#2575, and production does not run it. The schema is the oracle
of the tests: a test runs each config of a table through both paths and
compares the results. A ported class inherits the mixin, although it
validates with pydantic. Reason: the equivalence test needs the old path, and
the dispatch of decision 1 lives in the mixin. gain#2575 removes the schemas
and cerberus.

**Decision 6.** The content sweep of a port runs after the merge, as the
operator's live run, and not before the change lands. The sweep is
`scripts/compare_resource_config_validation.py`. It reads each
`genomic_resource.yaml` under the given GRR directories and validates each
config of a ported kind both ways. It prints each difference and the count,
and it exits 0 only when the count is 0. Reason: the CI fixtures do not hold the config
shapes of the published GRRs. The sweep also needs the merged script on
piglet. The operator records the output on gain#893.

## Consequences

- Each later slice adds its kind to `PORTED_KINDS` in
  `gain.genomic_resources.resource_config_comparison`, sets
  `resource_config_model`, and adds a table to the equivalence test. The
  harness `assert_both_paths_agree` in `core/tests/small/genomic_resources/`
  runs one config through both paths.
- A kind has two statements of its rules until gain#2575. A change to the
  rules of a ported kind changes both, or the equivalence test fails.
- Decision 13 states defaults, and decision 8 states `excludes`. The
  allele score is the first kind with a default, `merge_vcf_scores`.
- The log line of a refusal on the model path names pydantic locations and
  messages, not the error dict of cerberus. A reader that parses the old
  dict sees a different text for a ported kind.
- A difference that the published GRRs hold and the CI fixtures do not is
  found only by the live run after the merge.
- The statistics hash of a genomic score serializes the normalized `table`
  block with `json.dumps`, so the order of its keys is part of the hash. The
  genomic score models dump their keys in the order of the config, as
  cerberus does. The comparison script does not compare the order.
