"""Parse YAML with the libyaml loader when PyYAML has it."""
from typing import Any, TextIO

import yaml


def parse_yaml(stream: str | bytes | TextIO) -> Any:
    """Parse one YAML document, as ``yaml.safe_load`` does.

    The function parses with ``yaml.CSafeLoader`` when PyYAML is built
    with libyaml, and with ``yaml.SafeLoader`` otherwise. It reads
    ``yaml.__with_libyaml__`` on each call.

    Parameters
    ----------
    stream
        The YAML text, as a ``str``, as UTF-8 ``bytes`` or as a text
        stream.

    Returns
    -------
    Any
        The Python objects of the document. ``None`` for an empty
        document.

    Raises
    ------
    yaml.YAMLError
        When the input is not valid YAML or not valid UTF-8.
    """
    if yaml.__with_libyaml__:
        try:
            return yaml.load(stream, Loader=yaml.CSafeLoader)
        except UnicodeEncodeError as error:
            # libyaml encodes a str to UTF-8 and fails on a lone
            # surrogate, where yaml.SafeLoader raises a ReaderError.
            raise yaml.YAMLError(str(error)) from error
    return yaml.load(stream, Loader=yaml.SafeLoader)
