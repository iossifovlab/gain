# 51. A liftover chain is read from a Parquet block table with DuckDB

- **Status:** accepted; the build in the repair amended by
  [ADR 0052](0052-a-liftover-resource-declares-one-data-file-chain-or-parquet.md)
- **Date:** 2026-12-16
- **Issues:** [gain#2656](https://github.com/iossifovlab/gain/issues/2656) (the
  choice), [gain#2653](https://github.com/iossifovlab/gain/issues/2653) (the
  build)

## Context

Gain read each liftover chain whole with `pyliftover`. On gainweb on Dec 11,
the load of the mouse chain `mm39_to_hg38` took 268 s and about 22 GB. The
chain has 30.8 million blocks. The proxy answered 502.

`annotate_vcf` and `annotate_columns` annotated one allele at a time by
default (`--batch-size 0`), and the gainweb jobs passed no batch size.

On one Mac, with the real mm39 block table:

| Option | 1M positions | Memory |
| --- | --- | --- |
| Tabix block table, `pysam`, one lookup each | about 2 min sorted, 25 min random | 30 MiB |
| Parquet, one DuckDB point query each | about 4.4 h | small |
| `.duckdb` file, one point query each | about 25 min | small |
| Parquet, `ASOF JOIN` over the whole file per batch | 7.8 s | 2.8 GB |
| Parquet, `ASOF JOIN` per batch of 10,000, filtered to the batch range | about 9 s | about 0.4 GB more |

Of the 25 chains in `grr`, `grr_sfari` and `grr_species`, only `hs1_to_hg19`
has overlapping source blocks: 6 blocks, 16,568 bases.

## Decision

- A liftover chain gets a **block table**: a Parquet file with one row for
  each aligned block. A row holds `chrom, start, end, tchrom, tstart, tend,
  strand, score, chain_id`. `[tstart, tend)` is on the forward strand of the
  target. Rows are sorted by `chrom, start`, compressed with zstd, with
  100,000 rows in each row group.
- `grr_manage repair` builds the table from the chain file, as a statistics
  build task of the chain, into the `statistics/` folder of the resource. The
  hash of the task covers the chain file.
- The repair builds no table for a chain whose source blocks overlap, and logs
  a warning. The `pyliftover` result for an overlap is the block with the
  highest chain score, which an `ASOF JOIN` does not give.
- The liftover annotator lifts a batch with one DuckDB `ASOF JOIN`. The query
  first filters the table to the contigs and the position range of the batch.
  A single allele uses one point query.
- `annotate_vcf`, `annotate_columns` and the gainweb jobs default to batches
  of 10,000.
- DuckDB becomes a dependency of gain-core. It reads the table through the
  fsspec filesystem of the GRR, so it needs no `httpfs` extension.
- A chain with no table falls back to `pyliftover`, which loads the chain.
  `pyliftover` also stays as the reference of the comparison tests.

## Considered options

- **Tabix block table.** No new dependency and 30 MiB, but about 2 min for 1M
  sorted positions and 25 min in random order.
- **A DuckDB point query for each lookup**, from Parquet or a `.duckdb` file.
  Too slow at 0.74 to 7.95 ms for each lookup.
- **Memory-mapped numpy arrays.** 2 to 3 µs for each lookup, but a format that
  only gain reads, and a plain http GRR has no local file to map.
- **An interval join for every chain.** Exact for overlaps, but about 70 times
  slower than the `ASOF JOIN`.

## Consequences

- A GRR that is not repaired has no table, and its chains load as before.
- An exact result for an overlapping chain needs a split of its blocks in the
  builder. The table format stays the same.
