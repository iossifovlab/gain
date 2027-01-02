# pylint: disable=W0621,C0116
"""The committed conda files match the workspace pyprojects.

The environment files are rendered by ``scripts/conda_env.py``; the guard
below fails whenever a committed file is stale. The rattler-build recipes
stay hand-written, and a second guard fails whenever a recipe's run list
differs from its pyproject's dependencies under the same name mapping.
A third guard reads the pytest version from the repo-root ``uv.lock`` and
fails unless ``core/conda-integration/run.sh`` asks the solver for exactly
that version. A fourth guard fails when that solver list names a PyPI
package that the name mapping renames on conda. The SpliceAI recipe has
a base output and the ``gain-spliceai-annotator-tensorflow`` metapackage
(ADR 0047): its tests read both outputs, and two text guards hold the
Jenkinsfiles that build and check them. The remaining tests pin the
first two sets of rules on a throwaway workspace.

The last group covers the pin of DuckDB 1.x on a CPU without AVX2
(#2738, ADR 0049). It runs ``core/conda-integration/duckdb_avx2.sh``
against cpuinfo fixtures, and its text guards hold the callers of that
script: ``run.sh``, the install smoke of ``Jenkinsfile.release``, and
the dory run of ``Jenkinsfile.nightly``.
"""
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from collections.abc import Iterable
from types import ModuleType

import pytest
import yaml
from packaging.requirements import Requirement

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "conda_env.py"

REGENERATE = (
    "run `python scripts/conda_env.py` from the repo root and commit "
    "the result")

PLUGINS = ("demo_annotator", "vep_annotator", "spliceai_annotator")


