#!/bin/bash
# Entry point of the gain-conda-integration image (#1429). Runs inside
# the container; see the Dockerfile next to it for the mounts and the
# UID it expects.
#
# 1. Index the archived gain-core .conda into a local file channel.
# 2. Solve `gain-core==<version off the filename>` plus the test-only
#    packages from `file:///channel, conda-forge, bioconda`, in that
#    order, with --override-channels --strict-channel-priority. The
#    iossifovlab channel is deliberately absent so a PUBLISHED gain-core
#    can never shadow the package under test (same reasoning as
#    gpf#916 for gpf-docs-e2e).
# 3. Assert the installed gain is the one from the .conda, then run
#    the small tier (core/tests minus tests/integration), then
#    tests/integration, from the test bed with python -m pytest (#1514).
#
# Every input has a default matching the Dockerfile's mounts; the job
# overrides only PYTHON_VERSION (empty = unpinned, what a user's
# `mamba create` sees; the nightly matrix of #1430 pins it).
#
# One exception to the unpinned solve (#2738, ADR 0049): on a CPU without
# AVX2, duckdb_avx2.sh adds `python-duckdb<2`, because the conda-forge
# builds of DuckDB 2 need AVX2. The getting-started docs tell a user on
# such a CPU to add the same pin. After the solve, the same script checks
# the DuckDB version that the solve picked.
#
# The package cache, $MAMBA_ROOT_PREFIX/pkgs, is the agent's
# ${HOME}/conda_pkgs_cache, bind-mounted by the job and shared with the
# root pipeline's `Conda packages` stage and the spliceai/vep integration
# jobs (#1602). The rules are the ones conda-builder/verify_packages.sh
# sets out, with one deliberate difference:
#
# - The create runs under flock(1) on $PKGS/.verify.lock, the lock file
#   verify_packages.sh uses, so installs from every job on the agent
#   serialise. micromamba's own cache lock is best-effort: when another
#   process holds it, it warns "Cannot lock" and carries on (#1601).
#   Only the create is locked, never the test tiers.
# - Default linking, i.e. COPIES out of the cache (the cache and the env
#   sit on different mounts, so no hardlinks), NOT --always-softlink.
#   The env lives for the whole run, and two runs of the SAME gain-core
#   overlap as a matter of course -- the nightly starts its pinned-Python
#   runs together against one artefact. Each run removes its own
#   gain-core entry from the cache on exit; with softlinks the first to
#   finish would pull the files out from under the other's env mid-test.
#   A copied env does not need the cache once the create returns.
# - The local channel gets a per-run path, so its URL -- and so its
#   repodata cache entry -- is never shared with a concurrent run that
#   indexed a different artefact into the same path.
# - The installed gain-core must be the artefact byte for byte: the
#   version is commit + date, so a same-day rebuild of a commit reuses
#   the filename with different bytes.
# - On exit, pass or fail, this run's gain-core entry and its channel's
#   repodata are removed from the cache, under the same lock. Third-party
#   packages stay.
set -euo pipefail

CONDA_DIST="${CONDA_DIST:-/dist/conda}"
REPORTS="${REPORTS:-/reports}"
TESTBED="${TESTBED:-/testbed/core}"
PYTHON_VERSION="${PYTHON_VERSION:-}"
: "${GRR_INTEGRATION_DIR:?GRR_INTEGRATION_DIR must point at the mounted grr_seqpipe tree}"
: "${MAMBA_ROOT_PREFIX:?MAMBA_ROOT_PREFIX must be set; its pkgs/ is the package cache}"

PKGS="$MAMBA_ROOT_PREFIX/pkgs"
LOCK="$PKGS/.verify.lock"
export CONDA_PKGS_DIRS="$PKGS"
mkdir -p "$PKGS"
CHANNEL="$(mktemp -d /tmp/channel.XXXXXX)"
ENV_PREFIX=/tmp/env

# --- 1. exactly one gain-core artefact, version off its filename -------
# rattler-build names it <name>-<version>-<build string>.conda, e.g.
# gain-core-2026.9.3.post1.dev13+gef302691a-pyh4616a5c_0.conda. The
# version is everything between the name and the LAST dash.
shopt -s nullglob
artefacts=("$CONDA_DIST"/gain-core-*.conda)
shopt -u nullglob
if [ "${#artefacts[@]}" -ne 1 ]; then
    echo "ERROR: expected exactly one gain-core-*.conda in $CONDA_DIST," \
         "found ${#artefacts[@]}:" >&2
    printf '  %s\n' "${artefacts[@]}" >&2
    exit 1
