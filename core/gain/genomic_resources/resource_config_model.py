"""The shared parts of the pydantic resource config models.

A resource config model validates the resource config of one kind: the
content of the ``genomic_resource.yaml`` of a resource.  A kind composes its
model from the parts here:

- :class:`BaseResourceConfig` holds ``type`` and ``meta``, with the rules of
  ``get_base_resource_schema()``.
- :class:`RequiredFilename` holds the required ``filename``, with the rule of
  ``get_required_filename_schema()``.  A kind adds it at the top level, or
  to the model of a nested block.

Each model is strict and forbids unknown keys, as the cerberus schemas do.
:func:`normalize_with_model` gives the normalized resource config as a plain
dict.  A key that the config leaves out stays out, and an explicit ``null``
stays ``null``.
"""
from __future__ import annotations

from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
    model_validator,
)


def omittable() -> Any:
    """Return the default of a field that the config may leave out.

    Give it to a field whose type does not admit ``None``.  Pydantic does
    not validate the default, so an absent key passes, and an explicit
    ``null`` is refused.  A field that admits ``null`` says so in its type.
    The normalized resource config leaves the absent key out, because
    :func:`normalize_with_model` dumps only the keys that the config sets.
    """
    return Field(default=None)


class ResourceConfigModel(BaseModel):
    """The base of each resource config model and of each nested block."""

    model_config = ConfigDict(strict=True, extra="forbid")


class ResourceMeta(BaseModel):
    """The ``meta`` block of a resource config.

    It accepts unknown keys and keeps them as they are.
    """

    model_config = ConfigDict(strict=True, extra="allow")

    description: str = omittable()
    # The keys of `labels` are constrained where they become columns of the
    # search index, in `collect_index_info()`, not here (gain#464).
    labels: dict[Any, Any] | None = Field(default=None)

    _keys_that_are_not_strings: dict[Any, Any] = PrivateAttr(
        default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _keep_keys_that_are_not_strings(
        cls, data: Any, handler: ModelWrapValidatorHandler[ResourceMeta],
    ) -> ResourceMeta:
        """Keep the unknown keys that are not strings, as cerberus does.

        Pydantic refuses an extra key that is not a string, and YAML gives
        an int, float, bool or null key.  The keys that are not strings
        bypass the validation, and the dump of the model gives them back.
        """
        if not isinstance(data, dict):
            return handler(data)
        meta = handler({
            key: value for key, value in data.items()
            if isinstance(key, str)})
        meta._keys_that_are_not_strings = {  # ruff: ignore[private-member-access]
            key: value for key, value in data.items()
            if not isinstance(key, str)}
        return meta

    @model_serializer(mode="wrap")
    def _dump_keys_that_are_not_strings(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[Any, Any]:
        dumped: dict[Any, Any] = handler(self)
        dumped.update(self._keys_that_are_not_strings)
        return dumped


class BaseResourceConfig(ResourceConfigModel):
    """The ``type`` and ``meta`` keys of each resource config."""

    type: str = omittable()
    meta: ResourceMeta = omittable()


class RequiredFilename(ResourceConfigModel):
    """The required ``filename`` key of a resource that reads a file."""

    filename: str


def normalize_with_model(
    model: type[BaseModel], config: dict[str, Any],
) -> dict[str, Any]:
    """Validate ``config`` with ``model`` and return the normalized config.

    Raises
    ------
    pydantic.ValidationError
        If ``model`` refuses ``config``.
    """
    return model.model_validate(config).model_dump(exclude_unset=True)


def describe_validation_errors(error: ValidationError) -> str:
    """Return the location and the message of each error, in one line."""
    return "; ".join(
        f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}"
        for detail in error.errors()
    )
