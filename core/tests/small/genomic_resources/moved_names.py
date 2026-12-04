"""A helper that the tests of the moved names share (gain#2395)."""


def from_import(module: str, name: str) -> None:
    """Run ``from <module> import <name>``, the statement a caller writes."""
    # exec runs the real statement: getattr raises AttributeError, not the
    # ImportError of ``from``. The module and the name are test constants.
    # pylint: disable-next=exec-used
    exec(f"from {module} import {name}", {})  # ruff: ignore[exec-builtin]
