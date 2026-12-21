# 49. `conda-lock` is the default build, and uv is a nightly matrix

- **Status:** accepted
- **Date:** 2026-12-09
- **Issues:** [gain#2386](https://github.com/iossifovlab/gain/issues/2386) (the
  epic), [gain#2388](https://github.com/iossifovlab/gain/issues/2388) (this
  record)

## Context

The default CI images and the production images of gain and gpf install PyPI
wheels with uv. Conda runs only for the packages and for their verification.
A grill-me session on 2026-11-13 found four reasons for conda as the default
build:

- Most users install `gain-core` from bioconda and anaconda.org. ADR
  [0040](0040-gain-core-is-distributed-through-pypi-and-bioconda.md) records
  that distribution. The per-commit tests run the PyPI wheels, and the users
  run the conda packages.
- Conda ships the native libraries prebuilt, for example the libraries of
  pysam, pyBigWig and htslib.
- The developers work in conda environments.
- The PyPI pyBigWig wheel has no libcurl, so the wheel opens no bigWig over
  HTTPS. The bioconda build of pyBigWig has libcurl.

These parts exist on master before this decision:

- `scripts/conda_env.py` generates the conda env files from the pyprojects.
- `Jenkinsfile.python-matrix` runs the nightly uv matrix, and `uv.lock` is
  committed.
- `gain-conda-integration` solves the conda env with no pins and runs the tests
  in it.

## Decision

1. The per-commit builds install a committed `conda-lock.yml`.
   `gain-conda-integration` stays the unpinned solve. That job shows what a
   user gets from a fresh install.
   Amendment (#2738): on an agent without AVX2, the unpinned solve of
   `gain-conda-integration` adds `python-duckdb<2`. The conda-forge builds
   of DuckDB 2 need AVX2, and on a CPU without AVX2 `import duckdb` stops
   the process with an illegal instruction. The job reads the CPU flags,
   not the host name, so each agent without AVX2 gets the pin. The
   getting-started page of the gain CLI tells a user on such a CPU to add
   the same pin. So the job still shows what a user gets when the user
   follows the docs. The nightly runs the job once on dory, an agent
   without AVX2, to prove that path.
2. `conda-lock` writes the lock for `linux-64` and `osx-arm64`. The input of
   `conda-lock` is the env files that `scripts/conda_env.py` generates.
   micromamba installs the lock.
   Amendment (#2391): `core/conda-lock-python.yml` is a third, hand-written
   input. It pins the Python minor version of the lock to `PYTHON_IMAGE`,
   and it pins the pip entry `types-channels` to the version of `uv.lock`.
3. The gpf lock holds the dependencies of `gain-core`, but not `gain-core`. gpf
   CI installs the per-commit `gain-core` with `--no-deps`. A `pip check` after
   the install catches a dependency of `gain-core` that the gpf lock does not
   hold.
4. The uv path stays as the nightly `gain-python-matrix` and
   `gpf-python-matrix`. So `uv.lock` stays in the repo.
5. The rollout follows the layering: gain CI, gpf CI, the production images
   (`gain-web-api` first, then `gpf-web`), then the developer docs.
6. The pip images get no pyBigWig source build.
   [`.out-of-scope/pybigwig-curl-build.md`](../../.out-of-scope/pybigwig-curl-build.md)
   stays in force. The images that the lock builds get the bioconda pyBigWig,
   with libcurl.

### The rejected options

- **An unlocked solve on each build.** A new release on conda-forge or bioconda
  can then break a per-commit build with no change in the repo. A red build
  must point at the commit. `gain-conda-integration` already runs the unlocked
  solve. Each branch build triggers that job as an advisory job, without a
  wait, and the nightly runs it too. So a red of that job does not make the
  build of the commit red.
- **`pixi`.** `pixi` brings its own manifest and its own lock format. The env
  files of `scripts/conda_env.py` already hold the dependencies, and
  `conda-lock` reads those files as they are. The developers keep their conda
  and micromamba tools.
- **An explicit `micromamba list` file.** An explicit file pins one platform
  and records no input. The lock needs `linux-64` and `osx-arm64`.
  `conda-lock.yml` holds both platforms and a hash of its env files, so a check
  finds a lock that is older than its env files.
- **A mix of conda and uv in one env.** A uv install over a conda env can
  replace a conda package with a PyPI wheel. An example is the pyBigWig wheel
  without libcurl. Conda does not see the packages that uv installs, so the env drifts
  from the lock.

## Consequences

- The project keeps two lock files: `conda-lock.yml` and `uv.lock`. Each change
  of a dependency refreshes both lock files. A PR that changes a dependency and
  does not refresh `conda-lock.yml` goes red.
- A dependency bump costs two solves. `PIP_ONLY` in `scripts/conda_env.py`
  names the packages that no conda channel has, for example `adrf` and
  `pylint-junit`. The generator puts those packages under `pip:` in the env
  files. A new dependency that is not on conda-forge or bioconda and is not in
  `PIP_ONLY` blocks the conda lock. The uv lock alone does not show that block.
- gpf depends on the per-commit `gain-core` through `--no-deps`. A new
  dependency of `gain-core` reaches the gpf lock only by a gpf lock refresh.
  Until that refresh, `pip check` fails in gpf CI.
- The nightly `gain-python-matrix` and `gpf-python-matrix` are the only builds
  that run the uv path. They also run Python versions that the per-commit build
  does not run. A failure of only the nightly matrix can come from the
  interpreter, from a dependency or from the PyPI packaging, and a person
  investigates it. The per-commit build does not show that failure.
- The production images get a pyBigWig that opens a bigWig over HTTPS. The
  pip images, for example the Python 3.12 and 3.13 cells of the uv matrix,
  still get the PyPI wheel with no libcurl. The Python 3.14 cell has no cp314
  wheel, so that cell compiles the sdist against libcurl.
