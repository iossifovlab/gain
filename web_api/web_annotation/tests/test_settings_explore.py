# pylint: disable=C0116
"""``settings_explore`` raises only the throttle rates of ``settings_e2e``.

The ``Explore`` stage of ``web_e2e/Jenkinsfile.e2e`` runs the backend with
these settings, so a random tester of Bombadil does not spend its run on
429 answers. The Playwright suite tests the throttles at the rates of
``settings_e2e``, so these settings must leave that module unchanged.
"""
import importlib
from types import ModuleType
from typing import cast

import pytest

from web_annotation import settings_e2e, settings_explore

RATES = "DEFAULT_THROTTLE_RATES"


@pytest.fixture(autouse=True)
def reload_settings_modules() -> None:
    """Import ``settings_explore`` again on top of ``settings_e2e``.

    Other tests reload ``settings_default`` and ``settings_e2e``. After
    such a reload, ``settings_explore`` holds the values of an older
    import, which can differ from the values of ``settings_e2e``.
    """
    importlib.reload(settings_e2e)
    importlib.reload(settings_explore)


def rates(module: ModuleType) -> dict[str, str]:
    return cast(dict[str, str], module.REST_FRAMEWORK[RATES])


def test_each_throttle_rate_is_raised() -> None:
    explore_rates = rates(settings_explore)

    assert explore_rates == dict.fromkeys(
        rates(settings_e2e), "100000/minute")


def test_the_rates_of_settings_e2e_stay_unchanged() -> None:
    assert rates(settings_e2e)["annotate"] == "10/minute"
    assert settings_explore.REST_FRAMEWORK is not settings_e2e.REST_FRAMEWORK
    assert rates(settings_explore) is not rates(settings_e2e)


def test_each_other_setting_equals_settings_e2e() -> None:
    names = [
        name for name in dir(settings_e2e)
        if name.isupper() and name != "REST_FRAMEWORK"
    ]

    assert names
    for name in names:
        assert getattr(settings_explore, name) == getattr(
            settings_e2e, name), name


def test_each_other_rest_framework_key_equals_settings_e2e() -> None:
    keys = [key for key in settings_e2e.REST_FRAMEWORK if key != RATES]

    assert keys
    for key in keys:
        assert settings_explore.REST_FRAMEWORK[key] == (
            settings_e2e.REST_FRAMEWORK[key]), key
