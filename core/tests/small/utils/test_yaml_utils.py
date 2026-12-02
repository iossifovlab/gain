"""Pin ``parse_yaml``: the libyaml loader when PyYAML has it (#2558)."""
import io
import pathlib
from collections.abc import Callable
from typing import Any

import gain
import pytest
import yaml
from gain.utils.yaml_utils import parse_yaml


def _record_loaders(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the loader classes of ``yaml`` with recording subclasses.

    Return the list of the names of the loaders that parse a document.
    """
    loaders: list[str] = []

    def recording(name: str) -> type:
        base = getattr(yaml, name)

        # The test picks the base class at run time, from ``yaml.SafeLoader``
        # or ``yaml.CSafeLoader``, so mypy cannot type it as a class.
        class _Recording(base):  # type: ignore[valid-type,misc]
            def __init__(self, stream: Any) -> None:
                loaders.append(name)
                super().__init__(stream)

        return _Recording

    monkeypatch.setattr(yaml, "SafeLoader", recording("SafeLoader"))
    if yaml.__with_libyaml__:
        monkeypatch.setattr(yaml, "CSafeLoader", recording("CSafeLoader"))
    return loaders


@pytest.mark.skipif(
    not yaml.__with_libyaml__, reason="PyYAML is built without libyaml")
def test_parse_yaml_uses_the_c_loader_when_libyaml_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaders = _record_loaders(monkeypatch)

    result = parse_yaml("a: 1\n")

    assert result == {"a": 1}
    assert loaders == ["CSafeLoader"]


def test_parse_yaml_falls_back_to_the_python_loader_without_libyaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaders = _record_loaders(monkeypatch)
    monkeypatch.setattr(yaml, "__with_libyaml__", False)

    result = parse_yaml("a: 1\n")

    assert result == {"a": 1}
    assert loaders == ["SafeLoader"]


_DOCUMENT = """\
id: hg38/scores/phylop
type: position_score
size: 12345
ratio: 0.25
missing: null
flags: [true, false]
nested:
  - name: café
    when: 2024-01-02
"""

_STREAMS: dict[str, Callable[[], Any]] = {
    "str": lambda: _DOCUMENT,
    "utf8-bytes": lambda: _DOCUMENT.encode("utf-8"),
    "text-stream": lambda: io.StringIO(_DOCUMENT),
}

_LIBYAML = [
    pytest.param(
        True,
        marks=pytest.mark.skipif(
            not yaml.__with_libyaml__,
            reason="PyYAML is built without libyaml"),
        id="libyaml"),
    pytest.param(False, id="python"),
]


@pytest.mark.parametrize("with_libyaml", _LIBYAML)
@pytest.mark.parametrize("make_stream", _STREAMS.values(), ids=_STREAMS)
def test_parse_yaml_returns_what_safe_load_returns(
    monkeypatch: pytest.MonkeyPatch,
    make_stream: Callable[[], Any],
    *,
    with_libyaml: bool,
) -> None:
    expected = yaml.safe_load(make_stream())
    monkeypatch.setattr(yaml, "__with_libyaml__", with_libyaml)

    result = parse_yaml(make_stream())

    assert result == expected
    assert result["nested"][0]["name"] == "café"


@pytest.mark.parametrize("with_libyaml", _LIBYAML)
def test_parse_yaml_raises_a_marked_error_on_malformed_yaml(
    monkeypatch: pytest.MonkeyPatch, *, with_libyaml: bool,
) -> None:
    monkeypatch.setattr(yaml, "__with_libyaml__", with_libyaml)

    with pytest.raises(yaml.MarkedYAMLError) as excinfo:
        parse_yaml("a: [1, 2\nb: 3\n")

    assert excinfo.value.problem_mark is not None


@pytest.mark.parametrize("with_libyaml", _LIBYAML)
def test_parse_yaml_raises_a_yaml_error_on_bytes_that_are_not_utf8(
    monkeypatch: pytest.MonkeyPatch, *, with_libyaml: bool,
) -> None:
    monkeypatch.setattr(yaml, "__with_libyaml__", with_libyaml)

    with pytest.raises(yaml.YAMLError):
        parse_yaml(b"a: \xff\xfe\n")


@pytest.mark.parametrize("with_libyaml", _LIBYAML)
@pytest.mark.parametrize("make_stream", [
    pytest.param(lambda: "a: \ud800\n", id="str"),
    pytest.param(lambda: io.StringIO("a: \udcff\n"), id="text-stream"),
])
def test_parse_yaml_raises_a_yaml_error_on_a_lone_surrogate(
    monkeypatch: pytest.MonkeyPatch,
    make_stream: Callable[[], Any],
    *,
    with_libyaml: bool,
) -> None:
    monkeypatch.setattr(yaml, "__with_libyaml__", with_libyaml)

    with pytest.raises(yaml.YAMLError):
        parse_yaml(make_stream())


_SAFE_LOAD_ALLOWED = {
    # The pipeline-config parsers keep yaml.SafeLoader: see #2558.
    "annotation/annotation_config.py",
    "annotation/annotation_factory.py",
}


def test_gain_calls_yaml_safe_load_only_in_the_pipeline_config_parsers(
) -> None:
    root = pathlib.Path(gain.__file__).parent

    callers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "yaml.safe_load(" in path.read_text(encoding="utf-8")
    }

    assert callers == _SAFE_LOAD_ALLOWED