fi
artefact="${artefacts[0]}"
stem="$(basename "$artefact" .conda)"
stem="${stem#gain-core-}"
VERSION="${stem%-*}"
echo "package under test: $(basename "$artefact")"
echo "version: $VERSION"

cleanup() {
    local started=$SECONDS state
    exec 9>"$LOCK"
    flock 9
    rm -rf "$PKGS/gain-core-$VERSION-"*
    # Repodata cache entries of this run's channel; the state file next
    # to each names the URL it was fetched from.
    for state in "$PKGS"/cache/*.state.json; do
        [ -e "$state" ] || continue
        if grep -q "\"file://$CHANNEL/" "$state"; then
            rm -f "${state%.state.json}".*
        fi
    done
    flock -u 9
    echo "=== cache cleanup $((SECONDS - started)) s"
}
trap cleanup EXIT

# --- 2. local channel + solve -----------------------------------------
rm -rf "$ENV_PREFIX"
# The package is noarch, but libmamba also asks the channel for the
# host platform's subdir and warns for every missing repodata variant;
# an empty linux-64 gets indexed too and keeps the log clean.
mkdir -p "$CHANNEL/noarch" "$CHANNEL/linux-64"
cp "$artefact" "$CHANNEL/noarch/"
rattler-index fs "$CHANNEL"
test -f "$CHANNEL/noarch/repodata.json" \
    || { echo "ERROR: rattler-index wrote no noarch/repodata.json" >&2; exit 1; }

# Test-only packages: what the tiers import that gain-core does not pull
# in. pytest-xdist for the small tier's -n 5; fonttools + brotli-python
# because the vendored-fonts tests decode WOFF2 directly; scanpy for the
# integration tier's reader-drift tests. pytestarch is deliberately
# absent: test_architecture.py is excluded below. pytest is pinned to
# the version uv.lock pins, so a red here reproduces in a local uv venv;
# Python stays unpinned to see what a user's `mamba create` sees, but
# no user installs pytest. tests/test_conda_deps.py fails the uv gate
# when the two versions differ (#2057).
specs=("gain-core==$VERSION" "pytest==9.2.0" "pytest-mock" "pytest-xdist"
       "fonttools" "brotli-python" "scanpy")
if [ -n "$PYTHON_VERSION" ]; then
    specs+=("python=$PYTHON_VERSION")
fi
# The conda-forge builds of DuckDB 2 need AVX2, and `import duckdb` of
# DuckDB 2 stops with SIGILL on a CPU without it (#2738). On such an
# agent the script prints `python-duckdb<2`, the pin that the docs tell a
# user on such a CPU to add (ADR 0049). It reads the CPU flags, never the
# host name: the container sees the flags of the host.
cpu_specs="$(bash /opt/conda-integration/duckdb_avx2.sh extra-specs)"
mapfile -t cpu_spec_list <<< "$cpu_specs"
if [ -n "$cpu_specs" ]; then
    specs+=("${cpu_spec_list[@]}")
fi
echo "solving: ${specs[*]}"
# Printed with the flags spelled out so the console log is the evidence
# that no other channel took part (acceptance criterion of #1429).
started=$SECONDS
set -x
flock "$LOCK" micromamba create -y -p "$ENV_PREFIX" \
    --override-channels --strict-channel-priority \
    -c "file://$CHANNEL" -c conda-forge -c bioconda \
    "${specs[@]}"
set +x
echo "=== solve + install $((SECONDS - started)) s (including any wait for $LOCK)"

# Installed = artefact: the sha256 conda-meta records for the installed
# gain-core against the file copied from the upstream build.
installed_sha=$("$ENV_PREFIX/bin/python" -c \
    'import json, sys; print(json.load(open(sys.argv[1]))["sha256"])' \
    "$ENV_PREFIX/conda-meta/$(basename "$artefact" .conda).json")
artefact_sha=$(sha256sum "$artefact" | cut -d' ' -f1)
if [ "$installed_sha" != "$artefact_sha" ]; then
    echo "ERROR: the installed gain-core is not the artefact under test:" >&2
    echo "  installed sha256 $installed_sha" >&2
    echo "  artefact  sha256 $artefact_sha ($(basename "$artefact"))" >&2
    exit 1
fi
echo "installed = artefact: $(basename "$artefact") ($artefact_sha)"

# The DuckDB that the solve picked. On a CPU without AVX2 the run stops
# here, by name, when the solve took DuckDB 2 anyway: the tests would
# each die of SIGILL on `import duckdb`. The version comes from the
# package list, never from an import.
bash /opt/conda-integration/duckdb_avx2.sh check-version /proc/cpuinfo \
    <(micromamba list -p "$ENV_PREFIX")

# Explicit lockfile of what the solve picked, archived by the job so a
# red caused by conda-forge/bioconda moving is a one-diff diagnosis
# against the last green.
mkdir -p "$REPORTS"
micromamba env export -p "$ENV_PREFIX" --explicit > "$REPORTS/conda-env.explicit.txt"
echo "explicit lockfile: $REPORTS/conda-env.explicit.txt" \
     "($(wc -l < "$REPORTS/conda-env.explicit.txt") lines)"
# bokeh registers the level name TRACE for a number of its own, which
# gain cannot undo (#1569). The recipe keeps it out by depending on
# dask-core rather than the dask metapackage; a solve that brings it
# back is a recipe regression, not a test-tier flake.
if grep -q '/bokeh-' "$REPORTS/conda-env.explicit.txt"; then
    echo "ERROR: the solve pulled in bokeh:" >&2
    grep '/bokeh-' "$REPORTS/conda-env.explicit.txt" >&2
    exit 1
fi

# --- 3. shadowing guard, then the suite --------------------------------
cd "$TESTBED"
# Abort loudly if the `gain` the test bed imports is not the package
# from the artefact -- anything else (a stray sys.path entry, a second
# gain-core from another channel) would make a green run meaningless --
# or if pytest.ini's early plugins would not load from the test bed.
"$ENV_PREFIX/bin/python" /opt/conda-integration/assert_installed.py \
    "$ENV_PREFIX" "$VERSION" "$TESTBED"

# `python -m pytest`, not `pytest`: pytest.ini loads tests.dask_guard and
# tests.memory_guard as EARLY plugins (-p), which pytest resolves through
# sys.path before rootdir/conftest handling. In the uv image that works
# only because the editable install's .pth puts core/ on sys.path; here
# nothing does, so the cwd (the test bed) has to be added -- which is
# what -m does. Only the test bed's core/ (tests, pytest.ini,
# pyproject.toml) is added, never the source core/, so the assertion
# above still holds.
#
# Two tiers, both always run: the small tier first (#1514), then
# tests/integration. A red in one must not hide the other, so each gets
# its own JUnit file and the container exits non-zero if either did.
# test_architecture.py evaluates the SOURCE tree (it expects the gain
# package next to tests/, which this test bed deliberately lacks), so it
# is excluded here; the root pipeline keeps running it from the source.
# test_conda_deps.py is excluded for the same reason: it compares the
# repo-root environment.yml with the workspace pyprojects, and the pytest
# pin of this script with the repo-root uv.lock, and this test bed has no
# repo checkout to read them from.
# test_conda_image_scripts.py is excluded too: it reads the Dockerfile
# next to this script and the source tests tree to check that the image
# copies each repo-root script its tests name, and the image has no
# Dockerfile (#2284).
# test_ignore_comments_guard.py is excluded too: it scans the source
# core/ and the repo-root scripts/ for type-checker ignore comments, and
# this test bed has neither (ADR 0050, #2660).
# test_ci_tool_pins.py is excluded too: it reads core/Dockerfile and
# core/Dockerfile.conda to compare their CI tool pins, and the image
# copies neither file (#2391).
#
# --enable-http-testing / --enable-s3-testing make the conftest generate
# the http/s3 scheme parametrizations the root's run has (#1571); the
# job brings up the apache + s3 fixtures and hands their addresses in
# as HTTP_HOST / S3_HOST. The http fixture of an INSTALLED gain would
# populate <site-packages>/tests/.test_grr -- a directory apache never
# sees -- so the job also sets HTTP_GRR_DIR to the bound directory apache
# serves; see build_http_test_protocol in gain.genomic_resources.testing.
set +e
"$ENV_PREFIX/bin/python" -m pytest -n 5 tests \
    --enable-http-testing --enable-s3-testing \
    --ignore=tests/integration --ignore=tests/test_architecture.py \
    --ignore=tests/test_conda_deps.py \
    --ignore=tests/test_conda_image_scripts.py \
    --ignore=tests/test_ignore_comments_guard.py \
    --ignore=tests/test_ci_tool_pins.py \
    --junitxml="$REPORTS/pytest-small.xml"
small_exit=$?
echo "pytest exit code (small tier): $small_exit"

"$ENV_PREFIX/bin/python" -m pytest -v tests/integration \
    --junitxml="$REPORTS/pytest-integration.xml"
integration_exit=$?
echo "pytest exit code (integration tier): $integration_exit"
set -e
if [ "$small_exit" -ne 0 ]; then exit "$small_exit"; fi
exit "$integration_exit"
