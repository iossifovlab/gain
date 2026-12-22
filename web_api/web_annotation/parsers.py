"""The request parsers of the API.

DRF loads ``DEFAULT_PARSER_CLASSES`` while it loads ``rest_framework.views``,
so this module must not import that one.
"""
from collections.abc import Mapping
from typing import IO, Any

from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser

NESTED_TOO_DEEP = "the request body is nested too deep"

# A tuple, not a union: the walk tests each value of the body, and the
# expression ``dict | list`` builds a new object each time.
_CONTAINERS = (dict, list)


def _is_deeper_than(value: object, levels: int) -> bool:
    """Return whether a parsed JSON value nests deeper than ``levels``.

    Each array and each object is one level, the outermost one too. The walk
    goes one level at a time and does not recurse.
    """
    containers = [value] if isinstance(value, _CONTAINERS) else []
    for _ in range(levels):
        if not containers:
            return False
        containers = [
            child
            for container in containers
            for child in (
                container.values() if isinstance(container, dict)
                else container)
            if isinstance(child, _CONTAINERS)
        ]
    return bool(containers)


class BoundedDepthJSONParser(JSONParser):
    """JSON parser that refuses a body with more than ``MAX_LEVELS`` levels.

    A deeper body can pass the parse and then exhaust the stack in the view
    or in the renderer.
    """

    MAX_LEVELS = 100

    def parse(
        self,
        stream: IO[Any],
        media_type: str | None = None,
        parser_context: Mapping[str, Any] | None = None,
    ) -> Any:
        """Return the parsed body, or raise ``ParseError``."""
        try:
            data = super().parse(stream, media_type, parser_context)
        except RecursionError as error:
            raise ParseError(NESTED_TOO_DEEP) from error
        if _is_deeper_than(data, self.MAX_LEVELS):
            raise ParseError(NESTED_TOO_DEEP)
        return data
