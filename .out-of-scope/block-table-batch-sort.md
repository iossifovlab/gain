# A block table lookup does not sort its batch

`BlockTableReader.lookup` gives the positions of a batch to the
`ASOF JOIN` in the input order. The lookup does not sort the batch by
contig and position, and it stays that way.

## Why this is out of scope

gain#2756 asked for the sort after a measurement on a local table of the
chain `mouse/liftover/mm39_to_hg38`. There, 1,000,000 positions took
572 s in random order and 12 s in sorted order. The issue took the order
inside each batch as the cause.

The order inside a batch has no effect on the time. The number of row
groups that the batch covers sets the time. The query reads only the
contigs and the position range of the batch (ADR 0051). A batch from a
sorted input covers a few row groups. A batch from an input in random
order covers the whole genome, so each batch reads the whole table. A
sort of that batch does not make its range smaller.

| Batch of 10,000 positions | Input order | Reordered in the batch | Row groups in range |
| ------------------------- | ----------- | ---------------------- | ------------------- |
| From a sorted input       | 0.09-0.20 s | 0.08-0.19 s (shuffled) | 5-29 of 309         |
| From a random input       | 2.35-2.48 s | 2.36-2.38 s (sorted)   | 309 of 309          |

(Measured 2026-12-23 at gain `e177d7789` with DuckDB 2.0.1, 3 batches for
each row, on a host with 32 cores. The table was a local copy with 30.8
million blocks. The two orders of each batch gave equal results. DuckDB
1.5.6 gave the same picture with `asof_loop_join_threshold = 0`. Its
default is slow for every order: see gain#2775.)

A user with an unsorted TSV or CSV file can sort the whole file with
`prepare_tabular` before the annotation. Each batch then covers a small
range.

## What is still in scope

**Fewer row groups for each batch.** A change that makes a batch read
less of the table is a different proposal. It needs a measurement on a
real chain, with batches from an input in random order.

## Prior requests

- iossifovlab/gain#2756 -- "Sort a batch of block table lookups by contig
  and position"
