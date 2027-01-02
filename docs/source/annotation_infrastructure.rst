Annotation infrastructure
=========================

Annotation is a central step in genomic analysis. Sequencing and other genomic assays identify variants, 
positions, or regions, and annotation adds the biological and clinical context needed to interpret them. 
With annotation in place, these genomic inputs can be searched, filtered, and prioritized in a consistent and reproducible way.

GAIn is a flexible infrastructure for annotating variants, positions, and regions. 
Annotation is performed using a user-provided specification called an annotation pipeline.

Annotation pipelines
-----------------------

Annotation pipelines are YAML files with a defined structure: an optional 
preamble followed by an ordered list of annotators. For each annotator, the user 
specifies the annotator type, points to the required resources by ID, chooses the 
annotatable to operate on, sets any additional parameters as needed, and selects which 
attributes to emit in the output. 

To define an annotator, you simply start by declaring the annotator type 
from the available annotator types (e.g. ``effect_annotator``, ``gene_score_annotator``), 
and then specify the settings for that annotator type as a YAML dictionary. 
The exact settings depend on the annotator type. The typical structure of an annotator 
declaration is shown below.

.. code:: yaml

    - <annotator type>
      # annotator settings

Many annotators share a small set of common fields. 
``input_annotatable`` selects which annotatable object to use as input (by default, 
this is the annotatable read from the input file). For gene-focused annotators, ``input_gene_list`` 
specifies the gene list used to match annotatables to genes. An annotatable is the genomic 
object that annotators operate on. Some annotators produce a new annotatable 
(for example after liftover or allele normalization) that can be passed downstream 
to later annotators. 

Annotators typically specify the resources they use by fields 
like ``resource_id``, ``genome``, and ``gene_models``, depending on the annotator type.

Annotators typically have an attributes field which defines 
the attributes that will be added to the annotation by GAIn. 
If this is omitted then the default annotation specified in the resource is used.

The attributes section has the following minimal structure, which only specifies the source attribute in the resource:

.. code:: yaml

    attributes:
    - source: <source attribute>

attributes section has two optional fields. 

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Option
     - Description
   * - ``name``
     - Rename the resource attribute in the annotation output. 

       If not specified, the source attribute name is used.
   * - ``internal``
     - Compute the attribute without including it in the annotation output.

       This is useful when the attribute is required by a later annotator but is not needed in the final output.

       The default is ``false``. If set to ``true``, the attribute is computed but not written to the output.


Different annotator types have different configurations, and we will discuss them below. First, we will talk about the preamble section.


Preamble
-----------------------

In addition to the ordered list of annotators, an annotation pipeline 
config may include an optional ``preamble`` section. The preamble records 
high-level information about the pipeline that is useful for human readers 
and documentation tools.

A key preamble field is ``input_reference_genome``. Many resources are reference-genome-specific, 
so declaring the genome once allows annotators to reuse it without repeating the 
same setting throughout the pipeline. If an annotator specifies its own genome, 
that value overrides the preamble's ``input_reference_genome``.

When a preamble is present, annotators must be listed under the ``annotators`` key. 
Below is an annotation pipeline draft that includes a preamble section. 

.. code:: yaml

    preamble:
      summary: my_summary
      description: my_description
      input_reference_genome: my_genome
      metadata:
        author: my_name
        customField: "Any arbitrary key/value pairs can go here."
        customNestedDictionary:
          key1: value1

    annotators:
    - position_score_annotator: 
        resource_id: <position score resource ID>
        attributes:
        - source: <source_score_attribute>
          name: <renamed_score_attribute>



Annotators
------------------------

Annotators are the individual components that make up an annotation pipeline. 
Each annotator takes an input object (an annotatable, such as the annotatable read from 
the input file, or a derived annotatable produced by an earlier annotator), uses 
one or more resources and settings, and produces outputs in the form of annotation 
attributes and, in some cases, a new annotatable for downstream use. For that reason, 
annotators are best understood by what they consume (which annotatable or gene list 
they operate on) and what they produce (annotation attributes, gene context, or a 
transformed annotatable).

In the sections below, we group annotators by their role in the pipeline: 
score-based annotators, effect annotators that derive 
gene and transcript context, annotators that produce new annotatables for downstream 
annotation, gene set annotators for set membership, and plugin-based annotators such as SpliceAI.

Score annotators
^^^^^^^^^^^^^^^^^^^^^

Score annotators attach values from score resources to each input annotatable 
and emit them as annotation attributes. In some cases, a single annotatable can match 
multiple score records (for example due to overlapping intervals or multi-base events). 
Aggregators define how these multiple values are combined into a single output value.
The available aggregators are:

- ``mean``, ``median``, ``max``, ``min``, ``sum``, ``product`` — numeric only (``int`` or ``float``).
  ``max``, ``min``, ``sum`` and ``product`` keep the score's own type: an ``int`` score sums to an ``int``,
  and the ``max`` of an ``int`` score is an ``int``.
  A ``product`` past the float range (about 1.8e308) saturates to ``inf`` or ``-inf``, by the sign
  of the exact product, also for an ``int`` score. A ``product`` that holds a ``0`` is ``0``.
  The running product decides the result, as in repeated multiplication: once it passes the float
  range it stays saturated, and once it underflows it stays ``0``. The result therefore depends on
  the order of the values.
- ``mode``, ``count``, ``concatenate``, ``join(separator)``, ``most_common(k)``, ``list``, ``bool``, ``value_count`` — applicable to any value type.

``join`` accepts a separator parameter, e.g. ``join(,)`` or ``join(;)``.
``most_common`` requires a positive integer ``k`` and gives a list of the ``k``
most frequent values, most frequent first. A tie keeps the order in which the
values first appeared. For example, ``most_common(2)`` folds the values ``b``,
``a``, ``b``, ``c``, ``a``, ``b`` into ``[b, a]``.
The ``aggregator`` field accepts either the string form (``join(,)``) or a dict
(``{aggregator_type: join, parameters: [","]}``), both are equivalent.

An aggregator can receive no values: the region matches no score record, or
every matched value is NA. The table below gives the value that each
aggregator answers in that case.

.. list-table::
   :header-rows: 1

   * - Aggregator
     - Answer for no values
   * - ``mean``
     - ``None``
   * - ``median``
     - ``None``
   * - ``max``
     - ``None``
   * - ``min``
     - ``None``
   * - ``sum``
     - ``None``
   * - ``product``
     - ``None``
   * - ``mode``
     - ``None``
   * - ``concatenate``
     - ``None``
   * - ``join(separator)``
     - ``None``
   * - ``count``
     - ``0``
   * - ``list``
     - ``[]``
   * - ``most_common(k)``
     - ``[]``
   * - ``value_count``
     - ``{}``
   * - ``bool``
     - ``False``

Every one of these names is equally available as a resource-level default —
``aggregator`` on a score in a ``genomic_resource.yaml`` — with one
difference: a resource configures its aggregator by the **string form
only**. The dict form is a pipeline-configuration spelling.

position_score_annotator
************************

A ``position_score_annotator`` adds locus-level context to each annotatable by looking up values from a position score resource at 
the annotatable's genomic coordinates. Position score resources assign per-base metrics to fixed genomic positions independent of 
the observed allele, providing signals such as evolutionary conservation or functional constraint (for example, phyloP and phastCons).

A minimal ``position_score_annotator`` configuration is shown below. 
This annotator looks up the value of the source attribute from the specified position score resource and adds it to the annotation output as an attribute with the same name.

.. code:: yaml

    - position_score_annotator:
        resource_id: <position score resource ID>
        attributes:
        - source: <source_score_attribute>

An annotatable may overlap multiple positions or intervals in
the underlying score resource (for example, an INDEL spans
multiple bases). In these cases, the annotator combines the
matched values using a single aggregation setting, ``aggregator``.
If no ``aggregator`` is specified in the attribute configuration, the annotator uses the
score's default aggregator from the resource definition (which defaults to ``mean`` for
numeric scores and ``list`` for string scores).
The example below uses an ``aggregator`` and also renames the output attribute to ``renamed_score_attribute``.


.. code:: yaml

    - position_score_annotator:
        resource_id: <position score resource ID>
        attributes:
        - source: <source_score_attribute>
          name: <renamed_score_attribute>
          aggregator: <aggregator>

A region may also contain positions the score resource does not cover, and
positions it covers with an NA value. By default these contribute nothing:
every aggregator skips them, so the ``mean`` of a CNV is the mean over its
covered positions alone. Set ``none_value_replacement`` on the attribute to
make them count instead — each such position contributes the replacement,
weighted like any other position, so a CNV's ``mean`` phastCons treats every
uncovered base as the replacement value.

.. code:: yaml

    - position_score_annotator:
        resource_id: <position score resource ID>
        attributes:
        - source: <source_score_attribute>
          aggregator: mean
          none_value_replacement: 0.0

The replacement must be of a type the score can mean — an integer for an
``int`` score, an integer or a float for a ``float`` score, a string for a
``str`` score, a boolean for a ``bool`` score, with ``true``/``false``
deliberately *not* accepted as numbers. A replacement of the wrong type is
refused when the pipeline is loaded, not when the first region reaches it. A
score resource may declare the parameter in its ``default_annotation``, in
which case a pipeline attribute that names its own value overrides it, and an
explicit ``none_value_replacement: null`` turns it off.

Like ``aggregator``, ``none_value_replacement`` applies only where values are
actually aggregated over a region. Three kinds of annotatable never reach that
fold and are unaffected by it, answering as they would with no replacement
configured:

* a substitution, which reads a single position;
* an annotatable on a chromosome the score resource does not carry;
* an annotatable longer than the annotator's ``region_length_cutoff``
  (15 000 000 bp by default), which is declined before it is read. Note that
  this is the case for very large CNVs — raise ``region_length_cutoff`` on the
  annotator if such a CNV is to be annotated at all.

**region_length_cutoff**

The optional ``region_length_cutoff`` parameter caps how long an annotatable may be
before the annotator declines to read it, which keeps a single very long annotatable
from turning into a very expensive region query. An annotatable longer than the
cutoff is answered with empty values for every attribute, without the score file
being read at all; the default is 15 000 000 bp. The annotator logs one warning for
each such annotatable, naming its length and the cutoff, so a declined annotatable
can be told apart from one with no scores in the log, though not in the output.
An annotatable of exactly the cutoff length is read.

Over a long region, the ``list``, ``join``, ``concatenate`` and ``most_common``
aggregators answer one element for each record they fold, so their output grows
with the region; use a summary aggregator such as ``max``, ``mean`` or ``count``
for long regions.

.. code:: yaml

    - position_score_annotator:
        resource_id: <position score resource ID>
        region_length_cutoff: 1000000

A value that is not a whole number, or one below zero, is refused when the pipeline
is loaded. Quoting is safe: ``region_length_cutoff: "1000000"`` means the same cutoff
as ``1000000``, which is what lets the value be typed into the annotation editor's
form.


allele_score_annotator
************************

An ``allele_score_annotator`` adds allele-level context to each annotatable by looking up values from an allele score resource for a 
specific REF→ALT change (and, in some cases, local sequence context). Allele score resources capture signals such as predicted variant impact 
(for example, CADD, AlphaMissense, MPC), population-level evidence like allele frequency (for example, gnomAD), and curated clinical assertions (for example, ClinVar).

A minimal ``allele_score_annotator`` configuration is shown below:

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        attributes:
        - source: <source_score_attribute>

The ``allele_score_annotator`` operates in one of two modes, selected by the ``mode`` parameter:

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Mode
     - Description
   * - ``allele`` (default)
     - Performs an exact ``chrom/pos/ref/alt`` lookup for a ``VCFAllele`` the resource keys as a line of its own, and aggregates over its span otherwise.

       Which alleles those are is the resource's ``allele_score_mode``: on an ``alleles`` resource every ``VCFAllele`` is matched exactly; on a ``substitutions`` resource only a substitution is, and an insertion, deletion or complex allele is aggregated over the bases it covers, as in ``region`` mode, subject to ``region_length_cutoff``. Other annotatable types always use ``region`` mode.
   * - ``region``
     - Finds all allele lines that overlap the annotatable's span and aggregates their scores.

       This mode works with any annotatable type, including ``VCFAllele``, ``Region``, and other interval-based annotatables.

In ``region`` mode, the ``aggregator`` attribute parameter controls how multiple matched values are combined. If no ``aggregator`` is specified in the attribute configuration, the annotator uses the score's default ``aggregator`` from the resource definition (which defaults to ``max`` for numeric scores and ``list`` for string scores). A ``bool`` score has no default; an attribute over one that names no ``aggregator`` is refused when the pipeline is loaded, in either mode, because a CNV or a region takes the region path whatever the mode. The region is reduced by the score itself in one streaming pass, so its memory cost does not grow with the number of allele lines it holds.

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        mode: region
        attributes:
        - source: <source_score_attribute>
          name: <renamed_score_attribute>
          aggregator: <aggregator>

**allele_filter**

The optional ``allele_filter`` parameter restricts which allele lines are considered before aggregation. Lines that do not satisfy the expression are skipped entirely, as if they were absent from the resource.

The filter expression supports the comparison operators ``>``, ``>=``, ``<``, ``<=``, ``==``, ``!=`` and ``in``, combined with ``not``, ``and`` and ``or``. Operands are either score column names (resolved per line), numeric literals (integers, decimals, and negative values are all supported), or double-quoted string literals.

A score column name is made of letters, digits and the symbols ``_@#$%^&*+``, and may begin with a digit (for example, ``1000G``) — so names such as ``GERP++_RS`` can be filtered on. The three characters ``(``, ``)`` and ``!`` are punctuation of the filter language itself and cannot appear in a name, even where a resource defines a score whose id contains one.

``not`` binds tightest, then ``and``, then ``or``, so ``A or B and C`` means ``A or (B and C)`` and ``not A and B`` means ``(not A) and B``. Parentheses override that grouping:

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        allele_filter: (AF < 0.001 or AF > 0.999) and not QUAL < 30
        attributes:
        - source: <source_score_attribute>

