#!/bin/bash
# The conda-forge builds of DuckDB 2 need AVX2 (#2738). On a CPU without
# AVX2, `import duckdb` of DuckDB 2 stops the process with SIGILL
# ("Fatal Python error: Illegal instruction"). The recipe of gain-core
# allows `python-duckdb >=1.5,<3`, so an unpinned solve on such an agent
# takes DuckDB 2. ADR 0049 records the pin of this script.
#
# Two commands. Each reads the CPU flags from a cpuinfo file, never the
# host name: a container sees the CPU flags of the host in /proc/cpuinfo.
#
#   duckdb_avx2.sh extra-specs [CPUINFO]
#       Print the extra solver specs, one for each line: `python-duckdb<2`
#       when the flags have no `avx2`, nothing when they have it.
#
#   duckdb_avx2.sh check-version CPUINFO PACKAGE_LIST
#       Print the DuckDB version of PACKAGE_LIST, the output of
#       `micromamba list` (or `conda list`) of the env. Without `avx2`,
#       exit 1 when the major version is not 1. With `avx2`, any version
#       passes. Exit 1 also when PACKAGE_LIST has no python-duckdb.
#
# The script reads the version from the package list and never imports
# duckdb: on a CPU without AVX2, the import of DuckDB 2 stops with SIGILL
# before any message prints. It needs only bash and awk, because
# run.sh calls it before the solve, in an image without Python.
#
# Exit codes: 0 = ok, 1 = the version check failed, 2 = bad usage or an
# unreadable input.
set -euo pipefail

usage() {
    echo "usage: $0 extra-specs [CPUINFO]" >&2
    echo "       $0 check-version CPUINFO PACKAGE_LIST" >&2
    exit 2
}

# Exit 0 when the flags of CPUINFO have avx2, 1 when they do not.
has_avx2() {
    local cpuinfo="$1"
    if [ ! -r "$cpuinfo" ]; then
        echo "ERROR: cannot read the cpuinfo file $cpuinfo" >&2
        exit 2
    fi
    # One reader, no pipe: with pipefail, `grep | grep -q` fails when
    # `grep -q` stops at the first match and the first grep gets SIGPIPE,
    # and a real /proc/cpuinfo is larger than a pipe buffer.
    awk '/^flags[[:space:]]*:/ {
             for (i = 1; i <= NF; i++) if ($i == "avx2") found = 1
         }
         END { exit !found }' "$cpuinfo"
}

extra_specs() {
    local cpuinfo="${1:-/proc/cpuinfo}"
    if ! has_avx2 "$cpuinfo"; then
        echo "python-duckdb<2"
    fi
}

check_version() {
    local cpuinfo="$1" packages="$2" version
    if [ ! -r "$packages" ]; then
        echo "ERROR: cannot read the package list $packages" >&2
        exit 2
    fi
    version="$(awk '$1 == "python-duckdb" { print $2; exit }' "$packages")"
    if [ -z "$version" ]; then
        echo "ERROR: the package list has no python-duckdb" >&2
        exit 1
    fi
    if ! has_avx2 "$cpuinfo" && [ "${version%%.*}" != "1" ]; then
        echo "ERROR: this CPU has no AVX2, so the env needs" \
             "python-duckdb 1.x, but the solve installed python-duckdb" \
             "$version" >&2
        exit 1
    fi
    echo "python-duckdb $version"
}

case "${1:-}" in
    extra-specs)
        [ "$#" -le 2 ] || usage
        extra_specs "${2:-}"
        ;;
    check-version)
        [ "$#" -eq 3 ] || usage
        check_version "$2" "$3"
        ;;
    *)
        usage
        ;;
esac