@pytest.fixture(scope="module")
def conda_env() -> ModuleType:
    if not SCRIPT.exists():
        pytest.fail(f"{SCRIPT} is missing; the CI image must copy scripts/")
    spec = importlib.util.spec_from_file_location("conda_env", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_committed_environment_files_are_current(
    conda_env: ModuleType,
) -> None:
    rendered = conda_env.render_all()
    assert set(rendered) == {
        "environment.yml", "dev-environment.yml",
        "spliceai_annotator/spliceai-environment.yml",
    }

    for filename, text in rendered.items():
        committed = REPO_ROOT / filename
        if not committed.exists():
            pytest.fail(f"{committed} is missing; {REGENERATE}")
        assert committed.read_text() == text, (
            f"{committed} is stale; {REGENERATE}")
    # vep and demo add nothing beyond the core files, so they have none.
    for output in conda_env.OUTPUTS:
        if output.filename not in rendered:
            leftover = REPO_ROOT / output.filename
            assert not leftover.exists(), f"{leftover} is stale; {REGENERATE}"


def test_dev_environment_file_carries_no_spliceai_tooling(
    conda_env: ModuleType,
) -> None:
    rendered = conda_env.render_all()
    names = {
        re.split(r"[<>=!~:]", line.strip().removeprefix("- "), maxsplit=1)[0]
        for line in _dependencies(rendered["dev-environment.yml"])
        if not line.strip().startswith("#")
    }

    assert not names & {"tensorflow", "tf2onnx", "onnx"}


def test_pip_only_entries_carry_a_reason(conda_env: ModuleType) -> None:
    assert conda_env.PIP_ONLY
    assert [
        name for name, reason in conda_env.PIP_ONLY.items()
        if not reason.strip()
    ] == []


def _pyproject(
    name: str,
    deps: Iterable[str],
    group: str,
    group_deps: Iterable[str],
    requires_python: str = ">=3.12",
) -> str:
    """Return a pyproject with dependencies and one dependency group."""
    def listed(items: Iterable[str]) -> str:
        return "[\n" + "".join(f"    {item!r},\n" for item in items) + "]\n"

    return (
        f'[project]\nname = "{name}"\n'
        f'requires-python = "{requires_python}"\n'
        f"dependencies = {listed(deps)}"
        f"[dependency-groups]\n{group} = {listed(group_deps)}")


def _workspace(
    root: pathlib.Path,
    core: list[str],
    web_api: list[str],
    requires_python: str = ">=3.12",
    *,
    core_dev: Iterable[str] = (),
    web_api_dev: Iterable[str] = (),
    docs: Iterable[str] = (),
    spliceai_tensorflow: Iterable[str] = (),
    spliceai_torch: Iterable[str] = (),
) -> pathlib.Path:
    def pyproject(
        name: str, deps: list[str], group: str, group_deps: Iterable[str],
    ) -> str:
        return _pyproject(name, deps, group, group_deps, requires_python)

    (root / "core").mkdir(parents=True, exist_ok=True)
    (root / "web_api").mkdir(exist_ok=True)
    (root / "pyproject.toml").write_text(
        pyproject("monorepo", [], "docs", docs) + textwrap.dedent("""\
            [tool.uv.sources]
            gain-core = { workspace = true }
            gain-web-api = { workspace = true }
            """))
    (root / "core/pyproject.toml").write_text(
        pyproject("gain-core", core, "dev", core_dev))
    (root / "web_api/pyproject.toml").write_text(
        pyproject("gain-web-api", web_api, "dev", web_api_dev))
    # The annotator plugins OUTPUTS feeds from, adding nothing to core
    # unless a test passes spliceai's optional tensorflow or torch extra.
    for plugin in PLUGINS:
        (root / plugin).mkdir(exist_ok=True)
        (root / plugin / "pyproject.toml").write_text(
            pyproject(f"gain-{plugin}", ["gain-core"], "dev", []))
    with (root / "spliceai_annotator/pyproject.toml").open("a") as out:
        out.write(
            "[project.optional-dependencies]\n"
            f"tensorflow = {list(spliceai_tensorflow)!r}\n"
            f"torch = {list(spliceai_torch)!r}\n")
    return root


def _render(
    conda_env: ModuleType,
    root: pathlib.Path,
    pip_only: dict[str, str] | None = None,
) -> str:
    rendered = conda_env.render_all(root, pip_only=pip_only or {})
    return str(rendered["environment.yml"])


def _render_dev(
    conda_env: ModuleType,
    root: pathlib.Path,
    pip_only: dict[str, str] | None = None,
) -> str:
    rendered = conda_env.render_all(root, pip_only=pip_only or {})
    return str(rendered["dev-environment.yml"])


def _dependencies(rendered: str) -> list[str]:
    return rendered.split("dependencies:\n", 1)[1].splitlines()


CORE = "  # gain-core (core/pyproject.toml [project.dependencies])"
WEB_API = "  # gain-web-api (web_api/pyproject.toml [project.dependencies])"


def test_render_maps_sorts_and_sections(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path,
        core=[
            "pyBigWig>=0.3", "dask>=2026.1", "anndata", "matplotlib",
            "Brotli",
        ],
        web_api=["gain-core", "django>=5.2,<5.3", "docker>=7.1"],
        requires_python=">=3.13",
    )

    assert _dependencies(_render(conda_env, root)) == [
        "  - python>=3.13",
        CORE,
        "  - anndata",
        "  - brotli-python",
        "  - dask-core>=2026.1",
        "  - matplotlib-base",
        "  - pybigwig>=0.3",
        WEB_API,
        "  - django>=5.2,<5.3",
        "  - docker-py>=7.1",
    ]


def test_two_sources_merge_into_one_line(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path,
        core=["pyyaml>=6", "numpy>=2", "scipy>=1,<2"],
        web_api=["PyYAML", "numpy<3", "scipy>=1"],
    )

    deps = _dependencies(_render(conda_env, root))

    assert [d for d in deps if "pyyaml" in d] == ["  - pyyaml>=6"]
    assert [d for d in deps if "numpy" in d] == ["  - numpy>=2,<3"]
    assert [d for d in deps if "scipy" in d] == ["  - scipy>=1,<2"]


def test_clauses_keep_their_written_order(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path,
        core=["numpy<3,>=2,!=2.5", "scipy (!=1.5, <2, >=1)"],
        web_api=[],
        requires_python="<3.15,>=3.12",
    )

    deps = _dependencies(_render(conda_env, root))

    assert deps[0] == "  - python<3.15,>=3.12"
    assert "  - numpy<3,>=2,!=2.5" in deps
    assert "  - scipy!=1.5,<2,>=1" in deps


@pytest.mark.parametrize("requirement", [
    'foo>=1; sys_platform == "win32"',
    "foo[bar]>=1",
    "foo @ https://example.com/foo-1.0.tar.gz",
    "foo===1.0",
])
def test_unmodelled_requirement_raises(
    conda_env: ModuleType, tmp_path: pathlib.Path, requirement: str,
) -> None:
    root = _workspace(tmp_path, core=[requirement], web_api=[])

    with pytest.raises(ValueError, match="does not model"):
        _render(conda_env, root)


def test_pip_only_dependency_renders_under_pip(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(tmp_path, core=["numpy"], web_api=["adrf>=0.1.13"])

    rendered = _render(conda_env, root, {"adrf": "not on conda"})

    assert rendered.endswith(
        f"{WEB_API}\n"
        "  # pip-only: PIP_ONLY in scripts/conda_env.py\n"
        "  - pip\n"
        "  - pip:\n"
        "    # adrf: not on conda\n"
        "    - adrf>=0.1.13\n")


def test_no_pip_block_without_pip_only_dependencies(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(tmp_path, core=["numpy"], web_api=["adrf>=0.1.13"])

    deps = _dependencies(_render(conda_env, root))

    assert "  - pip" not in deps
    assert "  - pip:" not in deps
    assert "  - adrf>=0.1.13" in deps


def test_undeclared_pip_only_entry_raises(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(tmp_path, core=["numpy"], web_api=[])

    with pytest.raises(ValueError, match="adrf"):
        _render(conda_env, root, {"adrf": "not on conda"})


def test_pip_only_entry_declared_by_another_output_is_accepted(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(tmp_path, core=["numpy"], web_api=["adrf"])
    runtime = conda_env.Output(
        "runtime.yml", "rt", (conda_env.Feed("core/pyproject.toml"),))
    web = conda_env.Output(
        "web.yml", "web", (conda_env.Feed("web_api/pyproject.toml"),))

    rendered = conda_env.render_all(
        root, outputs=(runtime, web), pip_only={"adrf": "not on conda"})

    assert "pip" not in rendered["runtime.yml"]
    assert "    - adrf\n" in rendered["web.yml"]


def test_dev_environment_renders_the_dev_and_docs_groups(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path,
        core=["numpy>=2"],
        web_api=["django>=5.2"],
        core_dev=["pytest>=9", "ruff==0.16.5", "brotli"],
        web_api_dev=["pytest", "gain-core", "pylint-django"],
        docs=["sphinx", "myst-parser"],
    )

    assert _dependencies(_render_dev(conda_env, root)) == [
        "  - python>=3.12",
        "  # gain-core (core/pyproject.toml [dependency-groups.dev])",
        "  - brotli-python",
        "  - pytest>=9",
        "  - ruff==0.16.5",
        "  # gain-web-api (web_api/pyproject.toml [dependency-groups.dev])",
        "  - pylint-django",
        "  # monorepo (pyproject.toml [dependency-groups.docs])",
        "  - myst-parser",
        "  - sphinx",
    ]


def test_dev_pip_only_entry_stays_out_of_the_runtime_file(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[], core_dev=["pytestarch"])

    rendered = conda_env.render_all(
        root, pip_only={"pytestarch": "not on conda"})

    assert "pip" not in rendered["environment.yml"]
    assert rendered["dev-environment.yml"].endswith(
        "  - pip:\n"
        "    # pytestarch: not on conda\n"
        "    - pytestarch\n")


@pytest.mark.parametrize(("core", "docs", "stale"), [
    (["numpy>=2"], [], "environment.yml"),
    (["numpy"], ["sphinx"], "dev-environment.yml"),
])
def test_check_reports_drift_without_rewriting(
    conda_env: ModuleType, tmp_path: pathlib.Path,
    core: list[str], docs: list[str], stale: str,
) -> None:
    # Every real PIP_ONLY entry must be declared somewhere, or render_all
    # refuses the workspace.
    pip_only = list(conda_env.PIP_ONLY)
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[], core_dev=pip_only)
    assert conda_env.main([], root=root) == 0
    assert conda_env.main(["--check"], root=root) == 0

    _workspace(tmp_path, core=core, web_api=[], core_dev=pip_only, docs=docs)
    before = (root / stale).read_text()

    assert conda_env.main(["--check"], root=root) == 1
    assert (root / stale).read_text() == before


PLUGIN_FILE = "plugin/plugin-environment.yml"


def _plugin(
    conda_env: ModuleType,
    root: pathlib.Path,
    deps: Iterable[str],
    dev: Iterable[str] = (),
) -> tuple[object, ...]:
    """Write a plugin pyproject; return it as an output over the core files.

    The returned outputs are the two core files plus the plugin's, so a
    test renders exactly the workspace it wrote.
    """
    (root / "plugin").mkdir(exist_ok=True)
    (root / "plugin/pyproject.toml").write_text(
        _pyproject("gain-plugin", deps, "dev", dev))
    core_outputs = tuple(
        output for output in conda_env.OUTPUTS
        if output.filename in conda_env.CORE_FILES)
    return (*core_outputs, conda_env.plugin_output("plugin", "plugin"))


def test_plugin_covered_by_the_core_files_renders_no_file(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["fsspec>=2026.2"], web_api=[],
        core_dev=["pytest>=9", "mypy==1.15.0"])
    outputs = _plugin(
        conda_env, root,
        deps=["gain-core", "fsspec>=2026.2"], dev=["pytest", "mypy==1.15.0"])

    rendered = conda_env.render_all(root, outputs=outputs, pip_only={})

    assert set(rendered) == set(conda_env.CORE_FILES)


def test_plugin_adding_a_package_renders_all_of_its_requirements(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["numpy>=2.2"], web_api=[], core_dev=["pytest>=9"])
    outputs = _plugin(
        conda_env, root,
        deps=["gain-core", "numpy>=2.2", "tensorflow>=2.18"],
        dev=["pytest", "tf2onnx==1.17.0"])

    rendered = conda_env.render_all(root, outputs=outputs, pip_only={})

    assert _dependencies(rendered[PLUGIN_FILE]) == [
        "  - python>=3.12",
        "  # gain-plugin (plugin/pyproject.toml [project.dependencies])",
        "  - numpy>=2.2",
        "  - tensorflow>=2.18",
        "  # gain-plugin (plugin/pyproject.toml [dependency-groups.dev])",
        "  - pytest",
        "  - tf2onnx==1.17.0",
    ]


def test_plugin_bound_tighter_than_the_core_files_renders(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(tmp_path, core=["numpy>=2.2"], web_api=[])
    outputs = _plugin(conda_env, root, deps=["numpy>=2.3"])

    rendered = conda_env.render_all(root, outputs=outputs, pip_only={})

    assert "  - numpy>=2.3\n" in rendered[PLUGIN_FILE]


def test_main_writes_no_file_for_a_plugin_that_adds_nothing(
    conda_env: ModuleType, tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[],
        core_dev=list(conda_env.PIP_ONLY))

    assert conda_env.main([], root=root) == 0

    assert not list(root.glob("*_annotator/*-environment.yml"))
    assert (
        "vep_annotator/vep-environment.yml not written: its feeds add "
        "nothing beyond environment.yml, dev-environment.yml"
    ) in capsys.readouterr().out.splitlines()
    assert conda_env.main(["--check"], root=root) == 0


def test_spliceai_environment_carries_its_tensorflow_extra(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[],
        core_dev=list(conda_env.PIP_ONLY),
        spliceai_tensorflow=["tensorflow>=2.18"])

    rendered = conda_env.render_all(root)

    section = "  # gain-spliceai_annotator (spliceai_annotator/pyproject.toml"
    assert _dependencies(
        rendered["spliceai_annotator/spliceai-environment.yml"]) == [
        "  - python>=3.12",
        f"{section} [project.dependencies])",
        f"{section} [project.optional-dependencies.tensorflow])",
        "  - tensorflow>=2.18",
        f"{section} [project.optional-dependencies.torch])",
        f"{section} [dependency-groups.dev])",
    ]


def test_spliceai_environment_carries_its_torch_extra_as_pytorch(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[],
        core_dev=list(conda_env.PIP_ONLY),
        spliceai_torch=["torch>=2.8"])

    rendered = conda_env.render_all(root)

    section = "  # gain-spliceai_annotator (spliceai_annotator/pyproject.toml"
    assert _dependencies(
        rendered["spliceai_annotator/spliceai-environment.yml"]) == [
        "  - python>=3.12",
        f"{section} [project.dependencies])",
        f"{section} [project.optional-dependencies.tensorflow])",
        f"{section} [project.optional-dependencies.torch])",
        "  - pytorch>=2.8",
        f"{section} [dependency-groups.dev])",
    ]


def test_leftover_file_of_a_plugin_that_adds_nothing_is_stale(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _workspace(
        tmp_path, core=["numpy"], web_api=[],
        core_dev=list(conda_env.PIP_ONLY))
    assert conda_env.main([], root=root) == 0
    leftover = root / "vep_annotator/vep-environment.yml"
    leftover.write_text("dependencies: []\n")

    assert conda_env.main(["--check"], root=root) == 1
    assert leftover.exists()
    assert conda_env.main([], root=root) == 0
    assert not leftover.exists()


CONDA_INTEGRATION_RUN = REPO_ROOT / "core" / "conda-integration" / "run.sh"


def _locked_version(lock: pathlib.Path, name: str) -> str:
    with lock.open("rb") as infile:
        packages = tomllib.load(infile)["package"]
    versions = [p["version"] for p in packages if p["name"] == name]
    assert len(versions) == 1, f"{lock} locks {name} {len(versions)} times"
    return str(versions[0])


def _solver_specs(run_sh: pathlib.Path) -> list[str]:
    match = re.search(r"^specs=\((.*?)\)$", run_sh.read_text(),
                      re.MULTILINE | re.DOTALL)
    assert match is not None, f"{run_sh} has no specs=(...) array"
    return re.findall(r'"([^"]*)"', match.group(1))


def test_conda_integration_pins_the_locked_pytest() -> None:
    lock = REPO_ROOT / "uv.lock"
    for path in (lock, CONDA_INTEGRATION_RUN):
        if not path.exists():
            pytest.fail(f"{path} is missing; the CI image must copy it")
    locked = _locked_version(lock, "pytest")

    pytest_specs = [
        spec for spec in _solver_specs(CONDA_INTEGRATION_RUN)
        if re.match(r"pytest(?![\w-])", spec)]

    assert pytest_specs == [f"pytest=={locked}"], (
        f"{CONDA_INTEGRATION_RUN} asks the solver for {pytest_specs}, "
        f"but uv.lock pins pytest {locked}; pin pytest=={locked} in "
        "the specs=(...) array")


def _check_conda_names(conda_env: ModuleType, run_sh: pathlib.Path) -> None:
    # The specs=(...) array goes to the conda solver, so a PyPI name that
    # CONDA_NAMES maps elsewhere asks for the wrong package (#2400).
    wrong = [
        f"{spec!r} (ask for {conda_env.conda_name(name)!r})"
        for spec in _solver_specs(run_sh)
        if (name := re.split(r"[<>=!~\s]", spec, maxsplit=1)[0])
        != conda_env.conda_name(name)]

    assert wrong == [], (
        f"{run_sh} asks the solver for PyPI names in the "
        f"specs=(...) array: {', '.join(wrong)}")


def test_conda_integration_asks_for_conda_names(
    conda_env: ModuleType,
) -> None:
    if not CONDA_INTEGRATION_RUN.exists():
        pytest.fail(
            f"{CONDA_INTEGRATION_RUN} is missing; the CI image must copy it")

    _check_conda_names(conda_env, CONDA_INTEGRATION_RUN)


def test_conda_names_check_names_each_pypi_spec_and_its_conda_name(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    run_sh = tmp_path / "run.sh"
    run_sh.write_text(
        'specs=(\n  "pytest==9.2.0"\n  "brotli"\n  "dask>=2026"\n)\n')

    with pytest.raises(AssertionError) as error:
        _check_conda_names(conda_env, run_sh)

    message = str(error.value).splitlines()[0]
    assert message.endswith(
        "specs=(...) array: 'brotli' (ask for 'brotli-python'), "
        "'dask>=2026' (ask for 'dask-core')")


RECIPE_PACKAGES = ("core", *PLUGINS)


@pytest.mark.parametrize("package", RECIPE_PACKAGES)
def test_recipe_run_list_matches_the_pyproject(
    conda_env: ModuleType, package: str,
) -> None:
    for path in (
        REPO_ROOT / package / "conda-recipe" / "recipe.yaml",
        REPO_ROOT / package / "pyproject.toml",
    ):
        if not path.exists():
            pytest.fail(f"{path} is missing; the CI image must copy it")

    conda_env.check_recipe_run(REPO_ROOT, package)


def _package(
    root: pathlib.Path,
    package: str,
    deps: Iterable[str],
    run: Iterable[str],
    requires_python: str = ">=3.12",
) -> pathlib.Path:
    """Write ``<package>/pyproject.toml`` and its rattler-build recipe."""
    listed = "".join(f"    {dep!r},\n" for dep in deps)
    (root / package / "conda-recipe").mkdir(parents=True, exist_ok=True)
    (root / package / "pyproject.toml").write_text(
        f'[project]\nname = "gain-{package}"\n'
        f'requires-python = "{requires_python}"\n'
        f"dependencies = [\n{listed}]\n")
    # The Jinja expressions keep the reader honest about real recipes,
    # which are YAML only until rattler-build renders them.
    (root / package / "conda-recipe" / "recipe.yaml").write_text(
        textwrap.dedent("""\
            context:
              version: ${{ env.get("VCS_VERSION") | default("0.0.0") }}
            package:
              name: ${{ name }}
            requirements:
              host:
                - python >=3.12
                - pip
              run:
            """)
        + "".join(f"    - {entry}\n" for entry in run))
    return root


def test_recipe_matching_the_mapped_pyproject_passes(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["pyBigWig>=0.3", "dask>=2026.1", "scipy>=1.14,<2", "psutil"],
        run=[
            "python >=3.12", "dask-core >=2026.1", "psutil",
            "pybigwig >=0.3", "scipy >=1.14, <2",
        ],
    )

    conda_env.check_recipe_run(root, "core")


def test_dependency_missing_from_the_recipe_is_named(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["numpy>=2.2", "tqdm>=4.66"],
        run=["python >=3.12", "numpy >=2.2"],
    )

    with pytest.raises(ValueError, match="only in the recipe: none") as info:
        conda_env.check_recipe_run(root, "core")

    assert "core/conda-recipe/recipe.yaml" in str(info.value)
    assert "only in the pyproject: tqdm>=4.66" in str(info.value)


def test_recipe_bound_tighter_than_the_pyproject_fails(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["numpy>=2.2"],
        run=["python >=3.12", "numpy >=2.3"],
    )

    with pytest.raises(
            ValueError, match=re.escape("only in the recipe: numpy>=2.3")):
        conda_env.check_recipe_run(root, "core")


def test_recipe_python_follows_requires_python(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["numpy"], run=["python >=3.12", "numpy"],
        requires_python=">=3.13",
    )

    with pytest.raises(
            ValueError,
            match=re.escape("only in the pyproject: python>=3.13")):
        conda_env.check_recipe_run(root, "core")


def test_recipe_under_the_pypi_name_fails(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["dask>=2026.1"], run=["python >=3.12", "dask >=2026.1"],
    )

    with pytest.raises(
            ValueError, match=re.escape("only in the recipe: dask>=2026.1")):
        conda_env.check_recipe_run(root, "core")


def test_plugin_recipe_keeps_the_workspace_member(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "vep_annotator",
        deps=["gain-core"], run=["python >=3.12", "gain-core"],
    )

    conda_env.check_recipe_run(root, "vep_annotator")


def test_plugin_recipe_without_the_workspace_member_fails(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "vep_annotator",
        deps=["gain-core"], run=["python >=3.12"],
    )

    with pytest.raises(
            ValueError, match=re.escape("only in the pyproject: gain-core")):
        conda_env.check_recipe_run(root, "vep_annotator")


def test_recipe_row_order_is_not_compared(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["pathspec>=1.0", "numpy>=2.2"],
        run=["numpy >=2.2", "python >=3.12", "pathspec >=1.0"],
    )

    conda_env.check_recipe_run(root, "core")


def test_recipe_row_listed_twice_fails(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(
        tmp_path, "core",
        deps=["numpy>=2.2"],
        run=["python >=3.12", "numpy >=2.2", "numpy >=2.2"],
    )

    with pytest.raises(
            ValueError, match=re.escape("only in the recipe: numpy>=2.2")):
        conda_env.check_recipe_run(root, "core")


@pytest.mark.parametrize("entry", [
    "{if: unix, then: numpy}",
    "3.12",
])
def test_recipe_run_entry_that_is_not_a_string_raises(
    conda_env: ModuleType, tmp_path: pathlib.Path, entry: str,
) -> None:
    root = _package(
        tmp_path, "core", deps=["numpy"],
        run=["python >=3.12", "numpy", entry],
    )

    with pytest.raises(
            TypeError, match=re.escape("core/conda-recipe/recipe.yaml")):
        conda_env.check_recipe_run(root, "core")


def test_recipe_without_a_run_list_raises(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _package(tmp_path, "core", deps=["numpy"], run=[])

    with pytest.raises(
            ValueError, match=re.escape("no requirements.run list")):
        conda_env.check_recipe_run(root, "core")


SPLICEAI_RECIPE = (
    REPO_ROOT / "spliceai_annotator" / "conda-recipe" / "recipe.yaml")


@pytest.fixture
def spliceai_recipe() -> dict:
    if not SPLICEAI_RECIPE.exists():
        pytest.fail(f"{SPLICEAI_RECIPE} is missing; the CI image must copy it")
    with SPLICEAI_RECIPE.open() as infile:
        recipe: dict = yaml.safe_load(infile)
    return recipe


@pytest.fixture
def spliceai_outputs(spliceai_recipe: dict) -> dict[str, dict]:
    return {
        output["package"]["name"]: output
        for output in spliceai_recipe["outputs"]}


def _spliceai_project() -> dict:
    """Return the ``[project]`` table of the SpliceAI pyproject."""
    pyproject = REPO_ROOT / "spliceai_annotator" / "pyproject.toml"
    with pyproject.open("rb") as infile:
        project: dict = tomllib.load(infile)["project"]
    return project


def _extra_requirement(extra: str, package: str) -> Requirement:
    """Return the one requirement on a package in a SpliceAI pip extra."""
    requirements = [
        Requirement(line)
        for line in _spliceai_project()["optional-dependencies"][extra]]
    (requirement,) = [
        candidate for candidate in requirements if candidate.name == package]
    return requirement


def _spliceai_extra(
    conda_env: ModuleType, extra: str, package: str,
) -> str:
    """Return a requirement of a SpliceAI pip extra, in conda form.

    The recipe takes each version bound from the pip extra, so a test
    that derives it here fails when the two drift apart.
    """
    requirement = _extra_requirement(extra, package)
    return f"{conda_env.conda_name(requirement.name)} {requirement.specifier}"


def test_spliceai_tensorflow_extra_excludes_numpy_2_6() -> None:
    specifier = _extra_requirement("tensorflow", "numpy").specifier

    assert not specifier.contains("2.6.0")
    assert specifier.contains("2.5.5")


def test_spliceai_recipe_has_the_base_and_the_two_backend_outputs(
    spliceai_outputs: dict[str, dict],
) -> None:
    assert sorted(spliceai_outputs) == [
        "gain-spliceai-annotator",
        "gain-spliceai-annotator-tensorflow",
        "gain-spliceai-annotator-torch",
    ]


def test_spliceai_base_output_constrains_both_backends(
    conda_env: ModuleType, spliceai_outputs: dict[str, dict],
) -> None:
    base = spliceai_outputs["gain-spliceai-annotator"]

    assert base["requirements"]["run_constraints"] == [
        _spliceai_extra(conda_env, "tensorflow", "tensorflow"),
        _spliceai_extra(conda_env, "torch", "torch"),
    ]
    assert "script" in base["build"]


def test_spliceai_tensorflow_metapackage_pins_the_base_version(
    conda_env: ModuleType, spliceai_outputs: dict[str, dict],
) -> None:
    meta = spliceai_outputs["gain-spliceai-annotator-tensorflow"]

    assert meta["requirements"]["run"] == [
        '${{ pin_subpackage("gain-spliceai-annotator", exact=True) }}',
        _spliceai_extra(conda_env, "tensorflow", "tensorflow"),
        _spliceai_extra(conda_env, "tensorflow", "numpy"),
    ]
    # A metapackage has no files: it has no build script.
    assert "script" not in meta.get("build", {})


def test_spliceai_torch_metapackage_pins_the_base_version(
    conda_env: ModuleType, spliceai_outputs: dict[str, dict],
) -> None:
    meta = spliceai_outputs["gain-spliceai-annotator-torch"]

    assert meta["requirements"]["run"] == [
        '${{ pin_subpackage("gain-spliceai-annotator", exact=True) }}',
        _spliceai_extra(conda_env, "torch", "torch"),
    ]
    # A metapackage has no files: it has no build script.
    assert "script" not in meta.get("build", {})


# The code is MIT. The SpliceAI models that the package ships are
# CC BY-NC 4.0, so the metadata must show the non-commercial limit (#2774).
SPLICEAI_LICENSE = "MIT AND CC-BY-NC-4.0"


def test_spliceai_recipe_and_pyproject_declare_both_licenses(
    spliceai_recipe: dict,
) -> None:
    assert _spliceai_project()["license"] == SPLICEAI_LICENSE
    assert spliceai_recipe["about"]["license"] == SPLICEAI_LICENSE


def test_spliceai_recipe_ships_the_license_of_the_models(
    spliceai_recipe: dict,
) -> None:
    assert spliceai_recipe["about"]["license_file"] == [
        "LICENSE", "LICENSE.models"]
    assert {
        "path": "../spliceai_annotator/models/LICENSE",
        "file_name": "LICENSE.models",
    } in spliceai_recipe["source"]


def test_no_spliceai_output_overrides_the_license(
    spliceai_outputs: dict[str, dict],
) -> None:
    overrides = {
        name: sorted({"license", "license_file"} & set(output["about"]))
        for name, output in spliceai_outputs.items() if "about" in output}

    assert not any(overrides.values()), overrides


def test_spliceai_wheel_ships_both_license_files() -> None:
    project = _spliceai_project()

    assert project["license-files"] == [
        "LICENSE", "spliceai_annotator/models/LICENSE"]
    # PEP 639 forbids a license classifier beside a license expression.
    assert [
        classifier for classifier in project["classifiers"]
        if classifier.startswith("License ::")
    ] == []


def _jenkinsfile_stage(path: pathlib.Path, stage: str) -> str:
    """Return the text of ``stage`` up to the next stage, or skip."""
    # The CI image has no Jenkinsfiles: only a checkout runs the guards.
    if not path.exists():
        pytest.skip(f"{path} is not in this checkout")
    text = path.read_text()
    start = text.index(f"stage('{stage}')")
    end = text.find("stage('", start + 1)
    return text[start:end if end != -1 else len(text)]


def test_spliceai_conda_stage_annotates_with_the_tensorflow_backend() -> None:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "spliceai_annotator" / "Jenkinsfile.integration",
        "Conda package")
    check = stage.index("conda/checks/gain-spliceai-annotator-tensorflow.sh")

    assert "backend: tensorflow" in stage[check:]
    assert "annotate_tabular" in stage[check:]
    assert "spliceai_annotator/tests/fixtures" in stage[check:]
    assert check < stage.index("annotator_package.sh spliceai_annotator")


def test_spliceai_conda_stage_annotates_with_the_torch_backend() -> None:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "spliceai_annotator" / "Jenkinsfile.integration",
        "Conda package")
    check = stage.index("conda/checks/gain-spliceai-annotator-torch.sh")

    assert "backend: torch" in stage[check:]
    assert "annotate_tabular" in stage[check:]
    assert "spliceai_annotator/tests/fixtures" in stage[check:]
    assert check < stage.index("annotator_package.sh spliceai_annotator")


def test_spliceai_conda_stage_solves_the_cpu_build_of_pytorch() -> None:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "spliceai_annotator" / "Jenkinsfile.integration",
        "Conda package")
    build = stage.index("annotator_package.sh spliceai_annotator")
    docker_run = stage.rindex("docker run", 0, build)

    # An empty override hides the __cuda virtual package from the solver.
    assert '-e CONDA_OVERRIDE_CUDA="" \\' in stage[docker_run:build]


def test_verify_packages_runs_the_check_of_the_tensorflow_metapackage(
) -> None:
    # The stage writes conda/checks/<name>.sh. verify_packages.sh runs it
    # only for an output with a PACKAGES row.
    script = REPO_ROOT / "conda-builder" / "verify_packages.sh"
    if not script.exists():
        pytest.skip(f"{script} is not in this checkout")
    text = script.read_text()

    assert (
        '"spliceai_annotator gain-spliceai-annotator-tensorflow '
        'spliceai_annotator gain-spliceai-annotator"') in text
    assert 'check="$ROOT/conda/checks/$name.sh"' in text
    assert 'bash "$check" "$env" "$ROOT"' in text


def test_verify_packages_runs_the_check_of_the_torch_metapackage() -> None:
    script = REPO_ROOT / "conda-builder" / "verify_packages.sh"
    if not script.exists():
        pytest.skip(f"{script} is not in this checkout")
    text = script.read_text()

    assert (
        '"spliceai_annotator gain-spliceai-annotator-torch '
        'spliceai_annotator gain-spliceai-annotator"') in text


def test_release_takes_every_conda_file_of_each_output_directory() -> None:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "Jenkinsfile.release", "Build conda packages")

    assert "spliceai_annotator; do" in stage
    assert "cp conda/$proj/noarch/*.conda dist/conda/" in stage
    assert "--test skip" not in stage


def _split_recipe(
    root: pathlib.Path, base_run: Iterable[str], base_name: str,
) -> pathlib.Path:
    """Write a vep_annotator recipe with a base output and a metapackage."""
    root = _package(
        root, "vep_annotator", deps=["gain-core", "numpy>=2.2"], run=[])

    def listed(entries: Iterable[str]) -> str:
        return "".join(f"          - {entry}\n" for entry in entries)

    (root / "vep_annotator" / "conda-recipe" / "recipe.yaml").write_text(
        textwrap.dedent("""\
            recipe:
              name: gain-vep-annotator-split
            outputs:
              - package:
                  name: gain-vep-annotator-extra
                requirements:
                  run:
                    - ${{ pin_subpackage("gain-vep-annotator", exact=True) }}
                    - numpy >=2.3
              - package:
            """)
        + f"      name: {base_name}\n"
        + "    requirements:\n      run:\n" + listed(base_run))
    return root


def test_recipe_with_outputs_checks_the_output_of_the_pyproject(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _split_recipe(
        tmp_path, ["python >=3.12", "gain-core", "numpy >=2.2"],
        base_name="gain-vep-annotator")

    conda_env.check_recipe_run(root, "vep_annotator")


def test_base_output_run_list_that_differs_fails(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _split_recipe(
        tmp_path, ["python >=3.12", "gain-core"],
        base_name="gain-vep-annotator")

    with pytest.raises(
            ValueError, match=re.escape("only in the pyproject: numpy>=2.2")):
        conda_env.check_recipe_run(root, "vep_annotator")


def test_recipe_with_no_output_of_the_pyproject_name_raises(
    conda_env: ModuleType, tmp_path: pathlib.Path,
) -> None:
    root = _split_recipe(
        tmp_path, ["python >=3.12", "gain-core", "numpy >=2.2"],
        base_name="gain-vep")

    with pytest.raises(
            ValueError, match=re.escape("no output gain-vep_annotator")):
        conda_env.check_recipe_run(root, "vep_annotator")


def test_script_does_not_import_yaml_until_a_recipe_is_read() -> None:
    # #1638 keeps the generator on the stdlib and packaging, so
    # `python scripts/conda_env.py` runs without PyYAML installed; only
    # the recipe reader needs it.
    probe = textwrap.dedent(f"""\
        import importlib.util, sys
        spec = importlib.util.spec_from_file_location(
            "conda_env", {str(SCRIPT)!r})
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        module.render_all()
        print("yaml" in sys.modules)
        """)

    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, check=True)

    assert result.stdout == "False\n"


# The conda-forge builds of DuckDB 2 need AVX2 (#2738). The script reads
# the CPU flags, never the host name, and needs no Python: run.sh calls
# it before the solve, in an image with only micromamba and rattler-index.
DUCKDB_AVX2 = REPO_ROOT / "core" / "conda-integration" / "duckdb_avx2.sh"

CPUINFO_FLAGS = (
    "fpu vme de pse tsc msr pae mce cx8 apic sep mtrr pge mca cmov "
    "pat pse36 clflush mmx fxsr sse sse2 ht syscall nx lm "
    "pni ssse3 cx16 sse4_1 sse4_2 popcnt aes xsave avx")


def _cpuinfo(
    tmp_path: pathlib.Path, *, avx2: bool, cpus: int = 2,
) -> pathlib.Path:
    flags = f"{CPUINFO_FLAGS} f16c avx2 bmi2" if avx2 else CPUINFO_FLAGS
    path = tmp_path / ("cpuinfo-avx2" if avx2 else "cpuinfo-no-avx2")
    path.write_text("".join(
        f"processor\t: {cpu}\n"
        "vendor_id\t: GenuineIntel\n"
        "model name\t: Intel(R) Xeon(R) CPU\n"
        f"flags\t\t: {flags}\n"
        "\n"
        for cpu in range(cpus)))
    return path


def _duckdb_avx2(*args: str | pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(DUCKDB_AVX2),
         *map(str, args)],
        capture_output=True, text=True, check=False)


def test_cpu_check_pins_duckdb_1_without_avx2(
    tmp_path: pathlib.Path,
) -> None:
    cpuinfo = _cpuinfo(tmp_path, avx2=False)

    result = _duckdb_avx2("extra-specs", cpuinfo)

    assert (result.returncode, result.stdout) == (0, "python-duckdb<2\n")


def test_cpu_check_adds_no_spec_with_avx2(tmp_path: pathlib.Path) -> None:
    cpuinfo = _cpuinfo(tmp_path, avx2=True)

    result = _duckdb_avx2("extra-specs", cpuinfo)

    assert (result.returncode, result.stdout) == (0, "")


def test_cpu_check_reads_avx2_from_a_cpuinfo_of_many_cpus(
    tmp_path: pathlib.Path,
) -> None:
    # A real /proc/cpuinfo is larger than a pipe buffer. A reader that
    # stops at the first match must not turn into "no avx2".
    cpuinfo = _cpuinfo(tmp_path, avx2=True, cpus=512)

    result = _duckdb_avx2("extra-specs", cpuinfo)

    assert (result.returncode, result.stdout) == (0, "")


def test_cpu_check_reads_proc_cpuinfo_without_an_argument() -> None:
    # run.sh and the install smoke both call the bare form.
    proc_cpuinfo = pathlib.Path("/proc/cpuinfo")
    if not proc_cpuinfo.exists():
        pytest.skip("/proc/cpuinfo is not on this host")
    host_has_avx2 = any(
        "avx2" in line.split(":", 1)[1].split()
        for line in proc_cpuinfo.read_text().splitlines()
        if line.startswith("flags") and ":" in line)

    result = _duckdb_avx2("extra-specs")

    expected = "" if host_has_avx2 else "python-duckdb<2\n"
    assert (result.returncode, result.stdout) == (0, expected)


def _package_list(tmp_path: pathlib.Path, duckdb: str) -> pathlib.Path:
    # The layout of `micromamba list -p <env>`.
    path = tmp_path / f"packages-{duckdb}.txt"
    path.write_text(textwrap.dedent(f"""\
        List of packages in environment: "/tmp/env"

          Name           Version  Build               Channel
        ────────────────────────────────────────────────────────
          duckdb         {duckdb}  hd8ed1ab_0          conda-forge
          python         3.13.5   h4724d56_2_cp313    conda-forge
          python-duckdb  {duckdb}  py313h7033f15_0     conda-forge
        """))
    return path


def test_version_check_fails_for_duckdb_2_without_avx2(
    tmp_path: pathlib.Path,
) -> None:
    cpuinfo = _cpuinfo(tmp_path, avx2=False)
    packages = _package_list(tmp_path, "2.0.1")

    result = _duckdb_avx2("check-version", cpuinfo, packages)

    assert result.returncode == 1
    assert "python-duckdb 1.x" in result.stderr
    assert "python-duckdb 2.0.1" in result.stderr


def test_version_check_passes_duckdb_1_without_avx2(
    tmp_path: pathlib.Path,
) -> None:
    cpuinfo = _cpuinfo(tmp_path, avx2=False)
    packages = _package_list(tmp_path, "1.5.0")

    result = _duckdb_avx2("check-version", cpuinfo, packages)

    assert (result.returncode, result.stdout) == (
        0, "python-duckdb 1.5.0\n")


@pytest.mark.parametrize("duckdb", ["1.5.0", "2.0.1"])
def test_version_check_passes_each_duckdb_with_avx2(
    tmp_path: pathlib.Path, duckdb: str,
) -> None:
    cpuinfo = _cpuinfo(tmp_path, avx2=True)
    packages = _package_list(tmp_path, duckdb)

    result = _duckdb_avx2("check-version", cpuinfo, packages)

    assert (result.returncode, result.stdout) == (
        0, f"python-duckdb {duckdb}\n")


def _read_or_skip(path: pathlib.Path) -> str:
    # The CI image copies neither the Dockerfile nor the Jenkinsfiles.
    if not path.exists():
        pytest.skip(f"{path} is not in this checkout")
    return path.read_text()


DUCKDB_AVX2_IN_IMAGE = "/opt/conda-integration/duckdb_avx2.sh"


def test_conda_integration_image_copies_the_duckdb_script() -> None:
    dockerfile = _read_or_skip(
        REPO_ROOT / "core" / "conda-integration" / "Dockerfile")
    instructions = re.sub(r"\\\n\s*", " ", dockerfile).splitlines()
    copies = [
        line.split() for line in instructions
        if line.startswith("COPY ")
        and "core/conda-integration/run.sh" in line]

    assert len(copies) == 1
    assert "core/conda-integration/duckdb_avx2.sh" in copies[0]
    assert copies[0][-1] == "/opt/conda-integration/"


def test_run_sh_adds_the_cpu_specs_to_its_solve() -> None:
    run_sh = CONDA_INTEGRATION_RUN.read_text()
    call = run_sh.index(
        f'cpu_specs="$(bash {DUCKDB_AVX2_IN_IMAGE} extra-specs)"')
    added = run_sh.index('specs+=("${cpu_spec_list[@]}")')
    create = run_sh.index('flock "$LOCK" micromamba create')

    assert call < added < create
    assert '"${specs[@]}"' in run_sh[create:]


def test_run_sh_checks_the_duckdb_version_after_its_solve() -> None:
    run_sh = CONDA_INTEGRATION_RUN.read_text()
    create = run_sh.index('flock "$LOCK" micromamba create')
    check = run_sh.index(
        f"bash {DUCKDB_AVX2_IN_IMAGE} check-version /proc/cpuinfo")
    tests = run_sh.index('"$ENV_PREFIX/bin/python" -m pytest')

    assert create < check < tests
    assert 'micromamba list -p "$ENV_PREFIX"' in run_sh[check:tests]


DUCKDB_AVX2_IN_SMOKE = "/duckdb-avx2/duckdb_avx2.sh"


def _install_smoke_stage() -> str:
    return _jenkinsfile_stage(
        REPO_ROOT / "Jenkinsfile.release", "Post-publish: install smoke")


def test_install_smoke_mounts_the_duckdb_script_read_only() -> None:
    stage = _install_smoke_stage()

    assert (
        '-v "$PWD/.duckdb-avx2/duckdb_avx2.sh:'
        f'{DUCKDB_AVX2_IN_SMOKE}:ro"') in stage


def test_install_smoke_reads_the_duckdb_script_from_master() -> None:
    # The stage runs in the checkout of the tag. A tag cut before
    # #2738 has no duckdb_avx2.sh, and Docker then mounts an empty
    # directory in its place.
    stage = _install_smoke_stage()
    fetch = stage.index(
        "git fetch --no-tags origin +master:refs/remotes/origin/master")
    show = stage.index(
        "git show origin/master:core/conda-integration/duckdb_avx2.sh"
        " > .duckdb-avx2/duckdb_avx2.sh")
    run = stage.index("docker run")

    assert fetch < show < run
    assert "$PWD/core/conda-integration/duckdb_avx2.sh" not in stage
    # A failed read exits 5, not git's own rc, so the note does not
    # claim an install that never ran.
    for start in (fetch, show):
        line = stage[start:stage.index("\n", start)]
        assert line.endswith("|| exit 5")
    note = stage[stage.index("rc == 5)"):]
    assert "duckdb_avx2.sh" in note[:note.index("} else")]


def test_install_smoke_adds_the_cpu_specs_to_its_solve() -> None:
    stage = _install_smoke_stage()
    call = stage.index(
        f'cpu_specs="$(bash {DUCKDB_AVX2_IN_SMOKE} extra-specs')
    create = stage.index('if micromamba create -y -p "$prefix"')

    assert call < create
    assert '"$spec" "${cpu_spec_list[@]}"' in stage[create:]


def test_install_smoke_checks_the_duckdb_version_with_its_own_rc() -> None:
    stage = _install_smoke_stage()
    create = stage.index('if micromamba create -y -p "$prefix"')
    check = stage.index(
        f"bash {DUCKDB_AVX2_IN_SMOKE} check-version /proc/cpuinfo")
    walk = stage.index("/smoke/entry_point_walk.py")
    exit_code = re.search(r"exit (\d+)", stage[check:walk])
    assert exit_code is not None
    rc = int(exit_code.group(1))
    note = stage[stage.index(f"rc == {rc})"):]
    catch_error = stage.index("catchError(")

    assert create < check < walk
    assert rc not in (0, 2, 3)
    assert "python-duckdb 1.x" in note[:note.index("} else")]
    # The message of the check names the actual version. It goes to
    # stderr, then through the mount of install-smoke into the note.
    check_line = stage[check:stage.index("\n", stage.index("\n", check) + 1)]
    assert "> /smoke-out/duckdb.txt 2>&1" in check_line
    assert '-v "$PWD/install-smoke:/smoke-out"' in stage
    assert "readFile('install-smoke/duckdb.txt')" in note
    assert "${found}" in note[:note.index("} else")]
    # Each non-zero rc takes the one advisory path.
    assert stage.count("catchError(") == 1
    assert stage.rindex("if (rc != 0) {", 0, catch_error) > stage.index(
        f"rc == {rc})")
    assert "buildResult: 'UNSTABLE'" in stage[catch_error:]


def test_conda_integration_jenkinsfile_takes_its_agent_label() -> None:
    text = _read_or_skip(REPO_ROOT / "core" / "Jenkinsfile.conda-integration")
    parameter = text[text.index("name: 'AGENT_LABEL'"):]

    assert parameter.index("defaultValue: 'builder'") < parameter.index(")")
    assert (
        """agent { label "${params.AGENT_LABEL ?: 'builder'}" }""" in text)


def test_conda_integration_job_dsl_declares_the_agent_label() -> None:
    text = _read_or_skip(
        REPO_ROOT / "core" / "jenkins-jobs" / "conda_integration.groovy")
    parameter = text[text.index("stringParam("):]

    assert re.search(
        r"stringParam\(\s*'AGENT_LABEL',\s*'builder',", parameter)


def _nightly_dory_branch() -> str:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "Jenkinsfile.nightly",
        "Run gain-conda-integration (pinned)")
    start = stage.index("pins['conda-integration dory'] = {")
    return stage[start:stage.index("parallel(pins)", start)]


def test_nightly_runs_conda_integration_on_dory_with_the_pinned_runs() -> None:
    stage = _jenkinsfile_stage(
        REPO_ROOT / "Jenkinsfile.nightly",
        "Run gain-conda-integration (pinned)")
    branch = _nightly_dory_branch()
    build = branch[branch.index("build("):]

    assert stage.index("parallel(pins)") > stage.index(
        "pins['conda-integration dory']")
    assert "job: '/gain-conda-integration'" in build
    assert "propagate: true" in build
    for name, value in (
            ("AGENT_LABEL", "'dory'"),
            ("PYTHON_VERSION", "''"),
            ("COMMIT_SHA", "upstreamSha"),
            ("UPSTREAM_BUILD", "upstreamBuild"),
            ("UPSTREAM_PROJECT", "'iossifovlab/gain/master'"),
            ("BRANCH_NAME", "'master'")):
        assert re.search(
            rf"name: '{name}',\s*value: {re.escape(value)},", build), name


def test_nightly_dory_run_fails_by_name_when_its_timeout_expires() -> None:
    branch = _nightly_dory_branch()
    catch_error = branch.index("catchError(buildResult: 'FAILURE'")
    started = branch.index("System.currentTimeMillis()")
    timeout = branch.index("timeout(time: 90, unit: 'MINUTES')")
    build = branch.index("build(")
    catch = branch.index("} catch (Exception e) {")
    expired = branch.index("System.currentTimeMillis()", catch)
    error = branch.index("error(", expired)

    message = branch[error:branch.index("')", error)]

    assert catch_error < started < timeout < build < catch < expired < error
    assert "on dory" in message
    assert "90 minutes" in message
    # A failure below the limit, for example a red run, is rethrown
    # before the error(...) of the timeout.
    assert re.search(
        r"if \(elapsed < limitMillis\) \{\s*throw e\s*\}",
        branch[expired:error])
    # The limit of the check equals the limit of the timeout step.
    assert "long limitMillis = 90L * 60L * 1000L" in branch[:started]


def test_nightly_dory_run_reads_no_cause_of_the_interruption() -> None:
    # The script sandbox rejects FlowInterruptedException.getCauses.
    # A cancelled `build` step also throws an AbortException, or an
    # interruption with DownstreamFailureCause, never ExceededTimeout.
    branch = _nightly_dory_branch()

    for call in ("causes", "getCauses", "getClass", "ExceededTimeout"):
        assert call not in branch, call