Further examples of the parameter in use:

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        allele_filter: AF > 0.0000001
        attributes:
        - source: <source_score_attribute>

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        allele_filter: AF > 0 and AF < 0.01
        attributes:
        - source: <source_score_attribute>

The ``in`` operator is a containment test: ``<left> in <right>`` keeps a line when the left operand is contained in the right one. For string-valued score columns this is a substring test, so ``"pathogenic" in CLNSIG`` keeps every line whose ``CLNSIG`` value contains ``pathogenic``. Either operand may be a score column or a string literal, so ``CLNSIG in "pathogenic"`` is also valid and tests the containment the other way around.

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        allele_filter: '"pathogenic" in CLNSIG'
        attributes:
        - source: <source_score_attribute>

Note the YAML quoting in that example: the expression is wrapped in single quotes so that the double quotes around the string literal reach the filter parser.

A string literal must be a single word — letters, digits, ``_`` and the symbols ``!@#$%^&*()+`` are accepted, while spaces, ``.``, ``,``, ``-`` and ``/`` are not. A value such as ``Pathogenic/Likely_pathogenic`` therefore cannot be written as a literal; match a substring of it instead.

Every name in the expression must be a score the resource defines. A name it does not define fails the pipeline as it is built, listing the names that would have worked, rather than misbehaving once per annotated line.

A line that carries no value for a score named in the expression — an NA cell, or ``nan`` — does not satisfy a comparison against it: that comparison is false, and the line can still be kept by the other side of an ``or``.

That applies to every comparison, including ``!=``: a line carrying no ``AF`` is not kept by ``AF != 0.5``, because the comparison cannot speak about a value that is not there. ``not`` is different — it negates the answer a comparison gave, so ``not (AF == 0.5)`` *does* keep that line. ``AF != 0.5`` and ``not (AF == 0.5)`` agree on every line that carries a value and disagree on every line that does not; pick the one that says what you mean about absent data.

**allele attribute**

In addition to score columns, ``source: allele`` is a virtual attribute that returns the matched allele keys as a list of ``chrom:pos:ref:alt`` strings. It lists more than one key only when the annotatable is aggregated over a region -- in ``region`` mode, for a non-``VCFAllele`` annotatable, or for an allele other than a substitution on a ``substitutions`` resource -- where multiple alleles can be matched. The keys are distinct and come in the order the lines were first met -- the resource's own genomic order. A line whose reference or alternative is absent contributes a bare ``chrom:pos`` key.

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        mode: region
        attributes:
        - source: allele

An ``aggregator`` on ``source: allele`` reduces the allele keys, not the lines: ``count`` answers the number of distinct alleles, and ``join(;)`` answers one string of the keys. It reduces the keys in both modes. When the lines are there but ``allele_filter`` rejects all of them, a region fold or an exact match on an ``allele_multiplicity: many`` resource lets the aggregator answer for no keys, so ``count`` answers ``0``. When no line is selected at all, the value is empty. A numeric-only aggregator such as ``max`` is refused when the pipeline loads.

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        mode: region
        attributes:
        - source: allele
          aggregator: count

The optional ``include_attributes`` parameter appends one or more score values to each allele key. The included attributes are joined with ``,`` and the resulting string is appended to the allele key with a ``:`` separator, producing entries of the form ``chrom:pos:ref:alt:attr1,attr2``. Each value is spelled as annotation output spells it: a ``bool`` score appends ``yes`` or ``no``, and a score with no value appends nothing, so a false flag and a missing one are two different keys. This is useful for returning both the allele identity and its associated scores in a single field. Every id named here must be a score the resource defines; an unknown one fails the pipeline as it is built, listing the ids that would have worked.

.. code:: yaml

    - allele_score_annotator:
        resource_id: <allele score resource ID>
        mode: region
        attributes:
        - source: allele
          include_attributes:
          - AF
          - AC

**region_length_cutoff**

An ``allele_score_annotator`` takes the same optional ``region_length_cutoff`` as a
``position_score_annotator``, with the same 15 000 000 bp default and the same meaning:
an annotatable longer than the cutoff is answered with empty values rather than read,
and the annotator logs a warning. Every region fold is subject to the cutoff: a
region, a CNV, a VCF allele in ``region`` mode, and a VCF allele that the resource
does not match exactly in ``allele`` mode. An exact match is not a fold, so a VCF
allele that the resource matches exactly is never subject to the cutoff.


gene_score_annotator
************************

A ``gene_score_annotator`` adds gene-level context by attaching per-gene metrics to an 
annotatable after it has been mapped to one or more genes. Gene score resources summarize 
properties such as constraint, intolerance, and gene size, and are typically keyed by 
stable gene identifiers (for example, HGNC). Common examples include pLI and LOEUF, which 
reflect a gene's intolerance to loss-of-function variation, as well as scores based on gene 
length or disease association.

Unlike position and allele score annotators, a gene score annotator requires a gene 
list in the annotation context. The gene list is provided via ``input_gene_list`` and is 
typically produced by an upstream effect annotator (for example, ``gene_list`` or ``LGD_gene_list``). 
If the requested gene list is not present, the annotator cannot match annotatables to genes.

An example ``gene_score_annotator`` configuration is shown below:

.. code:: yaml

    - gene_score_annotator:
        resource_id: <gene score resource ID>
        input_gene_list: <gene list to use>
        attributes:
        - source: <source_score_attribute>
          name: <renamed_score_attribute>
          aggregator: <aggregator>


The ``aggregator`` setting controls how gene score values are combined when an annotatable
maps to multiple genes in the selected gene list. If no ``aggregator`` is specified, values
from multiple genes are returned as a list.



.. _effect-annotators:

Effect annotators
^^^^^^^^^^^^^^^^^^^^^

Effect annotators interpret each annotatable in the context of a gene model and report the 
predicted functional consequence (for example, missense, synonymous, or loss-of-function) 
along with the affected genes and transcripts. Unlike score-based annotators, which attach 
values from external resources, effect annotators derive annotation context directly from 
the annotatable and the gene models. Effect annotators require a gene models resource. 
The reference genome can be specified explicitly or inferred from the gene models 
configuration or the pipeline preamble.

Effect annotators also produce gene lists and effect summaries that can be consumed by 
downstream gene-based annotators (for example, gene scores and gene sets via ``input_gene_list``). 
GAIn provides two effect annotators: ``effect_annotator``, which evaluates a specific 
variant change and can emit detailed transcript-level output, and ``simple_effect_annotator``, 
which uses a simplified scheme that emphasizes position-based classification.


effect_annotator
************************

The ``effect_annotator`` predicts the functional consequence of a variant annotatable with respect to 
protein-coding transcripts (for example, missense, synonymous, LGD) using the provided gene models. 
It can emit both high-level summaries (such as the worst effect) and more detailed per-gene and 
per-transcript outputs.

A minimal ``effect_annotator`` configuration is shown below:

.. code:: yaml

    - effect_annotator:
        gene_models: <gene models resource ID>
        genome: <reference genome resource ID>

The ``genome`` field is optional. If it is not provided, the annotator resolves the reference genome in the following order:

  | **1. genome** specified in the annotator configuration
  | **2. reference_genome** label in the configured gene_models resource
  | **3. input_reference_genome** from the pipeline preamble

Step 2 is skipped when the label is *present but unusable* — a ``reference_genome``
whose value cannot be a resource id is read as no label at all and reported, so
resolution falls through to step 3. Fix the offending resource rather than relying
on the fall-through. A resource that simply declares no ``reference_genome`` is not
a mistake and is not reported. The rule for what such a label may hold is stated
once, for all three resource-naming labels, in
:doc:`Genomic resources and repositories <grr>`.


The ``effect_annotator`` can emit the following attributes:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Attribute
     - Description
   * - ``worst_effect``
     - The worst effect across all transcripts.

       Default: yes.
   * - ``worst_effect_genes``
     - Comma-separated list of genes with the worst effect.

       Default: yes.
   * - ``gene_effects``
     - Effect types for each gene.

       Default: yes.
   * - ``effect_details``
     - Effect details for each affected transcript.

       Default: yes.
   * - ``gene_list``
     - List of all affected genes.

       Internal; default: yes.
   * - ``worst_effect_gene_list``
     - List of genes with the worst effect.

       Internal; default: no.
   * - ``genes``
     - Comma-separated list of affected genes.

       Default: no.
   * - ``<effect>_genes``
     - Comma-separated list of genes with a specific effect type.

       Default: no.
   * - ``<effect>_gene_list``
     - List of genes with a specific effect type.

       Internal; default: no.


Gene list attributes (``gene_list``, ``worst_effect_gene_list``, and ``<effect>_gene_list``) support
aggregation. By default they are emitted as Python lists; supply an ``aggregator`` to collapse them
into a single string, for example:

.. code:: yaml

    - effect_annotator:
        gene_models: <gene models resource ID>
        attributes:
        - gene_list
        - source: gene_list
          name: genes
          aggregator: join(,)

The ``effect_annotator`` example below uses the `MANE 1.5 gene models <https://grr.iossifovlab.com/hg38/gene_models/MANE/1.5/index.html>`_ in the IossifovLab GRR.
Since this gene models resource already specifies its reference genome via its configuration labels,
the genome field is not required in the annotator configuration.
The example also renames ``worst_effect`` to ``MANE_1.5_worst_effect``.

.. code:: yaml

    - effect_annotator:
        gene_models: hg38/gene_models/MANE/1.5
        attributes:
        - source: worst_effect
          name: MANE_1.5_worst_effect

**region_length_cutoff**

The ``effect_annotator`` takes the same optional ``region_length_cutoff``, with the
same default of 15 000 000 bp as the score annotators. An annotatable longer than the
cutoff is not resolved against the gene models at all. It is reported as ``CNV-`` or
``CNV+`` if it is a large deletion or duplication and ``unknown`` otherwise, with its
length and an empty gene list, so the answer says the annotatable was too long rather
than that it hit nothing.

.. code:: yaml

    - effect_annotator:
        gene_models: hg38/gene_models/MANE/1.5
        region_length_cutoff: 20000000

A value that is not a whole number, or one below zero, is refused when the pipeline is
loaded, and quoting is safe, exactly as for the score annotators.

**promoter_len**

The optional ``promoter_len`` parameter is the length, in bases, of the promoter window
of a transcript. The default is ``0``, and ``0`` turns promoter calls off.

.. code:: yaml

    - effect_annotator:
        gene_models: hg38/gene_models/MANE/1.5
        promoter_len: 100

A whole number that is not negative is accepted, and quoting is safe:
``promoter_len: "100"`` means the same as ``promoter_len: 100``. Any other value is
refused when the pipeline is loaded.

The window is the ``promoter_len`` bases upstream of the first exon of the transcript,
on the strand of the transcript. It is measured from the start of the transcript, not
from the start codon. The near base of a variant is the base of the variant that is
closest to the transcript. A near base at distance ``promoter_len`` is inside the
window. A near base at distance ``promoter_len + 1`` is outside it.

A variant inside the window gets the effect type ``promoter``. The ``effect_details``
attribute reports the distance of the near base as ``dist_from_5utr``. The base next to
the exon has distance 1, on both strands. A variant with any base inside an exon gets no
``promoter`` effect, and the other effect checkers decide its effect.

When the worst effect is chosen, ``promoter`` ranks above only ``non-coding-intron``,
``unknown``, ``intergenic`` and ``no-mutation``. A variant that is in the promoter of
one gene and in the body of another gene reports the effect in the body as the worst
effect. The ``promoter`` effect type belongs to none of the effect groups, such as
``LGDs`` or ``coding``.


simple_effect_annotator
************************

The ``simple_effect_annotator`` assigns a coarse, position-based classification to each annotatable 
using the provided gene models. Conceptually, it first separates loci into broad 
categories such as intergenic vs genic, and then refines genic loci into coding and several 
noncoding classes (as in the scheme shown below, reproduced from `PMID: 34471188 <https://pmc.ncbi.nlm.nih.gov/articles/PMC8410909/>`_). Unlike 
effect_annotator, which evaluates the specific REF→ALT change, the simple effect annotator 
emphasizes where the locus falls relative to gene structure.


.. figure:: figures/event_types_simpleeffect.png
  :scale: 50 %
  :align: center

  Event types defined by the ``simple_effect_annotator``.


A minimal ``simple_effect_annotator`` configuration is shown below:

.. code:: yaml

    - simple_effect_annotator:
        gene_models: <gene models resource ID>

The output fields follow the same general pattern as ``effect_annotator`` (for example,
a “worst” class plus affected gene lists), but the effect labels reflect this simplified,
location-focused scheme. Gene list attributes support aggregation via ``aggregator`` in
the same way as ``effect_annotator``.


Transforming annotators
^^^^^^^^^^^^^^^^^^^^^^^

Transforming annotators produce a new annotatable derived from the input, rather than  
adding annotation attributes. They take an annotatable, 
apply a transformation such as liftover, allele normalization, or chromosome renaming, and emit 
a new annotatable that can be passed downstream to later annotators via ``input_annotatable``. 
These annotators are commonly used to reconcile differences in reference genome, coordinate 
conventions, or chromosome naming before running additional annotation steps.


liftover_annotator
************************

The ``liftover_annotator`` maps an annotatable from one reference genome to another using a liftover chain.
Its primary output is a new annotatable in the target reference genome. By default, 
this annotatable is named ``liftover_annotatable`` and can be passed to downstream annotators via 
input_annotatable. 

The attributes section is used to rename the produced annotatable (and optionally mark 
it as internal), rather than to select score fields from a resource. A typical configuration 
is shown below. Here, the lifted-over annotatable is renamed to ``T2T_annotatable`` and marked as 
internal so it can be used downstream without appearing in the final output.

