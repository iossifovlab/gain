# pylint: disable=W0621,C0114,C0116,W0212,W0613
"""Guard the early import of ``concurrent.futures.process`` (#2743).

``pytest.ini`` loads the module as an early plugin, so that coverage does not
unload it while it resolves a dotted ``--cov`` target. CI measures
``--cov=gain``, which never unloads it, so no other test in CI fails when the
option is dropped.
"""
import pytest


def test_the_process_pool_module_is_loaded_as_an_early_plugin(
    pytestconfig: pytest.Config,
) -> None:
    assert pytestconfig.pluginmanager.hasplugin("concurrent.futures.process"), (
        "concurrent.futures.process is not an early plugin; check that "
        "pytest.ini's addopts still registers it with -p")
