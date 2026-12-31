# The name of each test says what it checks, so a docstring would repeat it.
# pylint: disable=C0116
"""``settings_e2e`` hashes passwords fast; the production settings do not.

The unit tests run under ``test_settings``, so each test here installs the
hashers of the settings module that it is about.
"""
from types import ModuleType

import pytest
from django.conf import global_settings
from django.contrib.auth.hashers import (
    PBKDF2PasswordHasher,
    check_password,
    make_password,
)
from pytest_django.fixtures import SettingsWrapper

from web_annotation import settings_daphne, settings_e2e, settings_gunicorn

# ruff: ignore[hardcoded-password-string] -- a made-up value, no real account
PASSWORD = "correct horse"


def use_hashers_of(module: ModuleType, settings: SettingsWrapper) -> None:
    """Install the hashers of ``module``, or the Django default ones."""
    settings.PASSWORD_HASHERS = getattr(
        module, "PASSWORD_HASHERS", global_settings.PASSWORD_HASHERS)


def test_settings_e2e_hashes_a_new_password_with_md5(
    settings: SettingsWrapper,
) -> None:
    use_hashers_of(settings_e2e, settings)

    encoded = make_password(PASSWORD)

    assert encoded.startswith("md5$")


def test_settings_e2e_verifies_an_existing_pbkdf2_hash(
    settings: SettingsWrapper,
) -> None:
    encoded = PBKDF2PasswordHasher().encode(PASSWORD, "salt")
    use_hashers_of(settings_e2e, settings)

    verified = check_password(PASSWORD, encoded)

    assert verified is True


@pytest.mark.parametrize(
    "module",
    [settings_daphne, settings_gunicorn],
    ids=["daphne", "gunicorn"],
)
def test_production_settings_hash_a_new_password_with_pbkdf2(
    settings: SettingsWrapper,
    module: ModuleType,
) -> None:
    use_hashers_of(module, settings)

    encoded = make_password(PASSWORD)

    assert encoded.startswith("pbkdf2_sha256$")