.. code:: yaml

  - liftover_annotator:
      chain: liftover/hg38_to_T2T
      source_genome: hg38/genomes/GRCh38.p14
      target_genome: t2t/genomes/t2t-chm13v2.0
      attributes:
      - source: liftover_annotatable
        name: T2T_annotatable
        internal: true

The ``source_genome`` and ``target_genome`` fields are optional. If they are not provided, 
the annotator attempts to infer them from the liftover chain resource configuration (via 
``source_genome`` and ``target_genome`` labels in the chain resource's meta section).


normalize_allele_annotator
**************************

The ``normalize_allele_annotator`` converts a variant annotatable to a canonical allele representation using 
the normalization algorithm described `here <https://genome.sph.umich.edu/wiki/Variant_Normalization>`_. 
It produces a new annotatable named ``normalized_allele``, which can be passed downstream via 
``input_annotatable``. This is commonly used before running ``allele_score_annotator``\ s, to ensure lookups match the allele representation used by the underlying resources.

As with liftover, the attributes section is used to rename the produced annotatable 
(and optionally mark it as ``internal``). A typical configuration is shown below:

.. code:: yaml

    - normalize_allele_annotator:
        genome: hg38/genomes/GRCh38-hg38
        attributes:
        - source: normalized_allele
          name: hg38_normalized_annotatable
          internal: true

This annotator does not require a resource and can be used with no specifications as follows. 
In this case, the output annotatable is named ``normalized_allele`` and is marked as internal, 
so it is not included in the annotation output.

.. code:: yaml

    - normalize_allele_annotator


chrom_mapping
************************

The ``chrom_mapping`` annotator rewrites chromosome (contig) names to match a different 
naming convention. This is useful when a score resource, gene models, or an input file uses 
contig names that do not match the reference genome (for example, with or without a chr prefix, 
or with assembly-specific contig labels).

The annotator produces a new annotatable named ``renamed_chromosome``, which can be passed 
downstream via ``input_annotatable``. By default, this output is treated as an internal attribute, 
since it is primarily used as an intermediate annotatable rather than a final annotation field.

The annotator supports two common modes: prefix rewriting and explicit name mapping. This 
example removes the chr prefix from contig names (for example, chr1 → 1). 


.. code:: yaml

    - chrom_mapping:
        del_prefix: chr
        attributes:
          - source: renamed_chromosome
            internal: true


This example rewrites specific contig names using an explicit mapping table (for example, 1 → chr1 and MT → chrM). This is useful when the naming differences are not just a simple prefix change.

.. code:: yaml

    - chrom_mapping:
        mapping:
          "1": chr1
          "2": chr2
          "X": chrX
          "Y": chrY
          "MT": chrM


fragment_score_annotator
^^^^^^^^^^^^^^^^^^^^^^^^

``fragment_score_annotator`` reports genomic *fragments* -- intervals carrying attributes --
that overlap each input locus. A fragment score resource stores those intervals together with
optional associated fields (for example type, frequency, or dataset labels), and during
annotation GAIn performs an interval overlap query at the annotatable's genomic coordinates to
retrieve matching fragments.

Copy-number variants are the most common thing to store this way, which is why the resource type was once called ``cnv_collection`` and the annotator ``cnv_collection_annotator``. Nothing about either is specific to copy number.

.. note::

    **The older names still work, but they are deprecated and will stop being accepted in GAIn**
    ``2027.1.0``. ``cnv_collection_annotator`` is still accepted as an
    annotator name, ``type: cnv_collection`` is still accepted as a resource type, and
    ``cnv_filter:`` is still accepted as the filter parameter -- each one now logs a warning
    naming where it was written and what to write instead. Rewrite them to ``fragment_score``,
    ``fragment_score_annotator``, ``type: fragment_score`` and ``fragment_filter:``.

    Do not configure both ``fragment_filter:`` and ``cnv_filter:`` on one annotator -- they are
    two spellings of one parameter, and GAIn refuses the pipeline rather than pick one.

A ``fragment_score_annotator`` can be used with a minimal configuration. If you omit the ``attributes`` section, GAIn uses the resource's default annotation, which reports the count of overlapping fragments in the resource for each input annotatable (i.e., how many fragments in the database overlap that locus).

.. code:: yaml

    - fragment_score_annotator:
        resource_id: <resource id>


When you do specify attributes, the syntax is slightly different from score annotators:
you request fields using the ``attribute.<id>`` form, where ``<id>`` refers to an exposed attribute
in the fragment score resource (for example, class, frequency, dataset label). In addition, you can use
``fragment_filter:`` and request only results gated by specific values of an attribute.

.. code:: yaml

    - fragment_score_annotator:
        resource_id: <resource id>
        fragment_filter: <attribute1 id> == deletion
        attributes:
        - attribute.<attribute1 id>
        - attribute.<attribute2 id>

``fragment_filter`` expressions are written in the same language as ``allele_filter`` above — the same operators, the same literals, the same treatment of missing values and of names the resource does not define.

Score attributes (all attributes other than ``count``) can overlap multiple fragments per
annotatable. Each score attribute carries a resource-defined aggregator default and supports
override via ``aggregator``:

.. code:: yaml

    - fragment_score_annotator:
        resource_id: <resource id>
        attributes:
        - source: attribute.<score attribute id>
          aggregator: <aggregator>

Requiring a substantial overlap
*******************************

By default every fragment that overlaps the annotatable at all is reported, however
slight the overlap. Two optional parameters raise that bar. Each is a fraction between
0 and 1, and **each is denominated by a different length** — they answer different
questions, and swapping them silently changes the answer rather than raising an error:

``min_region_overlap_fraction``
    the share of **the annotatable's** span that the fragment must cover:
    ``overlap / annotatable length``. "The fragment has to account for at least this
    much of what I asked about." Use it to ignore fragments too small to matter for
    the locus.

``min_fragment_overlap_fraction``
    the share of **the fragment's** own span that must fall inside the annotatable:
    ``overlap / fragment length``. "At least this much of the fragment has to be
    inside my region." Use it to ignore fragments that merely clip the edge.

A 10 bp fragment lying inside a 1 Mb region scores about 0.00001 on the first and
1.0 on the second, which is the clearest way to remember which is which.

.. code:: yaml

    - fragment_score_annotator:
        resource_id: <resource id>
        min_region_overlap_fraction: 0.5
        min_fragment_overlap_fraction: 0.9

Both are optional and independent. Supplying both requires *both* to hold. Omitting
them is not the same as setting them to ``0.0``: omitted means no threshold is applied
at all, while ``0.0`` is a threshold every fragment a region query answers happens to
meet. A value outside ``[0, 1]``, or one that is not a number, is refused when the
pipeline is loaded. Quoting is safe: ``min_region_overlap_fraction: "0.5"`` means the
same threshold as ``0.5``, which is what lets the same value be typed into the
annotation editor's form.

These parameters **select** fragments; they do not reshape them. A fragment that passes
is still reported at its own full extent, and the ``count`` attribute counts the
fragments that were kept — so raising either threshold lowers ``count`` as well as
changing the aggregated attribute values.

tracks_annotator
^^^^^^^^^^^^^^^^

``tracks_annotator`` gives the values of ``binning_tool`` for each
annotatable. It takes a ``tracks:`` list with the spelling of a
``binning_tool`` run definition. The :doc:`/cli/binning_tool` page and
:ref:`binning-run-definition` give the keys of an entry.

Each track of the entries becomes one attribute of type ``float``, named
``<prefix>_<entry_index>_<track_index>``. The default ``prefix`` is
``track``. The annotator bins each annotatable as one bin, so a value equals
the value of ``binning_tool`` for the same window. A fold that gives NaN, for
example a mean over no fragments, gives an empty value.

.. code:: yaml

    - tracks_annotator:
        prefix: atac
        tracks:
          - fragment_score_tracks:
              resource_query: atac/pbmc
              group: {}
              aggregate: {mode: fragment_start}
          - fragment_score_tracks:
              resource_query: atac/pbmc
              group: {group: all}
              aggregate: {mode: coverage_profile, aggregator: mean}

With five cell types, the first entry gives ``atac_0_0`` to ``atac_0_4``,
and the second entry gives ``atac_1_0``.

The description of an attribute is the label of its track, which
``annotate_vcf`` writes as the INFO ``Description``. ``annotate_doc`` shows
the label and the six fields of the ``/tracks`` row of the track:
``entry_type``, ``entry_index``, ``track_index``, ``resource_ids``,
``selector`` and ``entry_def``.

The annotator refuses these mistakes when the pipeline loads:

- a ``prefix`` that does not match the VCF key pattern
  ``[A-Za-z_][0-9A-Za-z_.]*``;
- a non-empty ``attributes:`` list, because the entries define the
  attributes;
- an entry that reads a local file, such as a ``meta: file_name``, because a
  pipeline has no directory of a run definition. Give ``meta`` a
  ``resource_id`` or a ``resource_label``.
- more than 2000 tracks. The message gives the number of tracks of the
  entries.

The entries take every grouping of ``binning_tool``: a cell grouping by a
``data_frame`` resource, a grouping by the values of a ``str`` score, an
entry without ``group:`` on a resource with the cell-metadata label, and
``pool: false``. A grouping by values reads the values from the statistics
of the fragment resource, so build them with ``grr_manage repo-stats``
first.

The annotator logs no line about dropped fragments, because a run over
millions of annotatables would log one line for each annotatable. Run
``binning_tool`` with ``-v`` to see the dropped fragments of a region.

gene_set_annotator
^^^^^^^^^^^^^^^^^^^^^

The ``gene_set_annotator`` reports whether genes implicated by an annotatable belong to gene sets from a 
gene set collection. Gene set resources group genes by shared functions, pathways, or phenotypes 
(for example, GO categories or MSigDB collections). In an annotation pipeline, the gene set annotator 
operates on a gene list in the annotation context (provided via ``input_gene_list``) and emits membership 
information as annotation attributes.

The annotator can emit a membership attribute for each gene set in the collection and/or a
special attribute ``in_sets``, which is the list of gene set names that the annotatable's genes belong
to (based on the selected input gene list). A typical configuration is shown below:

.. code:: yaml

    - gene_set_annotator:
        resource_id: <gene set collection resource ID>
        input_gene_list: <gene list produced by matching annotatables to gene models>
        attributes:
        - <gene set name>
        - in_sets

Individual gene set membership attributes (everything except ``in_sets``) default to
``aggregator: list`` and support override via ``aggregator`` when the same gene set can be
matched from multiple genes in the input gene list.


spliceai_annotator
^^^^^^^^^^^^^^^^^^^^^

The spliceai_annotator plugin is a wrapper around `SpliceAI <https://www.cell.com/cell/fulltext/S0092-8674(18)31629-5>`_, which predicts the impact of variants on splicing. 
It annotates variants with delta scores (DS) and delta positions (DP) for acceptor gain/loss and donor gain/loss, along with supporting fields such as affected gene symbol and transcript IDs.

To install the plugin, run the command below. The ``gain-spliceai-annotator`` package is not on bioconda yet.

.. code:: bash

    mamba install \
        -c conda-forge \
        -c bioconda \
        -c iossifovlab \
        gain-spliceai-annotator

The ``gain-spliceai-annotator`` package runs the models with ONNX Runtime.
To use the ``tensorflow`` backend, install the metapackage
``gain-spliceai-annotator-tensorflow`` instead. The metapackage holds no files.
It requires three packages: ``gain-spliceai-annotator`` of the same version,
TensorFlow, and NumPy below 2.6. TensorFlow fails on import with NumPy 2.6.

.. code:: bash

    mamba install \
        -c conda-forge \
        -c bioconda \
        -c iossifovlab \
        gain-spliceai-annotator-tensorflow

To use the ``torch`` backend, install the metapackage
``gain-spliceai-annotator-torch`` instead. The metapackage holds no files.
It requires two packages: ``gain-spliceai-annotator`` of the same version, and
PyTorch (the conda package ``pytorch``).

.. code:: bash

    mamba install \
        -c conda-forge \
        -c bioconda \
        -c iossifovlab \
        gain-spliceai-annotator-torch

On a host with a GPU, the solver takes the CUDA build of ``pytorch``. To install
the CPU build, set ``CONDA_OVERRIDE_CUDA=""`` for the install command.

A metapackage does not choose the backend. Set ``backend: tensorflow`` or
``backend: torch`` in the annotator configuration, as the backends section
below shows.


A typical configuration is shown below:

.. code:: yaml

    - spliceai_annotator:
        genome: hg38/genomes/GRCh38-hg38
        gene_models: hg38/gene_models/refSeq_v20200330
        distance: 50
        mask: false


The configuration fields are:

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Option
     - Description
   * - ``genome``
     - Reference genome resource ID used for the annotation.

       Optional. If omitted, the annotator falls back to the reference genome declared by the gene
       models resource, then to the pipeline preamble's ``input_reference_genome``, then to the
       genomic context. Annotator creation fails if none of these resolves a genome.
   * - ``gene_models``
     - Gene models resource ID used for the annotation.

       Optional. If omitted, the gene models are taken from the genomic context; annotator
       creation fails if the context has none.
   * - ``distance``
     - Maximum distance, in base pairs, between the variant and a gained or lost splice site.

       Must be between ``0`` and ``5000``. A value outside that range is not an error: the
       annotator logs a warning and falls back to the default.

       Default: ``50``.
   * - ``max_insertion_length``
     - Maximum length, in base pairs, of an insertion's alternative allele. Longer insertions are
       skipped and left unannotated.

       Must be between ``1`` and ``2000``. A value outside that range is not an error: the
       annotator logs a warning and falls back to the default.

       Default: ``200``.
   * - ``mask``
     - Mask scores representing annotated acceptor or donor gain and unannotated acceptor or
       donor loss, as SpliceAI's ``-M 1`` does.

       When enabled, each delta position is compared with the variant's nearest exon boundary
       (the closest exon start or end among the gene's transcripts). An acceptor or donor gain
       at that boundary, and an acceptor or donor loss anywhere else, is reported as ``0``. The
       masked values carry through to ``DS_MAX`` and ``delta_score``; the delta positions and the
       probability vectors are not changed.

       Must be ``0``/``false`` or ``1``/``true``. Any other integer is not an error: the
       annotator logs a warning and falls back to ``0``.

       Default: ``false``.
   * - ``backend``
     - The SpliceAI backend that runs the models: ``onnx``, ``onnx-fused``, ``tensorflow`` or
       ``torch``.
       The backends are described below.

       Optional. If omitted, the ``SPLICEAI_BACKEND`` environment variable applies, and when
       the variable is not set either, the backend is ``onnx``. An unknown name fails the
       creation of the annotator.

Not every variant can be scored. The annotator skips the records below, logging a warning for
each and leaving them unannotated rather than failing the run:

* anything that is not a simple VCF-style allele;
* an alternative allele containing ``.``, ``-``, ``*``, ``>`` or ``<``;
* a complex substitution — both the reference and the alternative allele longer than one base;
* a deletion whose reference allele is more than ``distance`` bases longer than a single base,
  which cannot be padded faithfully into the model window;
* an insertion whose alternative allele is longer than ``max_insertion_length``.


The SpliceAI models can be executed by one of four backends. Each annotator chooses its
backend in this order:

1. The ``backend:`` key of the annotator configuration.
2. The ``SPLICEAI_BACKEND`` environment variable, when the annotator has no ``backend:`` key.
3. ``onnx``, when neither is set.

.. code:: yaml

    - spliceai_annotator:
        genome: hg38/genomes/GRCh38-hg38
        gene_models: hg38/gene_models/refSeq_v20200330
        backend: onnx-fused

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Backend
     - Description
   * - ``onnx``
     - ONNX Runtime, running the ``spliceai{1..5}.onnx`` models converted from
       the ``spliceai{1..5}.h5`` files. The default. Does not need TensorFlow.
   * - ``tensorflow``
     - TensorFlow/Keras, running the ``.h5`` models. TensorFlow is an optional
       dependency: install it with ``mamba install gain-spliceai-annotator-tensorflow``
       in a conda environment, or with ``pip install gain-spliceai-annotator[tensorflow]``.
       Without it, an annotator with this backend fails when it opens, with an
       ``ImportError`` that names those commands.
   * - ``onnx-fused``
     - ONNX Runtime, running ``spliceai_fused.onnx``: the five ``.onnx``
       models and their mean in one graph and one session. Opt-in, with the
       same session options and ``SPLICEAI_ONNX_INTRA_OP_THREADS`` knob as
       ``onnx``. Does not need TensorFlow.
   * - ``torch``
     - PyTorch, running the ``spliceai{1..5}.pt`` models converted from
       the ``spliceai{1..5}.h5`` files. PyTorch is an optional dependency: install it with
       ``mamba install gain-spliceai-annotator-torch`` in a conda environment, or with
       ``pip install gain-spliceai-annotator[torch]``. Without it, an annotator with this
       backend fails when it opens, with an ``ImportError`` that names those commands.
       The models run on CUDA when ``torch.cuda.is_available()`` is true, and on the CPU
       otherwise. CUDA needs a CUDA build of PyTorch; a CPU build reports no CUDA.
       ``SPLICEAI_TORCH_DEVICE=cpu`` forces the CPU. Any other value of the variable is an
       error. The log line of the model load names the device.

Which backend is faster depends on the hardware; measure on your own
hardware rather than assuming. ONNX Runtime installs far smaller than TensorFlow
and runs on Python 3.14, which TensorFlow does not support.

The ``onnx`` and ``tensorflow`` backends produce the same annotations: they agree
to about ``2.4e-7`` at every window the annotator builds, against delta scores
reported at two decimal places. The ``onnx-fused`` and ``torch`` backends agree with
``onnx`` to within ``1e-5``, the tolerance their tests pin. An unknown backend name, in the
``backend:`` key or in ``SPLICEAI_BACKEND``, is an error rather than a silent fallback.

An annotator reads ``SPLICEAI_BACKEND`` when the pipeline creates it. One pipeline can hold
annotators with different backends, and they run in one process. The models of a backend load
when the first annotator of that backend opens. Annotators with the same backend share one set
of models, and the set stays loaded until the process ends. A process that runs only the
``onnx`` and ``onnx-fused`` backends never imports TensorFlow or PyTorch.


The annotator can produce the attributes below, along with their default aggregators for
batch annotations that span multiple predictions.

Only the seven attributes marked *default* are emitted when the pipeline configuration selects
no attributes explicitly. The rest are available but must be requested by name — and selecting
any attribute explicitly replaces the default set entirely, so list ``gene`` and the delta scores
alongside anything you add if you still want them.

The four probability attributes are ``internal`` by default: even when selected they are
computed for downstream annotators rather than written to the output. Set ``internal: false``
on the attribute to emit one.

.. list-table::
   :header-rows: 1
   :widths: 24 14 12 50

   * - Attribute
     - Aggregator
     - Default
     - Description
   * - ``gene``
     - ``join(,)``
     - yes
     - Gene symbol.
   * - ``transcript_ids``
     - ``join(,)``
     - yes
     - Comma-separated list of transcript IDs.
   * - ``DS_AG``
     - ``max``
     - yes
     - Delta score for acceptor gain.
   * - ``DS_AL``
     - ``max``
     - yes
     - Delta score for acceptor loss.
   * - ``DS_DG``
     - ``max``
     - yes
     - Delta score for donor gain.
   * - ``DS_DL``
     - ``max``
     - yes
     - Delta score for donor loss.
   * - ``DS_MAX``
     - ``max``
     - yes
     - Maximum delta score.
   * - ``DP_AG``
     - ``join(;)``
     - no
     - Delta position for acceptor gain.
   * - ``DP_AL``
     - ``join(;)``
     - no
     - Delta position for acceptor loss.
   * - ``DP_DG``
     - ``join(;)``
     - no
     - Delta position for donor gain.
   * - ``DP_DL``
     - ``join(;)``
     - no
     - Delta position for donor loss.
   * - ``ref_A_p``
     - ``join(;)``
     - no, internal
     - Reference acceptor probabilities.
   * - ``ref_D_p``
     - ``join(;)``
     - no, internal
     - Reference donor probabilities.
   * - ``alt_A_p``
     - ``join(;)``
     - no, internal
     - Alternative acceptor probabilities.
   * - ``alt_D_p``
     - ``join(;)``
     - no, internal
     - Alternative donor probabilities.
   * - ``delta_score``
     - ``join(;)``
     - no
     - Compact SpliceAI annotation containing the DS and DP values.

       The fields are ordered as follows: ``ALLELE``, ``SYMBOL``, ``DS_AG``,
       ``DS_AL``, ``DS_DG``, ``DS_DL``, ``DP_AG``, ``DP_AL``, ``DP_DG``,
       and ``DP_DL``, separated by ``|``.

Each attribute's aggregator can be overridden via the ``aggregator`` attribute parameter.



VEP annotators
^^^^^^^^^^^^^^^^^^^^^

GAIn provides two annotators that run the Ensembl Variant Effect Predictor (VEP)
via Docker to produce VEP-based consequence annotations. Both annotators are designed
to be run in batch mode and expose VEP outputs as annotation attributes. The two annotators
differ primarily in how VEP is configured: ``vep_full_annotator`` uses a local VEP cache,
while ``vep_effect_annotator`` runs VEP against GAIn-provided genome and gene models
from a GRR.

Use the VEP Full Annotator when you have (or want) a local VEP cache and need access to the
broadest set of VEP output fields. Use the VEP Effect Annotator when you want VEP to run against
the genome and gene models already available in your GRR (for example MANE), so the results align
with the resources used elsewhere in the pipeline.

Using the VEP annotators requires the gain-vep-annotator conda package and a working Docker
installation.

.. code:: bash

  mamba install \
      -c conda-forge \
      -c bioconda \
      gain-vep-annotator

The VEP annotators can be run only in batch mode.

Both annotators pull the ``ensemblorg/ensembl-vep`` Docker image and start a container per
batch, so the user running the pipeline must be able to talk to the Docker daemon.

By default — that is, when the pipeline configuration selects no attributes explicitly — both
annotators produce the same seven attributes: ``Gene``, ``Feature``, ``Feature_type``,
``Consequence``, ``worst_consequence``, ``highest_impact``, and ``gene_consequence``.
Selecting any attribute in the pipeline configuration replaces that default set entirely.



.. _annotation-vep-full-annotator:

vep_full_annotator
*************************

The ``vep_full_annotator`` runs Ensembl VEP using a local VEP cache directory, allowing access to the broadest set of VEP output fields. This annotator is typically used when you want standard VEP annotations directly from the Ensembl cache and plan to select a subset of VEP fields as pipeline attributes.

The full VEP annotator requires a VEP cache to be accessible on the local file system. The
``gain-vep-annotator`` package ships an :doc:`install_vep_cache <cli/install_vep_cache>` tool that downloads and unpacks the
homo sapiens GRCh38 (hg38) cache for VEP 113:

.. code:: bash

    install_vep_cache /output/path/to/cache

The tool refuses to write into a non-empty directory; pass ``--force`` to override that check and
``--continue`` to resume an interrupted download.

The cache and the ``vep_version`` below must agree — a VEP container reads only the cache built
for its own release. Since ``install_vep_cache`` fetches the VEP 113 cache, pair it with a
``113.x`` ``vep_version``.

The annotator configuration looks like this:


.. code:: yaml

    - vep_full_annotator:
        cache_dir: <VEP cache directory>
        vep_version: <VEP version to use>

..

  | **cache_dir**: path to the VEP cache directory (the directory passed to ``install_vep_cache``). Required.
  | **vep_version**: VEP version to use. It selects the Docker image tag ``ensemblorg/ensembl-vep:release_<vep_version>``. A major-only version such as ``113`` is accepted and expanded to ``113.0``; a version that already carries a minor component, such as ``113.4``, is used as given. Quote a version with a minor component (``vep_version: "113.4"``) — unquoted, YAML reads it as a number and the annotator refuses it. If not specified, the annotator uses ``ensemblorg/ensembl-vep:release_latest``.


The full VEP annotator can emit many additional VEP fields (listed below) by selecting them as
pipeline attributes; it runs VEP with ``--everything``, so all of them are populated. VEP
annotators are run via :doc:`annotate_tabular <cli/annotate_tabular>` in batch mode. See the example command at the end of
the VEP Effect Annotator section.

**Core consequence and feature attributes**

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Attribute
     - Description
   * - ``Location``
     - Variant location in standard coordinate format: ``chr:start`` or ``chr:start-end``.
   * - ``Allele``
     - Variant allele used to calculate the consequence.
   * - ``Gene``
     - Stable ID of the affected gene.
   * - ``Feature``
     - Stable ID of the affected feature.
   * - ``Feature_type``
     - Feature type: ``Transcript``, ``RegulatoryFeature``, or ``MotifFeature``.
   * - ``Consequence``
     - Consequence type.
   * - ``cDNA_position``
     - Relative position of the base pair in the cDNA sequence.
   * - ``CDS_position``
     - Relative position of the base pair in the coding sequence.
   * - ``Protein_position``
     - Relative position of the amino acid in the protein.
   * - ``Amino_acids``
     - Reference and variant amino acids.
   * - ``Codons``
     - Reference and variant codon sequences.
   * - ``Existing_variation``
     - Identifier or identifiers of co-located known variants.
   * - ``IMPACT``
     - Subjective impact classification of the consequence type.
   * - ``DISTANCE``
     - Shortest distance from the variant to the transcript.
   * - ``STRAND``
     - Strand of the feature: ``1`` or ``-1``.
   * - ``FLAGS``
     - Transcript quality flags.
   * - ``VARIANT_CLASS``
     - Sequence Ontology variant class.
   * - ``SYMBOL``
     - Gene symbol, for example an HGNC symbol.
   * - ``SYMBOL_SOURCE``
     - Source of the gene symbol.
   * - ``HGNC_ID``
     - Stable identifier of the HGNC gene symbol.
   * - ``BIOTYPE``
     - Biotype of the transcript or regulatory feature.
   * - ``CANONICAL``
     - Indicates whether the transcript is canonical for the gene.
   * - ``MANE``
     - MANE set or sets to which the transcript belongs.

       MANE stands for Matched Annotation from NCBI and EMBL-EBI.
   * - ``MANE_SELECT``
     - MANE Select transcript.
   * - ``MANE_PLUS_CLINICAL``
     - MANE Plus Clinical transcript.


**Transcript and protein attributes**

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Attribute
     - Description
   * - ``TSL``
     - Transcript support level.
   * - ``APPRIS``
     - Classifies alternatively spliced transcripts as primary or alternate.

       The classification is based on a range of computational methods.
   * - ``CCDS``
     - Indicates whether the transcript is a CCDS transcript.
   * - ``ENSP``
     - Protein identifier.
   * - ``SWISSPROT``
     - UniProtKB/Swiss-Prot accession.
   * - ``TREMBL``
     - UniProtKB/TrEMBL accession.
   * - ``UNIPARC``
     - UniParc accession.
   * - ``UNIPROT_ISOFORM``
     - Direct mapping to UniProtKB isoforms.
   * - ``GENE_PHENO``
     - Indicates whether the gene is associated with a phenotype, disease, or trait.
   * - ``SIFT``
     - SIFT prediction and/or score.
   * - ``PolyPhen``
     - PolyPhen prediction and/or score.
   * - ``EXON``
     - Exon number or numbers and the total number of exons.
   * - ``INTRON``
     - Intron number or numbers and the total number of introns.
   * - ``DOMAINS``
     - Source and identifier of any overlapping protein domains.
   * - ``miRNA``
     - Sequence Ontology terms for overlapping miRNA secondary-structure features.
   * - ``HGVSc``
     - HGVS coding-sequence name.
   * - ``HGVSp``
     - HGVS protein-sequence name.
   * - ``HGVS_OFFSET``
     - Number of bases by which the HGVS notation for the variant has been shifted.


**Population-frequency attributes**

.. list-table::
   :header-rows: 1
   :widths: 42 58

   * - Attribute
     - Description
   * - ``AF``
     - Frequency of the existing variant in the combined 1000 Genomes population.
   * - ``AFR_AF``
     - Frequency in the 1000 Genomes African population.
   * - ``AMR_AF``
     - Frequency in the 1000 Genomes American population.
   * - ``EAS_AF``
     - Frequency in the 1000 Genomes East Asian population.
   * - ``EUR_AF``
     - Frequency in the 1000 Genomes European population.
   * - ``SAS_AF``
     - Frequency in the 1000 Genomes South Asian population.
   * - ``gnomADe_AF``
     - Frequency in the combined gnomAD exomes population.
   * - ``gnomADe_AFR_AF``
     - Frequency in the gnomAD exomes African/African American population.
   * - ``gnomADe_AMR_AF``
     - Frequency in the gnomAD exomes American population.
   * - ``gnomADe_ASJ_AF``
     - Frequency in the gnomAD exomes Ashkenazi Jewish population.
   * - ``gnomADe_EAS_AF``
     - Frequency in the gnomAD exomes East Asian population.
   * - ``gnomADe_FIN_AF``
     - Frequency in the gnomAD exomes Finnish population.
   * - ``gnomADe_MID_AF``
     - Frequency in the gnomAD exomes Middle Eastern population.
   * - ``gnomADe_NFE_AF``
     - Frequency in the gnomAD exomes non-Finnish European population.
   * - ``gnomADe_OTH_AF``
     - Frequency in the other combined gnomAD exomes populations.
   * - ``gnomADe_SAS_AF``
     - Frequency in the gnomAD exomes South Asian population.
   * - ``gnomADe_REMAINING_AF``
     - Frequency in the remaining combined gnomAD exomes populations.
   * - ``gnomADg_AF``
     - Frequency in the combined gnomAD genomes population.
   * - ``gnomADg_AFR_AF``
     - Frequency in the gnomAD genomes African/African American population.
   * - ``gnomADg_AMI_AF``
     - Frequency in the gnomAD genomes Amish population.
   * - ``gnomADg_AMR_AF``
     - Frequency in the gnomAD genomes American population.
   * - ``gnomADg_ASJ_AF``
     - Frequency in the gnomAD genomes Ashkenazi Jewish population.
   * - ``gnomADg_EAS_AF``
     - Frequency in the gnomAD genomes East Asian population.
   * - ``gnomADg_FIN_AF``
     - Frequency in the gnomAD genomes Finnish population.
   * - ``gnomADg_MID_AF``
     - Frequency in the gnomAD genomes Middle Eastern population.
   * - ``gnomADg_NFE_AF``
     - Frequency in the gnomAD genomes non-Finnish European population.
   * - ``gnomADg_OTH_AF``
     - Frequency in the other combined gnomAD genomes populations.
   * - ``gnomADg_SAS_AF``
     - Frequency in the gnomAD genomes South Asian population.
   * - ``gnomADg_REMAINING_AF``
     - Frequency in the remaining combined gnomAD genomes populations.


**Clinical, regulatory, and summary attributes**

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Attribute
     - Description
   * - ``MAX_AF``
     - Maximum observed allele frequency in 1000 Genomes, ESP, and ExAC/gnomAD.
   * - ``MAX_AF_POPS``
     - Populations in which the maximum allele frequency was observed.
   * - ``CLIN_SIG``
     - ClinVar clinical significance of the dbSNP variant.
   * - ``SOMATIC``
     - Somatic status of the existing variant.
   * - ``PHENO``
     - Indicates whether the existing variant is associated with a phenotype, disease, or trait.

       Multiple values correspond to multiple variants.
   * - ``PUBMED``
     - PubMed ID or IDs of publications that cite the existing variant.
   * - ``MOTIF_NAME``
     - Stable identifier of the transcription factor binding profile aligned at this position.
   * - ``MOTIF_POS``
     - Relative position of the variant in the aligned transcription factor binding profile.
   * - ``HIGH_INF_POS``
     - Indicates whether the variant falls at a high-information position in the profile.
   * - ``MOTIF_SCORE_CHANGE``
     - Difference between the motif scores of the reference and variant sequences.
   * - ``TRANSCRIPTION_FACTORS``
     - List of transcription factors that bind to the transcription factor binding profile.
   * - ``worst_consequence``
     - Worst consequence reported by VEP.
   * - ``highest_impact``
     - Highest impact reported by VEP.
   * - ``gene_consequence``
     - List of gene-consequence pairs reported by VEP.




vep_effect_annotator
*************************

The ``vep_effect_annotator`` (VEP Effect Annotator) runs Ensembl VEP via Docker using the genome and gene models available in your GRR. This is useful when you want VEP consequences and related fields while keeping the annotation aligned with the same genome and gene models used elsewhere in GAIn pipelines. The VEP annotators can be run only in batch mode.

The annotator converts the configured gene models resource into a GTF file and passes it to VEP
together with the reference genome FASTA, instead of using a VEP cache.

The annotator configuration looks like this:

.. code:: yaml

    - vep_effect_annotator:
        genome: hg38/genomes/GRCh38-hg38
        gene_models: hg38/gene_models/MANE/1.5
        vep_version: <VEP version to use>
..

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Option
     - Description
   * - ``genome``
     - Reference genome resource ID used for the annotation.

       Optional. If omitted, the annotator falls back to the reference genome declared by the gene
       models resource, then to the pipeline preamble's ``input_reference_genome``, then to the
       genomic context. Annotator creation fails if none of these resolves a genome.
   * - ``gene_models``
     - Gene models resource ID used for the annotation.

       Optional. If omitted, the gene models are taken from the genomic context; annotator
       creation fails if the context has none.
   * - ``vep_version``
     - VEP version to use.

       It selects the Docker image tag ``ensemblorg/ensembl-vep:release_<vep_version>``. A
       major-only version such as ``113`` is accepted and expanded to ``113.0``; a version that
       already carries a minor component, such as ``113.4``, is used as given.

       Quote a version with a minor component (``vep_version: "113.4"``) — unquoted, YAML reads
       it as a number and the annotator refuses it.

       If not specified, the annotator uses ``ensemblorg/ensembl-vep:release_latest``.

The VEP effect annotator can emit the additional VEP fields listed below by selecting them as pipeline attributes. It runs VEP without ``--everything``, so it exposes a narrower set of fields than ``vep_full_annotator``.

All available output attributes:

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Attribute
     - Description
   * - ``Location``
     - Variant location in standard coordinate format: ``chr:start`` or ``chr:start-end``.
   * - ``Allele``
     - Variant allele used to calculate the consequence.
   * - ``Gene``
     - Stable ID of the affected gene.
   * - ``Feature``
     - Stable ID of the affected feature.
   * - ``Feature_type``
     - Feature type: ``Transcript``, ``RegulatoryFeature``, or ``MotifFeature``.
   * - ``Consequence``
     - Consequence type.
   * - ``cDNA_position``
     - Relative position of the base pair in the cDNA sequence.
   * - ``CDS_position``
     - Relative position of the base pair in the coding sequence.
   * - ``Protein_position``
     - Relative position of the amino acid in the protein.
   * - ``Amino_acids``
     - Reference and variant amino acids.
   * - ``Codons``
     - Reference and variant codon sequences.
   * - ``Existing_variation``
     - Identifier or identifiers of co-located known variants.
   * - ``IMPACT``
     - Subjective impact classification of the consequence type.
   * - ``DISTANCE``
     - Shortest distance from the variant to the transcript.
   * - ``STRAND``
     - Strand of the feature: ``1`` or ``-1``.
   * - ``FLAGS``
     - Transcript quality flags.
   * - ``SYMBOL``
     - Gene symbol, for example an HGNC symbol.
   * - ``SYMBOL_SOURCE``
     - Source of the gene symbol.
   * - ``HGNC_ID``
     - Stable identifier of the HGNC gene symbol.
   * - ``SOURCE``
     - Source of the transcript.
   * - ``worst_consequence``
     - Worst consequence reported by VEP.
   * - ``highest_impact``
     - Highest impact reported by VEP.
   * - ``gene_consequence``
     - List of gene-consequence pairs reported by VEP.

With a prepared variants file and an ``annotation.yaml`` pipeline configuration, VEP-based annotation can be run via ``annotate_tabular``. Batch mode is the default: ``annotate_tabular`` and ``annotate_vcf`` annotate in batches of 10,000 variants. The ``--batch-size`` option sets another batch size, and ``--batch-size 0`` annotates one variant at a time, which the VEP annotators do not support. For example:

.. code:: bash

    annotate_tabular ./variants.tsv.gz ./annotation.yaml \
        -w work -o ./out.tsv -v -j 4 \
        --col-chrom CHROM --col-pos POS --col-ref REF -r 10000 --col-alt ALT \
        --allow-repeated-attributes




Command line tools
-------------------

GAIn provides three command-line tools for working with annotation pipelines. 
Two tools run annotation over different input formats (tabular files or VCF). 
A third tool generates a human-readable HTML description of a pipeline for documentation and review.

* **annotate_tabular**: annotate delimiter-separated tabular files (TSV/CSV and similar)

* :doc:`annotate_vcf <cli/annotate_vcf>`: annotate VCF/VCF.gz files

* :doc:`annotate_doc <cli/annotate_doc>`: render a pipeline YAML into a readable HTML document

.. _annotation-cli-notes:

Notes on usage
^^^^^^^^^^^^^^^^^^^^^

Across the two annotation runners (annotate_tabular, annotate_vcf), the same basic pattern applies:

* **Input data**: the dataset to be annotated.

* **Pipeline configuration**: a pipeline YAML file that defines the ordered list of annotators (and an optional preamble).

* **Output**: an annotated dataset that includes the requested attributes.

* **Parallel execution**: tools parallelize their workload when possible and will attempt to do so by default. Parallel runs create task status flags/logs and may create a work directory for intermediate outputs. If a re-run appears to skip tasks due to existing task state, remove the task-status directory (and any tool-specific work directory) so tasks can be executed again.

* **Re-annotation**: use ``--reannotate`` when you want to update or recompute only part of an already annotated dataset, and ``--full-reannotation`` to ignore prior results and recompute everything. An annotator is recomputed when its configuration changed, including an attribute-level parameter such as ``value_transform`` or ``none_value_replacement``; an annotator whose configuration is unchanged keeps its values unless it consumes an attribute that was recomputed.

* **Repeated attributes**: use ``--allow-repeated-attributes`` (short form -ar) to allow duplicate attribute names. Repeated fields are disambiguated by appending the annotator ID (e.g., ``_A0``, ``_A1``) to the attribute name.

* **Capture logs for reproducibility**: for long runs, prefer --logfile and keep the pipeline YAML alongside the produced output so the annotation can be reproduced later.

* **Indexing improves parallelization**: for bgzip-compressed tabular and VCF files, tabix-indexing enables region-based task splitting (via ``annotate_tabular`` and ``annotate_vcf``), which is typically faster and more memory efficient than single-process runs.

* **Tabular inputs (annotate_tabular)**: Be explicit about annotatable columns when needed: ``annotate_tabular`` tries to infer the chromosome/position/ref/alt columns from the header, but for nonstandard headers you should pass the appropriate ``--col-*`` arguments to avoid mis-detection.


.. _annotation-cli-annotate-tabular:

annotate_tabular
^^^^^^^^^^^^^^^^^^^^^

``annotate_tabular`` annotates delimiter-separated tabular files (TSV, CSV, and similar). 
It reads annotatables from columns in the input table, runs the specified annotation pipeline, 
and writes an annotated table as output. ``annotate_tabular`` works for all annotatables (variant, position, region).

The minimal invocation is the input table and the pipeline YAML:

.. code:: bash

    annotate_tabular input.tsv annotation.yaml

By default, the output is written next to the input as ``input.annotated.tsv``. To choose a different output filename, use -o / --output:

.. code:: bash

    annotate_tabular input.tsv annotation.yaml -o my_output.tsv


The input file should be a table with a header. ``annotate_tabular`` identifies annotatable fields from column names when 
possible (e.g., chromosome, position, reference, alternative, or interval columns). If your input uses nonstandard names, map them explicitly with ``--col-*`` options.

For example, if the chromosome column is named ``CHROMOSOME`` (instead of the default ``chrom``), you can run:

.. code:: bash

    annotate_tabular input.tsv annotation.yaml --col-chrom CHROMOSOME

Common column mapping flags are:

``--col-chrom``
``--col-pos``
``--col-ref``
``--col-alt``

Additional patterns (such as ``--col-pos-beg`` / ``--col-pos-end``, ``--col-location``, or ``--col-variant``) can be used when your input encodes annotatables in alternative representations.

Common options:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Option
     - Description
   * - ``-o, --output``
     - Output filename.
   * - ``-w, --work-dir``
     - Directory used for intermediate files.
   * - ``-j, --jobs``
     - Number of parallel jobs.
   * - ``-r, --region-size``
     - Region size used when splitting tabix-indexed input files.
   * - ``--input-separator``, ``--output-separator``
     - Override the input and output delimiters.
   * - ``--reannotate``, ``--full-reannotation``
     - Re-run annotation on an existing output.
   * - ``-ar, --allow-repeated-attributes``
     - Allow repeated attribute names.

       Repeated names are suffixed with their annotator IDs.

For a full list of options run ``annotate_tabular --help``

.. _annotation-cli-annotate-vcf:

annotate_vcf
^^^^^^^^^^^^^^^^^^^^^

``annotate_vcf`` annotates variants in VCF (or bgzip-compressed ``*.vcf.gz``) files.
It reads each VCF record as the input annotatable, runs the specified annotation pipeline, 
and writes an annotated VCF as output.

The minimal invocation is the input VCF and the pipeline YAML:

.. code:: bash

    annotate_vcf input.vcf.gz annotation.yaml

By default, the output is written next to the input as input.annotated.vcf.gz. 
To choose a different output filename, use ``-o`` or ``--output``:

.. code:: bash

    annotate_vcf input.vcf.gz annotation.yaml -o my_output.vcf.gz


If the file is tabix-indexed, ``annotate_vcf`` can split the work by genomic region for parallel execution.

Common options:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Option
     - Description
   * - ``-o, --output``
     - Output filename.
   * - ``-w, --work-dir``
     - Directory used for intermediate files.
   * - ``-j, --jobs``
     - Number of parallel jobs.
   * - ``-r, --region-size``
     - Region size used to split tabix-indexed input files.
   * - ``--reannotate``, ``--full-reannotation``
     - Re-run annotation on existing output files.
   * - ``-ar, --allow-repeated-attributes``
     - Allow duplicate attribute names.

       Duplicate names are suffixed with their annotator IDs.

For a full list of options run ``annotate_vcf --help``


.. _annotation-cli-annotate-doc:

annotate_doc
^^^^^^^^^^^^^^^^^^^^^

``annotate_doc`` generates a human-readable HTML document from an annotation pipeline YAML. 
This is useful for reviewing a pipeline, sharing it with collaborators, or publishing a readable 
description alongside your analysis.

.. figure:: figures/ClinicalPipeline2.png
  :align: center

  Partial screen shot of the summary html page created for `hs1 annotation pipeline <https://grr.iossifovlab.com/pipeline/hs1_clinical_annotation/index.html>`_ in IossifovLab GRR.


The minimal invocation is the pipeline YAML:

.. code:: bash

    annotate_doc annotation.yaml

By default, the tool writes an HTML file next to the pipeline (using its default naming). To choose the output filename, use ``-o`` or ``--output``:

.. code:: bash

    annotate_doc annotation.yaml -o annotation.html

Common options:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Option
     - Description
   * - ``-o, --output``
     - Output HTML filename.
   * - ``--verbose``
     - Increase logging verbosity.
   * - ``--logfile``
     - Write logs to a file.
   * - ``-i, --instance``, ``-g, --grr``, ``--grr-directory``
     - Control the GRR context used when resolving pipeline resources.
     
For a full list of options run ``annotate_doc --help``

Example annotations
-------------------

1: Effect annotation
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Let's revisit the three variants we annotated in the `Getting started on the CLI <https://iossifovlab.com/gaindocs/gain_getting_started_cli.html>`_ section. 
In this section, we will walk through example annotation pipelines for these variants. All annotations will use resources from the public `IossifovLab GRR <https://grr.iossifovlab.com/index.html>`_.

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt
    chr14,21415880,G,A
    chr17,7674904,TCT,T
    chr7,117587806,G,A


The input consists of chromosomal positions, the reference allele, and the alternate allele. Create a file named ``variants.txt`` with this content in a working folder of your choice.

Our first example annotation pipeline includes a ``preamble`` section with high-level metadata and ``input_reference_genome``, 
which is used by annotators below unless an annotator explicitly specifies its own genome. Create a file 
named ``annotation_pipeline_1.yaml`` with the following content:

.. code:: yaml

    preamble:
      summary: Demo pipeline 
      description: Demonstrates a GAIn pipeline
      input_reference_genome: hg38/genomes/GRCh38-hg38

    annotators:
    - effect_annotator:
        gene_models: hg38/gene_models/MANE/1.5
        attributes:
        - source: genes
          name: MANE_1.5_genes
        - source: worst_effect


Since there is a preamble section, annotators must be specified under the annotators section. ``effect_annotator`` will use the `MANE 1.5 gene models <https://grr.iossifovlab.com/hg38/gene_models/MANE/1.5/index.html>`_ and 
`GRCh38-hg38 <https://grr.iossifovlab.com/hg38/genomes/GRCh38-hg38/index.html>`_ as its reference genome (as set by the preamble). The attributes added will be genes (affected genes) and ``worst_effect`` across transcripts.  The genes attribute is renamed to ``MANE_1.5_genes`` in the output. (Because ``worst_effect`` is not renamed, it will appear as ``worst_effect`` in the output.)

To run this annotation pipeline, enter the following command, which annotates ``variants.txt`` using the pipeline in ``annotation_pipeline_1.yaml``:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_1.yaml

After the run is complete, there will be a new file called ``variants.annotated.txt``, which includes 
two additional columns showing the genes affected by each variant and the corresponding worst effect.


.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,MANE_1.5_genes,worst_effect
    chr14,21415880,G,A,CHD8,nonsense
    chr17,7674904,TCT,T,TP53,frame-shift
    chr7,117587806,G,A,CFTR,missense


2: Position score annotation
^^^^^^^^^^^^^^^^^^^^^^^^^^^^
In our next example, let's use a minimal annotation pipeline that consists of a single position score annotator using `phyloP7way <https://grr.iossifovlab.com/hg38/scores/phyloP7way/index.html>`_. 
Position scores are allele-independent and do not require allele normalization; they simply look up values at the input coordinates. 
It is up to the user to ensure that the input annotatables and the position score resource are on the same assembly (for example, ``hg38``).


.. code:: yaml

    position_score_annotator:
      resource_id: hg38/scores/phyloP7way

Create a file called ``annotation_pipeline_2.yaml`` with this content. This time, specify the output filename to avoid overwriting the annotations from the previous example.

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_2.yaml -o annotation_2.txt

After the run is complete, a new file called ``annotation_2.txt`` will appear with the content below. The phyloP7way column indicates the evolutionary conservation at these genomic positions.

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,phyloP7way
    chr14,21415880,G,A,0.917
    chr17,7674904,TCT,T,-0.12
    chr7,117587806,G,A,0.917

We note that this minimal example did not specify annotation attributes. As a result, the resource's ``default_annotation`` is used, which (for this resource) selects a single score, phyloP7way. 
In terms of output, the following pipeline produces the same result.

.. code:: yaml

    position_score_annotator:
      resource_id: hg38/scores/phyloP7way
      attributes:
        - source: phyloP7way

When an attribute is not renamed, it can be written without the keyword ``source``. The following is also an equivalent annotation pipeline.

.. code:: yaml

    position_score_annotator:
      resource_id: hg38/scores/phyloP7way
      attributes:
        - phyloP7way

If you want to use the default annotation attributes and configurations of a resource, you can also use the short-hand definition shown below. 
Since phyloP7way has a single score, its ``default_annotation`` is phyloP7way. Therefore, the following is also an equivalent annotation pipeline.

.. code:: yaml

    position_score_annotator: hg38/scores/phyloP7way


3: Allele score annotation
^^^^^^^^^^^^^^^^^^^^^^^^^^

To annotate with allele scores, GAIn typically requires alleles to be 
normalized first using ``normalize_allele_annotator``. This annotator converts input variants to a canonical allele representation and produces a ``normalized_allele`` annotatable that 
downstream ``allele_score_annotators`` can use for reliable lookups.

Allele score resources are assembly-specific. The ``allele_score_annotator`` does not perform assembly conversion, so you must ensure that the input variants and the allele score resource 
correspond to the same reference genome. In this example, we declare the input genome in the pipeline preamble.

Create a file called ``annotation_pipeline_3.yaml`` with the following content. The pipeline first produces a normalized allele and then queries `ClinVar <https://grr.iossifovlab.com/hg38/scores/ClinVar_20251019/index.html>`_ for two ClinVar fields, 
CLNSIG and CLNDN, renaming them in the output for readability.

.. code:: yaml

    preamble:
      input_reference_genome: hg38/genomes/GRCh38-hg38

    annotators:
    - normalize_allele_annotator    # >----->----->----->---┐
                                                          # |
    - allele_score_annotator:                             # |
        resource_id: hg38/scores/ClinVar_20251019         # |
        input_annotatable: normalized_allele  # <-----<-----┘
        attributes:                                  
        - source: CLNSIG
          name: clinical significance
        - source: CLNDN
          name: disease name

To annotate with this pipeline, run:


.. code:: bash


    annotate_tabular variants.txt annotation_pipeline_3.yaml -o annotation_3.txt


This produces ``annotation_3.txt`` with the requested ClinVar fields:


.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,clinical significance,disease name
    chr14,21415880,G,A,Pathogenic/Likely_pathogenic,not_provided|Intellectual_developmental_disorder_with_autism_and_macrocephaly
    chr17,7674904,TCT,T,Pathogenic,Hereditary_cancer-predisposing_syndrome|TP53-related_disorder|not_provided|Li-Fraumeni_syndrome_1|Ovarian_neoplasm|Li-Fraumeni_syndrome
    chr7,117587806,G,A,Pathogenic,CFTR-related_disorder|Cystic_fibrosis|Congenital_bilateral_aplasia_of_vas_deferens_from_CFTR_mutation|not_provided|Hereditary_pancreatitis|Bronchiectasis_with_or_without_elevated_sweat_chloride_1|ivacaftor_response_-_Efficacy


4: Gene score annotation
^^^^^^^^^^^^^^^^^^^^^^^^

Gene score resources provide per-gene metrics (for example constraint or intolerance scores). 
Unlike position- or allele-based resources, gene scores are keyed by gene identifiers, so a gene 
score annotator needs a gene list rather than a raw annotatable as input.

Because the input to an annotation run is an annotatable, the pipeline must 
first map each annotatable to one or more genes using an effect annotator. The effect annotator can 
emit one or more gene-list attributes (e.g., ``gene_list``). These are Python lists of gene 
symbols/IDs which can then be passed downstream to gene-based annotators via the ``input_gene_list`` setting.

In this example, we use the effect annotator to produce a ``gene_list`` attribute and then annotate 
those genes with the `pLI gene score <https://grr.iossifovlab.com/gene_properties/gene_scores/pLI/index.html>`_ (probability of loss-of-function intolerance).

Create a file called ``annotation_pipeline_4.yaml`` with the following content:

.. code:: yaml

    annotators:
      - effect_annotator:
          gene_models: hg38/gene_models/MANE/1.5
          genome: hg38/genomes/GRCh38-hg38
          attributes:
            - genes
            - worst_effect
            - source: gene_list         # >-------->--------┐
              internal: false                             # |
                                                          # |
      - gene_score_annotator:                             # |
          resource_id: gene_properties/gene_scores/pLI    # |
          input_gene_list: gene_list    # <--------<--------┘
          attributes:
            - pLI

In this pipeline, we explicitly include ``gene_list`` in the output by setting ``internal: false``. 
Otherwise, gene_list can be kept as an internal intermediate attribute that is available for downstream 
annotators but not written to the final output. To annotate with this pipeline, run:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_4.yaml -o annotation_4.txt

This produces ``annotation_4.txt`` with the effect outputs plus the requested gene score:

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,genes,worst_effect,gene_list,pLI
    chr14,21415880,G,A,CHD8,nonsense,"['CHD8']","{'CHD8': 1.0}"
    chr17,7674904,TCT,T,TP53,frame-shift,"['TP53']","{'TP53': 0.9122229533}"
    chr7,117587806,G,A,CFTR,missense,"['CFTR']","{'CFTR': 2.96e-36}"

Gene score outputs are dictionaries mapping each matched gene to its score 
(for example, {'TP53': 0.912...}), to support annotatables with multiple gene matches.






5: Liftover annotation
^^^^^^^^^^^^^^^^^^^^^^

Sometimes the resources you want to use are available only for a different reference genome build. 
In that case, you can use ``liftover_annotator`` to convert the input annotatable to a different genome 
and expose the lifted-over coordinates as a new annotatable that downstream annotators can consume.

In this example, we start from hg38 annotatables, lift them over to hg19, and then query 
an hg19-only position score resource (`FitCons i6 merged <https://grr.iossifovlab.com/hg19/scores/FitCons-i6-merged/index.html>`_). The ``liftover_annotator`` emits a 
built-in ``liftover_annotatable``. We rename it to ``hg19_annotatable`` and set ``internal: false`` so it is 
included in the output table. ``source_genome`` and ``target_genome`` are shown here for clarity. When the selected 
chain resource already encodes the source and target genomes (as labels/metadata), these fields are typically optional.

Create a file called ``annotation_pipeline_6.yaml`` with the following content:

.. code:: yaml

    annotators:
      - liftover_annotator:
          chain: liftover/hg38_to_hg19
          source_genome: hg38/genomes/GRCh38-hg38
          target_genome: hg19/genomes/GATK_ResourceBundle_5777_b37_phiX174
          attributes:
            - source: liftover_annotatable
              name: hg19_annotatable          # >----->----->----->----->-------->---┐
              internal: false                                                      # |
                                                                                   # |
      - position_score_annotator:                                                  # |
          resource_id: hg19/scores/FitCons-i6-merged                               # |
          input_annotatable: hg19_annotatable # <-----<-----<-----<-----<-----<------┘


To annotate with this pipeline, run:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_6.yaml -o annotation_6.txt


This produces ``annotation_6.txt`` with the lifted-over annotatable plus the hg19 score:

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,hg19_annotatable,fitcons_i6_merged
    chr14,21415880,G,A,"VCFAllele(14,21884039,G,A)",0.707
    chr17,7674904,TCT,T,"VCFAllele(17,7578221,TTC,T)",0.722
    chr7,117587806,G,A,"VCFAllele(7,117227860,G,A)",0.554


6. Fragment score annotation (CNVs)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

A `fragment_score_annotator` reports copy-number variant (CNV) events whose intervals overlap each 
input locus. If you do not specify any attributes, the annotator reports the number of overlapping 
CNV events observed in the resource as ``count``.

Create a file called ``annotation_pipeline_cnv_1.yaml`` with the following content. This will query the `DGV <https://grr.iossifovlab.com/hg38/cnv_collections/DGV/index.html>`_ resource.

.. code:: yaml

    - fragment_score_annotator:
        resource_id: hg38/cnv_collections/DGV


To run this pipeline, execute:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_cnv_1.yaml -o annotation_cnv_1.txt


This produces ``annotation_cnv_1.txt`` with the default count column:


.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,count
    chr14,21415880,G,A,0
    chr17,7674904,TCT,T,2
    chr7,117587806,G,A,2



To emit specific fields from the CNV records, add an ``attributes`` list. Fragment score attributes 
use the ``attribute.<id>`` form (for example, ``attribute.deletion_duplication``).

Create a file called annotation_pipeline_cnv_2.yaml:

.. code:: yaml

    - fragment_score_annotator:
        resource_id: hg38/cnv_collections/DGV
        attributes:
          - attribute.deletion_duplication
          - attribute.cnv_name


Run:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_cnv_2.yaml -o annotation_cnv_2.txt


This produces ``annotation_cnv_2.txt`` with the requested event-level fields:

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,attribute.deletion_duplication,attribute.cnv_name
    chr14,21415880,G,A,,
    chr17,7674904,TCT,T,lossloss,nsv574322nsv457659
    chr7,117587806,G,A,inversionloss,nsv7405esv3891197



7: Gene set annotation
^^^^^^^^^^^^^^^^^^^^^^

Gene set resources group genes into named sets (for example pathways, functions, or phenotypes). 
The ``gene_set_annotator`` can (1) report membership for specific sets you select and (2) 
emit a combined list of all sets a gene belongs to.

Because gene-set membership is defined per gene (not per raw annotatable), the pipeline must first 
map each annotatable to one or more genes. Here we use an ``effect_annotator`` to produce a ``gene_list`` 
attribute that is then passed into the ``gene_set_annotator`` via ``input_gene_list``.

In this example, we query a GO gene set collection and request two outputs:

  * A single membership flag for the GO term GO:0006915 (renamed to apoptosis). If the mapped gene is in that set, the output cell is yes (otherwise empty).
  * ``in_sets``, a list of all set IDs (GO terms) that the gene belongs to in the collection.

Note that in this pipeline, gene_list is not marked with ``internal: false``, so it does not appear 
in the output. It is still produced and used as input to downstream annotators.

Create a file called ``annotation_pipeline_5.yaml`` with the following content:

.. code:: yaml

    - effect_annotator:
        gene_models: hg38/gene_models/MANE/1.5
        genome: hg38/genomes/GRCh38-hg38
        attributes:
        - genes
        - worst_effect
        - gene_list       # >----->----->----->----->----->----->----->----->----┐
                                                                               # |
    - gene_set_annotator:                                                      # |  
        resource_id: gene_properties/gene_sets/GO_2025-07-22_release.          # |
        input_gene_list: gene_list  # <-----<-----<-----<-----<-----<-----<-----<┘
        attributes:
        - source: "GO:0006915"
          name: apoptosis
        - in_sets

To annotate with this pipeline, run:

.. code:: bash

    annotate_tabular variants.txt annotation_pipeline_5.yaml -o annotation_5.txt


This produces ``annotation_5.txt`` with the effect outputs plus the requested gene set annotations:

.. csv-table::
    :header-rows: 1

    chrom,pos,ref,alt,genes,worst_effect,apoptosis,in_sets
    chr14,21415880,G,A,CHD8,nonsense,,"['GO:0000122', 'GO:0000166', 'GO:0000785', 'GO:0001701', 'GO:0001964', 'GO:0002039', 'GO:0003008', 'GO:0003674', 'GO:0003676', 'GO:0003677', 'GO:0003678', 'GO:0003682', 'GO:0003824', 'GO:0004386', 'GO:0005488', 'GO:0005515', 'GO:0005524', 'GO:0005575', 'GO:0005634', 'GO:0005654', 'GO:0006139', 'GO:0006325', 'GO:0006338', 'GO:0006355', 'GO:0006357', 'GO:0006359', 'GO:0006396', 'GO:0006397', 'GO:0007165', 'GO:0007166', 'GO:0007275', 'GO:0007420', 'GO:0007610', 'GO:0008013', 'GO:0008094', 'GO:0008150', 'GO:0008152', 'GO:0009605', 'GO:0009790', 'GO:0009792', 'GO:0009889', 'GO:0009890', 'GO:0009891', 'GO:0009892', 'GO:0009893', 'GO:0009966', 'GO:0009968', 'GO:0009987', 'GO:0010468', 'GO:0010556', 'GO:0010557', 'GO:0010558', 'GO:0010604', 'GO:0010605', 'GO:0010646', 'GO:0010648', 'GO:0016043', 'GO:0016055', 'GO:0016070', 'GO:0016071', 'GO:0016462', 'GO:0016787', 'GO:0016817', 'GO:0016818', 'GO:0016853', 'GO:0016887', 'GO:0017076', 'GO:0017111', 'GO:0019219', 'GO:0019222', 'GO:0023051', 'GO:0023057', 'GO:0030111', 'GO:0030178', 'GO:0030554', 'GO:0030674', 'GO:0032101', 'GO:0032102', 'GO:0032501', 'GO:0032502', 'GO:0032553', 'GO:0032555', 'GO:0032559', 'GO:0032991', 'GO:0034708', 'GO:0035097', 'GO:0035176', 'GO:0035295', 'GO:0035639', 'GO:0036094', 'GO:0042393', 'GO:0042981', 'GO:0043009', 'GO:0043066', 'GO:0043067', 'GO:0043069', 'GO:0043167', 'GO:0043168', 'GO:0043170', 'GO:0043226', 'GO:0043227', 'GO:0043229', 'GO:0043231', 'GO:0044238', 'GO:0044665', 'GO:0045892', 'GO:0045893', 'GO:0045934', 'GO:0045935', 'GO:0045944', 'GO:0045945', 'GO:0048513', 'GO:0048518', 'GO:0048519', 'GO:0048522', 'GO:0048523', 'GO:0048565', 'GO:0048583', 'GO:0048585', 'GO:0048856', 'GO:0050789', 'GO:0050794', 'GO:0050877', 'GO:0050896', 'GO:0050905', 'GO:0051252', 'GO:0051253', 'GO:0051254', 'GO:0051703', 'GO:0060090', 'GO:0060134', 'GO:0060255', 'GO:0060828', 'GO:0065007', 'GO:0071339', 'GO:0071840', 'GO:0080090', 'GO:0090090', 'GO:0090304', 'GO:0097367', 'GO:0110165', 'GO:0120543', 'GO:0120545', 'GO:0140002', 'GO:0140006', 'GO:0140097', 'GO:0140463', 'GO:0140513', 'GO:0140566', 'GO:0140640', 'GO:0140657', 'GO:0140658', 'GO:1901265', 'GO:1901363', 'GO:1902494', 'GO:1902679', 'GO:1902680', 'GO:1990234', 'GO:2000269', 'GO:2000270', 'GO:2001141']"
    chr17,7674904,TCT,T,TP53,frame-shift,yes,"['GO:0000075', 'GO:0000077', 'GO:0000122', 'GO:0000422', 'GO:0000423', 'GO:0000785', 'GO:0000976', 'GO:0000977', 'GO:0000978', 'GO:0000981', 'GO:0000987', 'GO:0001046', 'GO:0001067', 'GO:0001091', 'GO:0001094', 'GO:0001098', 'GO:0001099', 'GO:0001216', 'GO:0001217', 'GO:0001221', 'GO:0001223', 'GO:0001227', 'GO:0001228', 'GO:0001558', 'GO:0001666', 'GO:0001701', 'GO:0001756', 'GO:0001775', 'GO:0001836', 'GO:0002020', 'GO:0002039', 'GO:0002244', 'GO:0002252', 'GO:0002263', 'GO:0002285', 'GO:0002286', 'GO:0002309', 'GO:0002326', 'GO:0002360', 'GO:0002366', 'GO:0002376', 'GO:0002521', 'GO:0002931', 'GO:0003002', 'GO:0003674', 'GO:0003676', 'GO:0003677', 'GO:0003682', 'GO:0003690', 'GO:0003697', 'GO:0003700', 'GO:0003723', 'GO:0003729', 'GO:0003730', 'GO:0003824', 'GO:0005102', 'GO:0005488', 'GO:0005507', 'GO:0005515', 'GO:0005575', 'GO:0005634', 'GO:0005654', 'GO:0005657', 'GO:0005667', 'GO:0005730', 'GO:0005737', 'GO:0005739', 'GO:0005759', 'GO:0005783', 'GO:0005813', 'GO:0005815', 'GO:0005829', 'GO:0005856', 'GO:0005975', 'GO:0005996', 'GO:0006006', 'GO:0006007', 'GO:0006082', 'GO:0006089', 'GO:0006091', 'GO:0006109', 'GO:0006113', 'GO:0006139', 'GO:0006140', 'GO:0006259', 'GO:0006275', 'GO:0006281', 'GO:0006289', 'GO:0006302', 'GO:0006325', 'GO:0006338', 'GO:0006351', 'GO:0006355', 'GO:0006357', 'GO:0006606', 'GO:0006810', 'GO:0006886', 'GO:0006913', 'GO:0006914', 'GO:0006915', 'GO:0006950', 'GO:0006970', 'GO:0006974', 'GO:0006979', 'GO:0006983', 'GO:0006984', 'GO:0006996', 'GO:0007005', 'GO:0007006', 'GO:0007093', 'GO:0007165', 'GO:0007166', 'GO:0007167', 'GO:0007178', 'GO:0007179', 'GO:0007264', 'GO:0007265', 'GO:0007275', 'GO:0007346', 'GO:0007369', 'GO:0007389', 'GO:0007405', 'GO:0007406', 'GO:0007417', 'GO:0007507', 'GO:0007610', 'GO:0007622', 'GO:0007623', 'GO:0008094', 'GO:0008104', 'GO:0008134', 'GO:0008150', 'GO:0008152', 'GO:0008156', 'GO:0008219', 'GO:0008270', 'GO:0008283', 'GO:0008285', 'GO:0008340', 'GO:0008630', 'GO:0008637', 'GO:0009056', 'GO:0009058', 'GO:0009059', 'GO:0009267', 'GO:0009299', 'GO:0009303', 'GO:0009314', 'GO:0009410', 'GO:0009411', 'GO:0009416', 'GO:0009605', 'GO:0009607', 'GO:0009628', 'GO:0009648', 'GO:0009649', 'GO:0009651', 'GO:0009653', 'GO:0009790', 'GO:0009792', 'GO:0009888', 'GO:0009889', 'GO:0009890', 'GO:0009891', 'GO:0009892', 'GO:0009893', 'GO:0009894', 'GO:0009895', 'GO:0009952', 'GO:0009966', 'GO:0009967', 'GO:0009968', 'GO:0009987', 'GO:0010165', 'GO:0010212', 'GO:0010225', 'GO:0010332', 'GO:0010468', 'GO:0010506', 'GO:0010507', 'GO:0010556', 'GO:0010557', 'GO:0010558', 'GO:0010563', 'GO:0010564', 'GO:0010604', 'GO:0010605', 'GO:0010628', 'GO:0010629', 'GO:0010638', 'GO:0010639', 'GO:0010646', 'GO:0010647', 'GO:0010648', 'GO:0010657', 'GO:0010658', 'GO:0010659', 'GO:0010660', 'GO:0010661', 'GO:0010662', 'GO:0010663', 'GO:0010665', 'GO:0010666', 'GO:0010721', 'GO:0010821', 'GO:0010906', 'GO:0010948', 'GO:0012501', 'GO:0014009', 'GO:0014013', 'GO:0014014', 'GO:0015031', 'GO:0015980', 'GO:0016032', 'GO:0016043', 'GO:0016052', 'GO:0016070', 'GO:0016071', 'GO:0016072', 'GO:0016236', 'GO:0016241', 'GO:0016242', 'GO:0016363', 'GO:0016604', 'GO:0016605', 'GO:0016853', 'GO:0017015', 'GO:0017053', 'GO:0019219', 'GO:0019220', 'GO:0019221', 'GO:0019222', 'GO:0019318', 'GO:0019320', 'GO:0019659', 'GO:0019660', 'GO:0019661', 'GO:0019752', 'GO:0019899', 'GO:0019900', 'GO:0019901', 'GO:0019902', 'GO:0019903', 'GO:0019904', 'GO:0021549', 'GO:0022402', 'GO:0022607', 'GO:0023051', 'GO:0023056', 'GO:0023057', 'GO:0030098', 'GO:0030154', 'GO:0030162', 'GO:0030217', 'GO:0030234', 'GO:0030308', 'GO:0030330', 'GO:0030512', 'GO:0030674', 'GO:0030971', 'GO:0031334', 'GO:0031570', 'GO:0031571', 'GO:0031625', 'GO:0031647', 'GO:0031667', 'GO:0031669', 'GO:0031974', 'GO:0032042', 'GO:0032204', 'GO:0032205', 'GO:0032210', 'GO:0032211', 'GO:0032501', 'GO:0032502', 'GO:0032774', 'GO:0032780', 'GO:0032787', 'GO:0032943', 'GO:0032991', 'GO:0033036', 'GO:0033043', 'GO:0033044', 'GO:0033077', 'GO:0033209', 'GO:0033365', 'GO:0033554', 'GO:0034103', 'GO:0034248', 'GO:0034349', 'GO:0034504', 'GO:0034644', 'GO:0034654', 'GO:0034976', 'GO:0035033', 'GO:0035264', 'GO:0035282', 'GO:0035556', 'GO:0035794', 'GO:0035861', 'GO:0036094', 'GO:0036293', 'GO:0036294', 'GO:0036310', 'GO:0040007', 'GO:0040008', 'GO:0040029', 'GO:0042098', 'GO:0042110', 'GO:0042127', 'GO:0042149', 'GO:0042221', 'GO:0042594', 'GO:0042752', 'GO:0042770', 'GO:0042771', 'GO:0042802', 'GO:0042826', 'GO:0042981', 'GO:0043009', 'GO:0043065', 'GO:0043066', 'GO:0043067', 'GO:0043068', 'GO:0043069', 'GO:0043073', 'GO:0043086', 'GO:0043153', 'GO:0043167', 'GO:0043169', 'GO:0043170', 'GO:0043226', 'GO:0043227', 'GO:0043228', 'GO:0043229', 'GO:0043231', 'GO:0043232', 'GO:0043233', 'GO:0043254', 'GO:0043436', 'GO:0043456', 'GO:0043462', 'GO:0043465', 'GO:0043467', 'GO:0043470', 'GO:0043504', 'GO:0043516', 'GO:0043523', 'GO:0043525', 'GO:0043565', 'GO:0043933', 'GO:0044087', 'GO:0044089', 'GO:0044092', 'GO:0044238', 'GO:0044281', 'GO:0044282', 'GO:0044389', 'GO:0044773', 'GO:0044774', 'GO:0044819', 'GO:0044877', 'GO:0045165', 'GO:0045184', 'GO:0045321', 'GO:0045595', 'GO:0045596', 'GO:0045786', 'GO:0045815', 'GO:0045861', 'GO:0045892', 'GO:0045893', 'GO:0045898', 'GO:0045899', 'GO:0045912', 'GO:0045926', 'GO:0045930', 'GO:0045934', 'GO:0045935', 'GO:0045936', 'GO:0045944', 'GO:0045980', 'GO:0046365', 'GO:0046649', 'GO:0046651', 'GO:0046677', 'GO:0046872', 'GO:0046902', 'GO:0046907', 'GO:0046914', 'GO:0046982', 'GO:0046983', 'GO:0048144', 'GO:0048145', 'GO:0048147', 'GO:0048511', 'GO:0048512', 'GO:0048513', 'GO:0048518', 'GO:0048519', 'GO:0048522', 'GO:0048523', 'GO:0048534', 'GO:0048539', 'GO:0048568', 'GO:0048583', 'GO:0048584', 'GO:0048585', 'GO:0048589', 'GO:0048598', 'GO:0048646', 'GO:0048731', 'GO:0048856', 'GO:0048863', 'GO:0048869', 'GO:0050767', 'GO:0050768', 'GO:0050789', 'GO:0050790', 'GO:0050793', 'GO:0050794', 'GO:0050821', 'GO:0050896', 'GO:0051052', 'GO:0051053', 'GO:0051087', 'GO:0051093', 'GO:0051097', 'GO:0051128', 'GO:0051129', 'GO:0051130', 'GO:0051169', 'GO:0051170', 'GO:0051174', 'GO:0051179', 'GO:0051234', 'GO:0051239', 'GO:0051241', 'GO:0051246', 'GO:0051248', 'GO:0051252', 'GO:0051253', 'GO:0051254', 'GO:0051259', 'GO:0051262', 'GO:0051276', 'GO:0051402', 'GO:0051641', 'GO:0051649', 'GO:0051716', 'GO:0051721', 'GO:0051726', 'GO:0051960', 'GO:0051961', 'GO:0060090', 'GO:0060147', 'GO:0060149', 'GO:0060218', 'GO:0060251', 'GO:0060253', 'GO:0060255', 'GO:0060260', 'GO:0060261', 'GO:0060284', 'GO:0060333', 'GO:0060411', 'GO:0060964', 'GO:0060965', 'GO:0060966', 'GO:0060967', 'GO:0061024', 'GO:0061351', 'GO:0061629', 'GO:0061919', 'GO:0062012', 'GO:0062014', 'GO:0062098', 'GO:0062100', 'GO:0065003', 'GO:0065007', 'GO:0065008', 'GO:0065009', 'GO:0070013', 'GO:0070059', 'GO:0070227', 'GO:0070228', 'GO:0070230', 'GO:0070231', 'GO:0070232', 'GO:0070234', 'GO:0070242', 'GO:0070243', 'GO:0070245', 'GO:0070266', 'GO:0070482', 'GO:0070661', 'GO:0070887', 'GO:0070920', 'GO:0071214', 'GO:0071216', 'GO:0071236', 'GO:0071453', 'GO:0071456', 'GO:0071466', 'GO:0071478', 'GO:0071479', 'GO:0071480', 'GO:0071482', 'GO:0071494', 'GO:0071705', 'GO:0071840', 'GO:0071887', 'GO:0071889', 'GO:0072089', 'GO:0072091', 'GO:0072331', 'GO:0072332', 'GO:0072593', 'GO:0072594', 'GO:0072716', 'GO:0072717', 'GO:0080090', 'GO:0080134', 'GO:0080135', 'GO:0090092', 'GO:0090101', 'GO:0090199', 'GO:0090200', 'GO:0090287', 'GO:0090304', 'GO:0090398', 'GO:0090399', 'GO:0090400', 'GO:0090403', 'GO:0090559', 'GO:0090734', 'GO:0097190', 'GO:0097193', 'GO:0097252', 'GO:0097300', 'GO:0097371', 'GO:0097718', 'GO:0098772', 'GO:0104004', 'GO:0110165', 'GO:0120543', 'GO:0120545', 'GO:0140097', 'GO:0140110', 'GO:0140296', 'GO:0140297', 'GO:0140640', 'GO:0140657', 'GO:0140666', 'GO:0140677', 'GO:0140693', 'GO:0140888', 'GO:0141091', 'GO:0141124', 'GO:0141137', 'GO:0141187', 'GO:1900117', 'GO:1900119', 'GO:1900368', 'GO:1900369', 'GO:1900542', 'GO:1900543', 'GO:1901003', 'GO:1901524', 'GO:1901525', 'GO:1901698', 'GO:1901699', 'GO:1901700', 'GO:1901701', 'GO:1901796', 'GO:1901987', 'GO:1901988', 'GO:1901990', 'GO:1901991', 'GO:1902031', 'GO:1902108', 'GO:1902253', 'GO:1902531', 'GO:1902533', 'GO:1902679', 'GO:1902680', 'GO:1902692', 'GO:1902749', 'GO:1902806', 'GO:1902807', 'GO:1902893', 'GO:1902895', 'GO:1903047', 'GO:1903131', 'GO:1903146', 'GO:1903147', 'GO:1903450', 'GO:1903451', 'GO:1903798', 'GO:1903799', 'GO:1903844', 'GO:1904023', 'GO:1904024', 'GO:1904356', 'GO:1904357', 'GO:1905710', 'GO:1905856', 'GO:1990144', 'GO:1990782', 'GO:1990814', 'GO:1990837', 'GO:1990841', 'GO:2000026', 'GO:2000045', 'GO:2000106', 'GO:2000108', 'GO:2000134', 'GO:2000142', 'GO:2000144', 'GO:2000177', 'GO:2000178', 'GO:2000269', 'GO:2000278', 'GO:2000279', 'GO:2000377', 'GO:2000378', 'GO:2000379', 'GO:2000628', 'GO:2000630', 'GO:2000647', 'GO:2000772', 'GO:2000774', 'GO:2001141', 'GO:2001233', 'GO:2001235', 'GO:2001242', 'GO:2001244', 'GO:2001251']"
    chr7,117587806,G,A,CFTR,missense,,"['GO:0000166', 'GO:0002791', 'GO:0002793', 'GO:0003006', 'GO:0003674', 'GO:0003824', 'GO:0005215', 'GO:0005216', 'GO:0005217', 'GO:0005253', 'GO:0005254', 'GO:0005260', 'GO:0005488', 'GO:0005515', 'GO:0005524', 'GO:0005575', 'GO:0005634', 'GO:0005737', 'GO:0005765', 'GO:0005768', 'GO:0005769', 'GO:0005774', 'GO:0005783', 'GO:0005789', 'GO:0005829', 'GO:0005886', 'GO:0006066', 'GO:0006629', 'GO:0006694', 'GO:0006695', 'GO:0006810', 'GO:0006811', 'GO:0006820', 'GO:0006821', 'GO:0006833', 'GO:0006869', 'GO:0006873', 'GO:0006885', 'GO:0006904', 'GO:0006950', 'GO:0008150', 'GO:0008152', 'GO:0008200', 'GO:0008202', 'GO:0008203', 'GO:0008509', 'GO:0008514', 'GO:0008610', 'GO:0009058', 'GO:0009653', 'GO:0009887', 'GO:0009986', 'GO:0009987', 'GO:0010008', 'GO:0010359', 'GO:0010646', 'GO:0010647', 'GO:0010817', 'GO:0012506', 'GO:0014074', 'GO:0015075', 'GO:0015103', 'GO:0015106', 'GO:0015108', 'GO:0015267', 'GO:0015276', 'GO:0015318', 'GO:0015399', 'GO:0015698', 'GO:0015701', 'GO:0015711', 'GO:0015850', 'GO:0015918', 'GO:0016020', 'GO:0016125', 'GO:0016126', 'GO:0016247', 'GO:0016248', 'GO:0016323', 'GO:0016324', 'GO:0016462', 'GO:0016787', 'GO:0016817', 'GO:0016818', 'GO:0016853', 'GO:0016887', 'GO:0017076', 'GO:0017081', 'GO:0017111', 'GO:0017157', 'GO:0019725', 'GO:0019869', 'GO:0019899', 'GO:0019904', 'GO:0021700', 'GO:0022406', 'GO:0022412', 'GO:0022414', 'GO:0022803', 'GO:0022804', 'GO:0022834', 'GO:0022836', 'GO:0022857', 'GO:0022898', 'GO:0023051', 'GO:0023056', 'GO:0030003', 'GO:0030165', 'GO:0030301', 'GO:0030554', 'GO:0030641', 'GO:0030659', 'GO:0030660', 'GO:0030662', 'GO:0030665', 'GO:0030666', 'GO:0030669', 'GO:0031090', 'GO:0031410', 'GO:0031901', 'GO:0031982', 'GO:0032024', 'GO:0032409', 'GO:0032411', 'GO:0032412', 'GO:0032414', 'GO:0032501', 'GO:0032502', 'GO:0032553', 'GO:0032555', 'GO:0032559', 'GO:0032879', 'GO:0032880', 'GO:0032991', 'GO:0033554', 'GO:0033993', 'GO:0034220', 'GO:0034702', 'GO:0034707', 'GO:0034762', 'GO:0034764', 'GO:0034765', 'GO:0034767', 'GO:0034976', 'GO:0035377', 'GO:0035381', 'GO:0035639', 'GO:0035774', 'GO:0036094', 'GO:0042044', 'GO:0042045', 'GO:0042221', 'GO:0042391', 'GO:0042475', 'GO:0042476', 'GO:0042592', 'GO:0042626', 'GO:0043167', 'GO:0043168', 'GO:0043225', 'GO:0043226', 'GO:0043227', 'GO:0043229', 'GO:0043231', 'GO:0043269', 'GO:0043270', 'GO:0044070', 'GO:0044093', 'GO:0044238', 'GO:0044281', 'GO:0044283', 'GO:0044877', 'GO:0045921', 'GO:0046165', 'GO:0046683', 'GO:0046883', 'GO:0046887', 'GO:0048240', 'GO:0048278', 'GO:0048469', 'GO:0048518', 'GO:0048522', 'GO:0048609', 'GO:0048646', 'GO:0048869', 'GO:0048871', 'GO:0048878', 'GO:0050708', 'GO:0050714', 'GO:0050789', 'GO:0050793', 'GO:0050794', 'GO:0050796', 'GO:0050801', 'GO:0050878', 'GO:0050891', 'GO:0050896', 'GO:0051046', 'GO:0051047', 'GO:0051049', 'GO:0051050', 'GO:0051087', 'GO:0051094', 'GO:0051179', 'GO:0051222', 'GO:0051223', 'GO:0051234', 'GO:0051239', 'GO:0051453', 'GO:0051454', 'GO:0051591', 'GO:0051640', 'GO:0051649', 'GO:0051716', 'GO:0055037', 'GO:0055038', 'GO:0055080', 'GO:0055082', 'GO:0055085', 'GO:0060081', 'GO:0060341', 'GO:0060627', 'GO:0061178', 'GO:0065007', 'GO:0065008', 'GO:0065009', 'GO:0070167', 'GO:0070169', 'GO:0070170', 'GO:0070172', 'GO:0070173', 'GO:0070175', 'GO:0070201', 'GO:0070633', 'GO:0070887', 'GO:0071320', 'GO:0071396', 'GO:0071695', 'GO:0071889', 'GO:0090087', 'GO:0090276', 'GO:0090277', 'GO:0097186', 'GO:0097305', 'GO:0097306', 'GO:0097367', 'GO:0097708', 'GO:0098588', 'GO:0098590', 'GO:0098656', 'GO:0098660', 'GO:0098661', 'GO:0098772', 'GO:0098796', 'GO:0098852', 'GO:0099095', 'GO:0099106', 'GO:0099142', 'GO:0106138', 'GO:0110165', 'GO:0120543', 'GO:0120544', 'GO:0140029', 'GO:0140056', 'GO:0140359', 'GO:0140657', 'GO:0140678', 'GO:0140962', 'GO:0141108', 'GO:0141110', 'GO:1901265', 'GO:1901363', 'GO:1901529', 'GO:1901654', 'GO:1901655', 'GO:1901698', 'GO:1901699', 'GO:1901700', 'GO:1901701', 'GO:1902476', 'GO:1902495', 'GO:1902652', 'GO:1902653', 'GO:1902943', 'GO:1903530', 'GO:1903532', 'GO:1903793', 'GO:1903795', 'GO:1903797', 'GO:1903829', 'GO:1903959', 'GO:1903961', 'GO:1904321', 'GO:1904322', 'GO:1904951', 'GO:1990351', 'GO:2000026']"

