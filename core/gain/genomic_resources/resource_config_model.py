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

A field with a default is the exception.  A model states a cerberus default
with :func:`filled_default`.  When the config leaves the key out or gives
``null``, the model fills the default, and the normalized resource config
holds the default value, as cerberus gives it.
"""
from __future__ import annotations

from typing import Any, ClassVar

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


#: The key of ``json_schema_extra`` that marks a field of
#: :func:`filled_default`.
_FILLED_DEFAULT = "filled_default"


def filled_default(*, default: Any) -> Any:
    """Return the default of a field that the model fills, as cerberus does.

    Give it to a field of a :class:`ResourceConfigModel`.  When the config
    leaves the key out or gives ``null``, the model validates ``default`` in
    place of it.  The normalized resource config holds the key with
    ``default``, because the model sets the key.
    """
    return Field(default=default, json_schema_extra={_FILLED_DEFAULT: True})


class ResourceConfigModel(BaseModel):
    """The base of each resource config model and of each nested block."""

    model_config = ConfigDict(strict=True, extra="forbid")

    #: The default of each field of :func:`filled_default`, by field name.
    _filled_defaults: ClassVar[dict[str, Any]] = {}

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        cls._filled_defaults = {
            name: field.default
            for name, field in cls.model_fields.items()
            if isinstance(field.json_schema_extra, dict)
            and field.json_schema_extra.get(_FILLED_DEFAULT)
        }

    @model_validator(mode="before")
    @classmethod
    def _fill_the_defaults(cls, data: Any) -> Any:
        """Fill each default that the config leaves out or gives ``null``."""
        if not cls._filled_defaults or not isinstance(data, dict):
            return data
        filled = {
            name: value for name, value in cls._filled_defaults.items()
            if data.get(name) is None}
        return {**data, **filled} if filled else data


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
