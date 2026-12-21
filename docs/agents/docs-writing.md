# Docs writing

## Editing docs/ or a docstring under core/gain

The Sphinx build pulls an auto-generated module tree from `core/gain` and runs `sphinx-build -W`: any warning or docutils error, including one from a docstring, fails `build_docs.sh` and turns the branch red (#1220). `Build docs` runs on every branch, `Deploy docs` on master only. Pre-move history lives in `iossifovlab/gpf_documentation`.

- The root defines only the `docs` group and each member defines its own `dev`, so `uv sync --group dev --group docs` fails. To get both, run `uv sync --all-packages --group dev --group docs`.
- A green `-W` build does not prove a page renders right. A docstring continuation line de-indented flush with the field names renders as a phantom field, and a `:class:` or `:meth:` role that does not resolve, for example an unqualified name of another module, renders as plain code; neither warns. Qualify the role (`~gain.annotation.annotator_base.AnnotatorBase`) and check the rendered page in `docs/build/html/`.
- An inline literal glued to a letter (``` ``chdir``s ```) fails the build, but docutils reports it at the first line of the paragraph, so read the whole paragraph.
- `docs/source/conf.py` drops the facade-path anchors of re-exported classes. An explicit `.. autoclass::` on a curated page still registers the anchor at the dotted path that it names, facade form included.

```bash
uv sync --group docs
bash docs/build_docs.sh && open docs/build/html/index.html
```

## The API section of a resource page

The Gene Models page is the pattern (epic #1893). Each page of the "Genomic resources" chapter gets the same API section, one page per PR. Order: scores (Position, Allele, Fragment, then Genomic scores), reference genomes, repositories, liftover chains, gene scores, gene set collections, data frames and AnnData, histograms, adding a resource type.

1. **Package block.** The section starts with a sentence that names the defining module. When `gain.grr` also exports a class of the page, add one sentence that names it as ``grr.<Name>``, for example "``GeneModels`` is also exported by ``gain.grr``, as ``grr.GeneModels``". Examples import the package as `import gain.grr as grr`, call it as `grr.build_genomic_resource_repository()` and name a repository `repo`; the chapter intro states this. The base slice (see #1899) adds a test that compares the ``grr.<Name>`` names of a page with `gain.grr.__all__`.
2. **Outline.** A hand-written `autosummary` lists each class and its members, then the `autoclass` entries with `:members:`. No stub files are generated. `core/tests/small/test_docs_autosummary_outline.py` fails when the outline and the class disagree. The base slice makes it find each `autoclass` on a page; a page that is not rolled out yet sits on its skip list, and the page's slice removes it.
3. **Inherited members.** An outline lists the members that a class defines itself. A subclass page adds an "Inherited from `<Base>`" outline of links to the one entry on the base class page. The test checks that list too.
4. **Docstrings.** Numpy style (`Parameters`, `Returns`, `Raises`) for each public member. Say what `None` and an empty result mean. A property keeps a one-line summary. A dataclass, a named tuple or an exception describes its fields in the class docstring (`Attributes`), so the outline does not list them.
5. **Not user API.** A member that is public by name but is a hook for the engine or for subclass authors gets `:meta private:` in its docstring. Sphinx skips it and so does the test. The PR body lists these members.
6. **Narrative.** A docstring converted to numpy style loses its history and design rationale, as the docstring rule below requires. The text moves to a code comment above the definition. The PR body lists each sentence about behaviour that moved.
7. **Builders.** The `gain.grr` builder pair of a resource gets full `Parameters` and `Returns`. The pair's reference entries (`autofunction`, listed in the outline) live in the API section of the resource's page. The generic score pair goes on Genomic scores. The repository and genomic-context functions go on Repositories.
8. **Check.** `bash docs/build_docs.sh` passes with `-W`, and the outline test passes.

## ADRs and the glossary

- `docs/adr/` records what was chosen, why it was scoped that way, and what it cost. **Read the relevant ADR before changing the area it covers**; `docs/adr/README.md` has the convention, including how ADRs divide labour with the module-header "ledger" docstrings some `__init__.py` files carry. ADRs are internal and sit outside `docs/source/`.
- `GLOSSARY.md` fixes what the words mean: the terms this project uses and the ambiguities that have caused bugs (which of two things "searching by label" means; what "the label is not present in this GRR" can each be). It is grown a term at a time. **Check it before naming a concept.**

## Class and method docstrings

A docstring says what the code does *now*; it does not narrate how it got that way: no "renamed from X", no "used to be a generator", no benchmark numbers from the change, no "#239 rejected this". Where each thing goes:

| Content | Home |
| --- | --- |
| What it does, requires, returns, how to call it | the docstring |
| Why the code has this shape; a rejected alternative | an ADR (`docs/adr/`) |
| A name that changed or vanished on a package's public surface | that package's `__init__.py` ledger |
| What changed in this commit and why | the commit message |
| The measurement that justified a change | the ADR, or the PR body |

Test: read it as someone who never saw the old code; a sentence that only makes sense if you knew the previous version is history, cut it. Applies to new and edited docstrings; do not rewrite untouched ones in an unrelated PR.
