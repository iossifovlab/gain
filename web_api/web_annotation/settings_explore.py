# pylint: disable=wildcard-import,unused-wildcard-import
# flake8: noqa
"""Settings of the backend that the Bombadil exploration runs against.

The ``Explore`` stage of ``web_e2e/Jenkinsfile.e2e`` sets
``E2E_SETTINGS_MODULE`` to this module. A random tester sends many
annotate and login requests, and at the rates of ``settings_e2e`` most
of them get 429. These settings raise each throttle rate and change no
other setting. The Playwright suite keeps ``settings_e2e``, because it
tests the throttles at those rates.
"""
from typing import cast

from . import settings_e2e as _settings_e2e
from .settings_e2e import *

_E2E_RATES = cast(
    dict[str, str], _settings_e2e.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])

# Rebind, never update in place: the wildcard import binds REST_FRAMEWORK
# to the dict object of settings_default, which settings_e2e and the test
# settings share. An in-place update would raise their rates too.
REST_FRAMEWORK = {
    **_settings_e2e.REST_FRAMEWORK,
    "DEFAULT_THROTTLE_RATES": dict.fromkeys(_E2E_RATES, "100000/minute"),
}
