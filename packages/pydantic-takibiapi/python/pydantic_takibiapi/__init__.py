"""pydantic-takibiapi: takibi with pydantic models as the schemas, checked strictly.

    from pydantic_takibiapi import Context, Model, Response, TakibiAPI, createRoute

Schemas are :class:`Model` subclasses (pydantic models with ``strict=True`` and
``extra="forbid"``). Requests are checked with pydantic before the handler runs, ``Field``
constraints included; responses are checked against the declared model; the OpenAPI document
comes from pydantic's JSON Schema.
"""

from pydantic_takibiapi.app import TakibiAPI
from pydantic_takibiapi.model import Model, ValidationErrorItem, ValidationProblem
from pydantic_takibiapi.schemas import PydanticSchemas
from takibiapi import (
    Context,
    Hook,
    Middleware,
    Next,
    OpenAPIConfig,
    Request,
    RequestConfig,
    Response,
    ResponseConfig,
    ResponseValidationError,
    Route,
    RouteConfig,
    StatusCode,
    TypedResponse,
    ValidationError,
    ValidationResult,
    problem,
)
from takibiapi.route import createCheckedRoute as createRoute

__all__ = [
    "Context",
    "Hook",
    "Middleware",
    "Model",
    "Next",
    "OpenAPIConfig",
    "PydanticSchemas",
    "Request",
    "RequestConfig",
    "Response",
    "ResponseConfig",
    "ResponseValidationError",
    "Route",
    "RouteConfig",
    "StatusCode",
    "TakibiAPI",
    "TypedResponse",
    "ValidationError",
    "ValidationErrorItem",
    "ValidationProblem",
    "ValidationResult",
    "createRoute",
    "problem",
]
__version__ = "0.5.1"
