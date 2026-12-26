"""``PydanticSchemas``: pydantic models as takibi's schemas (see ``takibiapi.schemas``).

Requests are checked with pydantic, constraints included (``Field(ge=1, min_length=1)``):
parameters from the path, query, headers and cookies are read from their text, JSON bodies
strictly (``"1"`` is not an ``int``) and without undeclared keys. Responses are checked against
the model the route declares for the status before they are written. Every model must be strict
(``Model``, or ``strict=True`` and ``extra="forbid"``).
"""

from __future__ import annotations

import enum
import functools
import types
import typing
from collections.abc import Iterator
from typing import Any, Literal, Union, get_args, get_origin

import pydantic
from pydantic import AliasChoices, BaseModel, TypeAdapter
from pydantic.fields import FieldInfo
from pydantic.json_schema import JsonSchemaMode

from takibiapi import ValidationError
from takibiapi.schema import MAX_ISSUES

from .model import ValidationProblem

REF_TEMPLATE = "#/components/schemas/{model}"


def _issues(exc: pydantic.ValidationError) -> list[dict[str, Any]]:
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    return [{"path": list(e["loc"]), "code": e["type"], "message": e["msg"]} for e in errors[:MAX_ISSUES]]


def _strict_error(tp: Any) -> str | None:
    """Why ``tp`` is not strict enough, or None: every model must be strict and forbid extra keys,
    and plain dataclasses / TypedDicts (whose settings cannot say so) are not allowed."""
    seen: set[int] = set()

    def walk(tp: Any) -> Iterator[str]:
        origin = get_origin(tp)
        if origin is typing.Annotated:
            yield from walk(get_args(tp)[0])
            return
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            if id(tp) in seen:
                return
            seen.add(id(tp))
            config = tp.model_config
            if config.get("strict") is not True or config.get("extra") != "forbid":
                yield f"{tp.__name__} is not strict (subclass pydantic_takibiapi.Model)"
            for field in tp.model_fields.values():
                yield from walk(field.annotation)
            return
        if typing.is_typeddict(tp) or (isinstance(tp, type) and hasattr(tp, "__dataclass_fields__")):
            yield f"{tp.__name__} is a {'TypedDict' if typing.is_typeddict(tp) else 'dataclass'} (use a Model)"
            return
        for arg in get_args(tp):
            if not isinstance(arg, (str, int, float, bool, enum.Enum)) and arg is not Ellipsis and arg is not None:
                yield from walk(arg)

    return next(walk(tp), None)


def _strict_adapter(tp: Any) -> TypeAdapter[Any]:
    error = _strict_error(tp)
    if error is not None:
        raise TypeError(error)
    return TypeAdapter(tp)


def _repeats(annotation: Any) -> bool:
    """Whether a query field collects every value of its key (``list[str]``, ``list[int] | None``)."""
    args = get_args(annotation) if get_origin(annotation) in (Union, types.UnionType) else (annotation,)
    return any(a in (list, tuple, set, frozenset) or get_origin(a) in (list, tuple, set, frozenset) for a in args)


def _names(model: type[BaseModel], name: str, field: FieldInfo) -> list[str]:
    """The names pydantic reads a parameter from, the documented one first. ``alias`` and
    ``alias_generator`` set the ``validation_alias`` too."""
    alias = field.validation_alias
    if alias is None or model.model_config.get("validate_by_alias") is False:
        return [name]
    choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
    names = [choice for choice in choices if isinstance(choice, str)]
    if not names:
        raise TypeError(f"{model.__name__}.{name} has no name to be sent under (its validation_alias is an AliasPath)")
    return names


class _Checker:
    __slots__ = ("_adapter", "_choices", "names")

    def __init__(self, tp: Any, target: str) -> None:
        self._adapter = _strict_adapter(tp)
        self.names: list[tuple[str, bool]] = []
        self._choices: list[list[str]] = []  # the names of each parameter that has several
        if target == "json":
            return
        if not (isinstance(tp, type) and issubclass(tp, BaseModel)):
            raise TypeError(f"request {target} parts must be a Model, got {tp!r}")
        for name, field in tp.model_fields.items():
            names = _names(tp, name, field)
            self.names += [(n, _repeats(field.annotation)) for n in names]
            if len(names) > 1:
                self._choices.append(names)

    def decode(self, value: Any, *, coerce: bool) -> Any:
        for names in self._choices:  # pydantic reads the first one sent, and would refuse the others as undeclared
            for spare in [n for n in names if n in value][1:]:
                value = {k: v for k, v in value.items() if k != spare}
        try:  # parameters arrive as text: convert ("7" -> 7) even though the model is strict
            return self._adapter.validate_python(value, strict=False if coerce else None)
        except pydantic.ValidationError as exc:
            raise ValidationError(_issues(exc)) from None

    def decode_json(self, data: bytes) -> Any:
        try:
            return self._adapter.validate_json(data)
        except pydantic.ValidationError as exc:
            issues = _issues(exc)
            if issues[0]["code"] == "json_invalid":
                raise ValueError(issues[0]["message"]) from None
            raise ValidationError(issues) from None


class _Encoder:
    __slots__ = ("_adapter",)

    def __init__(self, tp: Any) -> None:
        self._adapter = _strict_adapter(tp)

    def encode_json(self, value: Any) -> bytes:
        try:
            checked = self._adapter.validate_python(value)
        except pydantic.ValidationError as exc:
            raise ValidationError(_issues(exc)) from None
        return self._adapter.dump_json(checked, by_alias=True)  # the names in the document


class _DocBuilder:
    """Collects every schema the document needs and generates them in one pydantic pass, so named
    models are written once to ``components.schemas`` (with ``-Input`` / ``-Output`` variants when
    a model reads and writes differently). ``of`` returns a placeholder dict, filled in place when
    ``components`` is read (``build_document`` reads it last)."""

    def __init__(self, openapi31: bool) -> None:
        self.openapi31 = openapi31
        self._pending: list[tuple[dict[str, Any], JsonSchemaMode, TypeAdapter[Any]]] = []
        self._components: dict[str, Any] | None = None

    def of(self, tp: Any, io: Literal["input", "output"] = "input") -> dict[str, Any]:
        placeholder: dict[str, Any] = {}
        mode: JsonSchemaMode = "validation" if io == "input" else "serialization"
        self._pending.append((placeholder, mode, _adapter_for_doc(tp)))
        return placeholder

    def parameters(self, tp: Any, location: str) -> list[dict[str, Any]]:
        if not (isinstance(tp, type) and issubclass(tp, BaseModel)):
            raise TypeError(f"{location} parameters must be a Model, got {tp!r}")
        out: list[dict[str, Any]] = []
        for name, field in tp.model_fields.items():
            param: dict[str, Any] = {
                "name": _names(tp, name, field)[0],
                "in": location,
                "required": location == "path" or field.is_required(),
                "schema": self.of(typing.Annotated[field.annotation, _without_alias(field)]),
            }
            if field.description:
                param["description"] = field.description
            out.append(param)
        return out

    @property
    def components(self) -> dict[str, Any]:
        if self._components is None:
            inputs: list[tuple[int, JsonSchemaMode, TypeAdapter[Any]]] = [
                (i, mode, adapter) for i, (_, mode, adapter) in enumerate(self._pending)
            ]
            schemas, definitions = TypeAdapter.json_schemas(inputs, ref_template=REF_TEMPLATE)
            for i, (placeholder, mode, _) in enumerate(self._pending):
                placeholder.update(self._convert(_untitled(schemas[(i, mode)])))
            defs = definitions.get("$defs", {})
            self._components = {name: self._convert(schema) for name, schema in defs.items()}
        return self._components

    def _convert(self, schema: Any) -> Any:
        return schema if self.openapi31 else to_openapi30(schema)


@functools.cache
def _adapter_for_doc(tp: Any) -> TypeAdapter[Any]:
    return TypeAdapter(tp)


def _without_alias(field: FieldInfo) -> FieldInfo:
    """The field's constraints and description, for a parameter's own schema."""
    return FieldInfo.merge_field_infos(field, alias=None, validation_alias=None, serialization_alias=None, title=None)


def _untitled(schema: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in schema.items() if k != "title"}


def to_openapi30(schema: Any) -> Any:
    """pydantic's JSON Schema (2020-12, as OpenAPI 3.1 uses) written for OpenAPI 3.0: ``null`` in
    unions becomes ``nullable``, ``const`` an ``enum``, ``examples`` an ``example``, numeric
    ``exclusiveMinimum`` / ``exclusiveMaximum`` the boolean form, and ``$ref`` siblings ``allOf``."""
    if isinstance(schema, list):
        return [to_openapi30(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: to_openapi30(v) if isinstance(v, (dict, list)) else v for k, v in schema.items()}
    for key in ("anyOf", "oneOf"):
        members = out.get(key)
        if isinstance(members, list) and {"type": "null"} in members:
            rest = [m for m in members if m != {"type": "null"}]
            del out[key]
            if len(rest) == 1 and "$ref" not in rest[0]:
                out = {**rest[0], **out}
            elif len(rest) == 1:
                out["allOf"] = rest
            else:
                out[key] = rest
            out["nullable"] = True
    if isinstance(out.get("type"), list):
        kinds = [t for t in out["type"] if t != "null"]
        if len(kinds) < len(out["type"]):
            out["nullable"] = True
        out["type"] = kinds[0] if len(kinds) == 1 else kinds
    if "const" in out:
        out["enum"] = [out.pop("const")]
    if out.get("nullable") is True and isinstance(out.get("enum"), list) and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]  # it lists every valid value, whatever nullable says
    if isinstance(out.get("examples"), list):
        examples = out.pop("examples")
        if examples:
            out["example"] = examples[0]
    for exclusive, bound in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
        if isinstance(out.get(exclusive), (int, float)) and not isinstance(out.get(exclusive), bool):
            out[bound] = out.pop(exclusive)
            out[exclusive] = True
    if "$ref" in out and len(out) > 1:
        ref = out.pop("$ref")
        out["allOf"] = [{"$ref": ref}, *out.get("allOf", [])]
    return out


class PydanticSchemas:
    """pydantic models as takibi's schemas: request and response checks, constraints included."""

    validation_problem: Any = ValidationProblem

    def checker(self, tp: Any, target: str) -> _Checker:
        return _Checker(tp, target)

    def response_encoder(self, tp: Any) -> _Encoder:
        return _Encoder(tp)

    def builder(self, openapi31: bool) -> _DocBuilder:
        return _DocBuilder(openapi31)


__all__ = ["PydanticSchemas", "to_openapi30"]
