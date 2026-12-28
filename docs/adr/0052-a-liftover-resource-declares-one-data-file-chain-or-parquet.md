# 52. A liftover resource declares one data file, a chain file or a Parquet block table

- **Status:** accepted
- **Date:** 2026-12-23
- **Issues:** [gain#2781](https://github.com/iossifovlab/gain/issues/2781) (the
  command), [gain#2782](https://github.com/iossifovlab/gain/issues/2782) (the two
  formats), [gain#2783](https://github.com/iossifovlab/gain/issues/2783) (the
  check in the repair),
  [grr_species#5](https://github.com/iossifovlab/grr_species/issues/5) and
  [grr_species#6](https://github.com/iossifovlab/grr_species/issues/6) (the 18
  resources)
- **Amends:** [ADR 0051](0051-a-liftover-chain-is-read-from-a-parquet-block-table-with-duckdb.md).
  The repair no longer builds the block table. The table layout, the row order,
  the compression and the DuckDB queries of ADR 0051 stay.

## Context

ADR 0051 made the repair build `statistics/blocks.parquet` from the chain file.
The liftover annotator used the table when the table existed. So `filename` named
the chain file, and GAIn read another file that the config did not name.

The code was on `master` on 2026-12-23, and no release had it. The 18 liftover
resources of `grr_species` had a table. The liftover resources of the public
`grr` and `grr_sfari` had none, and their chain files had at most 2.1 MiB.

## Decision

1. **`filename` names the one data file that GAIn reads.** The file is a UCSC
   chain file or a Parquet block table. GAIn ignores `statistics/blocks.parquet`.
2. **An optional `format` field holds `chain` or `parquet`.** When `format` is
   absent, a `filename` that ends in `.parquet` means `parquet`. Every other name
   means `chain`. An explicit `format` always wins.
3. **`LiftoverChain` has one interface for both formats.** `convert_coordinate`
   converts one position, and `convert_coordinates` converts a batch.
   `lookup_coordinate`, `lookup_coordinates`, `has_block_table` and
   `MissingBlockTableError` go away before a release has them.
4. **The command `liftover_chain_to_parquet <input> <output>` makes the table.**
   It refuses a chain file with overlapping source blocks. Such a chain stays in
   the `chain` format.
5. **The checks follow [ADR 0008](0008-scan-owns-validation.md).** `open()` reads
   the Parquet footer and refuses a file with wrong columns or types. The repair
   reads the rows and refuses a table that has a null in `chrom`, `start` or
   `end`, a block whose `end` is not greater than its `start`, rows that are not
   sorted, or overlapping source blocks.

## Considered options

- **Keep the build in the repair, and also accept a Parquet `filename`.** No
  resource must change. But a resource in the `chain` format can still be read
  from Parquet, so `format` does not say what GAIn reads.
- **Stop the build, and read an old table for a limited time.** The resources can
  change one by one. But the fallback is code to remove later, and no repair
  refreshes the old table.
- **Detect the format from the first bytes of the file.** This handles any file
  name. But it reads the data file before GAIn knows the format, and a cached GRR
  can download the whole file for it.
- **A `grr_manage` command that also edits `genomic_resource.yaml`.** The manual
  edit is one line, and a plain YAML rewrite loses the comments of the curator.

## Consequences

- A large chain is slow until its curator converts it. Without a table,
  `mm39_to_hg38` took 268 s and about 22 GB to load (ADR 0051).
- GAIn 2026.12.0 and older cannot read a resource in the `parquet` format.
  So a GAIn release with this change comes before the change of the
  `grr_species` resources.
- A loop over `convert_coordinate` is slow on the `parquet` format, because each
  call is one DuckDB query. A caller with many positions uses
  `convert_coordinates`.
- The 18 resources of `grr_species` change before the new GAIn goes to gainweb.
  Each one keeps `statistics/blocks.parquet` until that deploy, and it leaves out
  `format`, because the older code refuses an unknown key.
- A converted resource keeps its chain file as the source of the table.
