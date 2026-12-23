liftover_chain_to_parquet
=========================

``liftover_chain_to_parquet`` converts a UCSC chain file to a Parquet block
table. The table has one row for each aligned block of the chain file, sorted
by source chromosome and start position.

The tool reads a file whose name ends in ``.gz`` as gzip, and any other file as
plain text.

Example
-------

.. code-block:: bash

    liftover_chain_to_parquet mm39ToHg38.over.chain.gz mm39ToHg38.parquet

Converts a gzipped chain file. The tool overwrites an output file that already
exists.

Refused chain files
-------------------

The tool refuses these chain files:

* A file whose source blocks overlap. The error gives the number of
  overlapping blocks.
* A malformed file. For a bad number, the error shows the line.
* A file with no aligned blocks.

For a refused file, the tool prints a one-line error and exits with a status
that is not zero. It creates no output file, and it does not change an output
file that already exists.

The tool also refuses an output file that is the input file. If a write fails, an
existing output file does not change.

Option reference
----------------

.. argparse::
    :module: gain.genomic_resources.liftover_chain_to_parquet
    :func: _build_argument_parser
    :prog: liftover_chain_to_parquet
    :nodescription:
