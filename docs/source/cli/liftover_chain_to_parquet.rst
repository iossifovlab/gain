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

The tool also refuses an output file that is the input file, and an existing
output file that is write-protected. If a write fails, an existing output file
does not change.

The tool writes the table to a temporary directory next to the output file, and
then replaces the output file. It therefore needs write permission on the
directory of the output file, also when the output file already exists.

The new file keeps the owner, the group and the mode of the file that it
replaces. If you may not set that owner or that group, the tool copies the
finished table into the existing file. In this case only, a failed copy can
damage the existing file.

For an output such as ``/dev/stdout``, the tool writes the table directly and
replaces no file.

Option reference
----------------

.. argparse::
    :module: gain.genomic_resources.liftover_chain_to_parquet
    :func: _build_argument_parser
    :prog: liftover_chain_to_parquet
    :nodescription:
