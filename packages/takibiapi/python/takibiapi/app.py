"""``TakibiAPI``: a REST app on ASGI whose routes are OpenAPI operations described with Python types.

Run it with any ASGI server (``uvicorn module:app``), with Granian's faster RSGI interface
(``granian --interface rsgi module:app``), or call ``await app.request("/path")`` in tests. Request
parts are checked against their types before the handler runs (``c.req.valid``); ``Annotated``
keywords and responses are not checked.
"""

from __future__ import annotations

import inspect
import logging
import typing
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal, NamedTuple, Self, TypeVar, get_args, get_origin
from urllib.parse import unquote

from .context import (
    ClientDisconnectedError,
    Context,
    MalformedJSONError,
    RawHeaders,
    Request,
    Response,
    TypedResponse,
    is_json,
    own_copy,
    problem,
)
from .openapi import OpenAPIConfig, build_document, check_config
from .route import AnyRoute, ResponseConfig, StatusCode, route_class
from .router import Prefix, check_path, new_router
from .schema import LISTED_ISSUES, ValidationError, dumps
from .schemas import Checker, Encoder, ResponseEncoders, Schemas, TypeSchemas, json_default

Handler = Callable[[Context[Any]], Response | Awaitable[Response]]
Next = Callable[[], Awaitable[Response]]
# ``async def mw(c, next): ...; res = await next(); ...; return res`` (return early to stop). Without a
# ``return``, as in Hono, the answer is what ``next()`` gave.
Middleware = Callable[[Context[Any], Next], Awaitable[Response | None]]
# ``onError`` / ``notFound`` take handlers ``def h(c)`` (the error is ``c.error``) and middleware
# ``async def mw(c, next)``; ``next()`` runs the rest of the chain and is ``None`` when it ends
# without an answer, which the built-in response then gives.
FallbackNext = Callable[[], Awaitable[Response | None]]
FallbackMiddleware = Callable[[Context[Any], FallbackNext], Awaitable[Response | None]]
FallbackHandler = Callable[[Context[Any]], Response | Awaitable[Response | None] | None]
Fallback = FallbackHandler | FallbackMiddleware


# A checked request part, as ``c.req.valid(target)`` names it.
ValidTarget = Literal["param", "query", "header", "cookie", "json"]


class ValidationResult(NamedTuple):
    """What ``defaultHook`` is given: the request part that does not match its schema, and why."""

    target: ValidTarget
    issues: list[dict[str, Any]]  # [{"path", "code", "message"}], the first 100


# ``defaultHook``: the response to an invalid request part, or ``None`` for the built-in 422.
Hook = Callable[[ValidationResult, Context[Any]], Response | Awaitable[Response | None] | None]

# The registered route; its handler takes ``c: Context[that route]``.
_TR = TypeVar("_TR", bound=AnyRoute)
_K = TypeVar("_K", bound=StatusCode | Literal["default"])

# The parts given as parameters, by their key in a route's ``request``.
_PARAMETERS: dict[str, ValidTarget] = {"params": "param", "query": "query", "headers": "header", "cookies": "cookie"}
# Where each checked part lives, as an OpenAPI parameter location ("in") for error reports.
_LOCATIONS = {"param": "path", "query": "query", "header": "header", "cookie": "cookie", "json": "body"}
VALIDATION_PROBLEM_TYPE = "/problems/validation-error"

log = logging.getLogger("takibiapi")


class _Hook(NamedTuple):
    """An app's ``defaultHook`` and the responses it declares."""

    fn: Hook
    responses: Mapping[Any, Any]  # for the document
    encoders: ResponseEncoders | None  # for c.json, as in _Entry


class _Entry:
    __slots__ = ("checks", "handler", "hook", "is_async", "other_bodies", "responses")

    def __init__(
        self,
        handler: Callable[..., Any],
        checks: list[tuple[ValidTarget, Checker, bool]] | None = None,
        responses: ResponseEncoders | None = None,
        hook: _Hook | None = None,
        other_bodies: Sequence[str] = (),
    ) -> None:
        self.handler = handler
        self.is_async = inspect.iscoroutinefunction(handler)
        self.checks = checks or []  # (target, checker, required) for c.req.valid
        self.responses = responses  # for c.json, or None when responses are not checked
        self.hook = hook  # answers a request part that does not match
        self.other_bodies = other_bodies  # the media types the route takes besides JSON, not checked

    def with_hook(self, hook: _Hook | None) -> _Entry:
        """The entry in an app with ``hook``. A mounted app's own hook stays, and so do the responses
        the route declares: the hook's are for the other statuses."""
        if hook is None or self.hook is not None or not self.checks:
            return self
        responses = self.responses
        if hook.encoders is not None:
            responses = {**hook.encoders, **(responses or {})}
        return _Entry(self.handler, self.checks, responses, hook, self.other_bodies)


class _Fallback:
    """One ``onError`` / ``notFound`` registration: runs for paths under ``prefix``; handlers of
    more deeply mounted apps (``depth``) come first, then registration order."""

    __slots__ = ("depth", "fn", "is_middleware", "prefix")

    def __init__(self, fn: Fallback, prefix: Prefix, depth: int = 0) -> None:
        self.fn: Callable[..., Any] = fn  # called as ``fn(c)`` or ``fn(c, next)``, by is_middleware
        self.prefix = prefix
        self.depth = depth
        self.is_middleware = _arity(fn) >= 2

    def mounted(self, prefix: Prefix) -> _Fallback:
        return _Fallback(self.fn, Prefix(prefix.text + self.prefix.text), self.depth + 1)


class TakibiAPI:
    """``app = TakibiAPI()``; ``app.openapi(route, handler)``; ``app.doc("/doc", {...})``."""

    # How the types in routes become checks and OpenAPI schemas (see takibiapi.schemas).
    schemas: Schemas = TypeSchemas()

    def __init__(
        self,
        *,
        defaultHook: Hook | None = None,  # noqa: N803
        defaultHookResponses: Mapping[_K, ResponseConfig[Any]] | None = None,  # noqa: N803
    ) -> None:
        """``defaultHook(result, c)`` answers a request part that does not match its schema, as in
        ``@hono/zod-openapi``; where it returns ``None``, the built-in 422 does.
        ``defaultHookResponses`` are the responses it gives, written as a route's: the document has
        them in place of the built-in 422, for each status the route does not declare itself."""
        if defaultHook is None and defaultHookResponses is not None:
            raise TypeError("defaultHookResponses are the responses of defaultHook: pass the hook too")
        self._router = new_router()
        self._registrations: list[tuple[str, str, _Entry]] = []
        self._hook: _Hook | None = None
        if defaultHook is not None:
            responses = defaultHookResponses or {}
            self._hook = _Hook(defaultHook, responses, self._encoders(responses))
        self._routes: list[tuple[type[AnyRoute], _Hook | None]] = []
        self._middleware: list[tuple[Prefix, Middleware]] = []
        self._on_error_fallbacks: list[_Fallback] = []
        self._not_found_fallbacks: list[_Fallback] = []
        self._documents: dict[int, bytes] = {}
        self._json_default = json_default(self.schemas)

    # -- routes ------------------------------------------------------------------------------- #
    def openapi(
        self, route: type[_TR], handler: Callable[[Context[_TR]], TypedResponse | Awaitable[TypedResponse]]
    ) -> Self:
        """Register ``route`` with its handler.

        The route must be declared as a class (``class getTodoRoute(createRoute({...}))``) and
        the handler must take it as ``c: Context[getTodoRoute]``; anything else is a ``TypeError``.
        For the type checker, the handler returns what ``c.json`` / ``c.text`` / ``c.body`` build,
        with a status the route declares.
        The request parts the route declares are checked against their types before the handler
        runs (422 when they do not match) and read with ``c.req.valid(...)``.
        """
        _check_handler(route, handler)
        request = route.config.get("request") or {}
        checks: list[tuple[ValidTarget, Checker, bool]] = []
        for key, target in _PARAMETERS.items():
            if request.get(key) is not None:
                checks.append((target, self.schemas.checker(request[key], target), True))
        body = request.get("body") or {}
        content = body.get("content") or {}
        for media_type, media in content.items():
            if is_json(media_type) and media.get("schema") is not None:
                checks.append(
                    ("json", self.schemas.checker(media["schema"], "json"), bool(body.get("required", False)))
                )
        encoders = self._encoders(route.config.get("responses") or {})
        others = [media_type.lower() for media_type in content if not is_json(media_type)]
        self._add(route.method, route.path, _Entry(handler, checks, encoders, None, others).with_hook(self._hook))
        self._routes.append((route, self._hook))
        self._documents.clear()
        return self

    def route(self, prefix: str, app: TakibiAPI) -> Self:
        """Mount ``app``'s routes and middleware under ``prefix``: ``app.route("/v1", v1)``, or with
        parameters, ``app.route("/orgs/{orgId}", orgs)``."""
        if type(app.schemas) is not type(self.schemas):
            raise TypeError(
                f"cannot mount a {type(app).__name__} app with other schemas into a {type(self).__name__} app"
            )
        at = Prefix(prefix)
        for method, path, entry in app._registrations:
            self._add(method, at.join(path), entry.with_hook(self._hook))
        for under, middleware in app._middleware:
            self._middleware.append((Prefix(at.text + under.text), middleware))
        self._on_error_fallbacks.extend(f.mounted(at) for f in app._on_error_fallbacks)
        self._not_found_fallbacks.extend(f.mounted(at) for f in app._not_found_fallbacks)
        for route, hook in app._routes:
            self._routes.append((route_class({**route.config, "path": at.join(route.path)}), hook or self._hook))
        self._documents.clear()
        return self

    def use(self, middleware: Middleware, *, prefix: str = "") -> Self:
        """Run ``middleware`` around the handlers (only under ``prefix`` if given)::

            async def cors(c, next):
                res = await next()
                res.headers["access-control-allow-origin"] = "*"
                return res

        ``prefix`` is whole path segments, read as in a route's path: ``"/orgs/{orgId}"`` covers
        ``/orgs/7`` and ``/orgs/7/users``, not ``/orgs``. It has no wildcard: ``"/api"`` covers what
        ``"/api/*"`` does in Hono.
        """
        self._middleware.append((Prefix(prefix), middleware))
        return self

    def onError(self, *handlers: Fallback, prefix: str = "") -> Self:  # noqa: N802
        """Answer for exceptions raised by handlers and middleware, as Hono's ``app.onError``::

            app.onError(lambda c: c.json({"error": str(c.error)}, 500))

        The exception is ``c.error``. Registrations compose rather than replace each other:
        ``async def mw(c, next)`` runs around the ones registered after it (``await next()`` is
        their answer, ``None`` when there is none), a ``def h(c)`` handler ends the chain by
        returning a response, and when the chain ends without one the built-in 500 Problem
        Details answers. ``prefix`` limits the handlers to paths under it. The handlers of a
        mounted app (``app.route``) come first for its paths; at the same depth, registration
        order. An exception from a handler here is logged and answered by the built-in response.
        """
        self._on_error_fallbacks.extend(_Fallback(fn, Prefix(prefix)) for fn in handlers)
        return self

    def notFound(self, *handlers: Fallback, prefix: str = "") -> Self:  # noqa: N802
        """Answer for paths with no route (default: 404 Problem Details; a known path with another
        method answers 405 before this). Composes like :meth:`onError`::

            app.notFound(lambda c: c.text("not here", 404))
            app.notFound(mw, lambda c: c.text("no such API", 404), prefix="/api")
        """
        self._not_found_fallbacks.extend(_Fallback(fn, Prefix(prefix)) for fn in handlers)
        return self

    # -- OpenAPI documents ---------------------------------------------------------------------- #
    def getOpenAPIDocument(self, config: OpenAPIConfig) -> dict[str, Any]:  # noqa: N802
        """The OpenAPI document for the ``openapi`` version given in ``config`` (3.0.x or 3.1.x)."""
        routes = [(route, None if hook is None else hook.responses) for route, hook in self._routes]
        return build_document(routes, config, self.schemas)

    def doc(self, path: str, config: OpenAPIConfig) -> Self:
        """Serve the OpenAPI document at ``GET path`` (generated once, after the routes are known)."""
        check_config(config)
        key = id(config)

        def serve(c: Context[Any]) -> Response:
            body = self._documents.get(key)
            if body is None:
                body = self._documents[key] = dumps(self.getOpenAPIDocument(config))
            return Response(body, 200, {"content-type": "application/json"})

        self._add("GET", path, _Entry(serve))
        return self

    # -- dispatch ------------------------------------------------------------------------------- #
    def _add(self, method: str, path: str, entry: _Entry) -> None:
        check_path(path, "path")
        self._router.add(method, path, entry)
        self._registrations.append((method.upper(), path, entry))

    def _encoders(self, responses: Mapping[Any, Any]) -> ResponseEncoders | None:
        """What checks and writes ``c.json(...)`` for each declared response; ``None`` when nothing does."""
        out: dict[int | str, dict[str, Encoder | None]] = {}
        for status, response in responses.items():
            encoders: dict[str, Encoder | None] = {}
            for media_type, media in (response.get("content") or {}).items():
                schema = media.get("schema")
                encoders[media_type.lower()] = None if schema is None else self.schemas.response_encoder(schema)
            out[int(status) if str(status).isdigit() else status] = encoders
        checked = any(encoder is not None for encoders in out.values() for encoder in encoders.values())
        return out if checked else None

    async def handle(
        self,
        method: str,
        path: str,
        query_string: bytes = b"",
        raw_headers: RawHeaders | None = None,
        receive: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    ) -> Response:
        matched = self._router.match(method, path)
        if matched is None and method == "HEAD":
            matched = self._router.match("GET", path)
        entry, params = matched if matched is not None else (None, {})
        c: Context[Any] = Context(
            Request(method, path, params, query_string, raw_headers or [], receive),
            entry.responses if entry is not None else None,
            self._json_default,
        )
        chain = [m for prefix, m in self._middleware if prefix.covers(path)] if self._middleware else []
        res = await self._through(chain, 0, entry, c)
        try:
            _check_headers(res.headers)
        except (TypeError, ValueError) as exc:  # here, and not in the server, so that onError answers
            c._headers = {k: v for k, v in (c._headers or {}).items() if _sendable({k: v})}
            res = c._complete(await self._answer_error(exc, c))
            try:
                _check_headers(res.headers)
            except (TypeError, ValueError) as failure:
                log.exception("%s %s: the error handler failed", method, path, exc_info=failure)
                res = _server_error(c)
        return res

    async def _through(self, chain: list[Middleware], i: int, entry: _Entry | None, c: Context[Any]) -> Response:
        """The answer of the middleware in ``chain`` from ``i``, around the handler. Past the first, it is
        what ``await next()`` gives the one before."""
        if i == len(chain):
            res = await self._dispatch(entry, c)
        else:
            inner: Response | None = None

            async def next() -> Response:
                nonlocal inner
                inner = await self._through(chain, i + 1, entry, c)
                return inner

            try:
                out = await chain[i](c, next)
                if out is None:
                    out = inner
                if not isinstance(out, Response):
                    raise TypeError(
                        f"middleware {_name(chain[i])} returned {type(out).__name__}, not a Response: "
                        "it has to answer itself, or to call `await next()`"
                    )
                res = out
            except (MalformedJSONError, ClientDisconnectedError) as exc:
                res = _answer_unreadable(exc, c)
            except Exception as exc:
                res = await self._answer_error(exc, c)
        res = c._complete(res)
        return own_copy(res) if i else res

    async def _dispatch(self, entry: _Entry | None, c: Context[Any]) -> Response:
        try:
            if entry is None:
                return await self._not_found(c)
            if entry.checks:
                failure = await _check_request(entry, c)
                if failure is not None:
                    return failure
            out = entry.handler(c)
            if entry.is_async:
                out = await out
            if not isinstance(out, Response):
                raise TypeError(
                    f"{entry.handler.__qualname__} returned {type(out).__name__}, not a Response (use c.json(...))"
                )
            return out
        except (MalformedJSONError, ClientDisconnectedError) as exc:
            return _answer_unreadable(exc, c)
        except Exception as exc:
            return await self._answer_error(exc, c)

    async def _not_found(self, c: Context[Any]) -> Response:
        allowed = self._router.allowed(c.req.path)
        if allowed:  # RFC 9110 15.5.6
            if "GET" in allowed:  # which answers HEAD too
                allowed = sorted({*allowed, "HEAD"})
            res = problem(405, "Method Not Allowed", f"{c.req.method} is not allowed here.", c.req.path)
            res.headers["allow"] = ", ".join(allowed)
            return res
        out = await self._fallback(_chain(self._not_found_fallbacks, c.req.path), 0, c)
        if out is None:
            return problem(404, "Not Found", f"No route for {c.req.method} {c.req.path}.", c.req.path)
        return out

    async def _answer_error(self, exc: Exception, c: Context[Any]) -> Response:
        log.exception("%s %s: unhandled error", c.req.method, c.req.path, exc_info=exc)
        c.error = exc
        chain = _chain(self._on_error_fallbacks, c.req.path)
        if chain:
            try:
                out = await self._fallback(chain, 0, c)
                if out is not None:
                    return out
            except Exception as failure:
                log.exception("%s %s: the error handler failed", c.req.method, c.req.path, exc_info=failure)
        return _server_error(c)

    async def _fallback(self, chain: list[_Fallback], i: int, c: Context[Any]) -> Response | None:
        """Runs the ``onError`` / ``notFound`` handlers in ``chain`` from ``i``; ``None`` past the end."""
        if i == len(chain):
            return None
        fallback = chain[i]
        out = fallback.fn(c, lambda: self._fallback(chain, i + 1, c)) if fallback.is_middleware else fallback.fn(c)
        if inspect.isawaitable(out):
            out = await out
        if out is not None and not isinstance(out, Response):
            raise TypeError(f"{fallback.fn.__qualname__} returned {type(out).__name__}, not a Response")
        return own_copy(out) if i and out is not None else out

    # -- ASGI ------------------------------------------------------------------------------------ #
    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "http":
            method = scope["method"]
            res = await self.handle(
                method, scope["path"], scope.get("query_string", b""), scope.get("headers"), receive
            )
            if isinstance(res, _Unsent):
                return
            items, body = _wire(res, method)
            # Python's str.encode here is faster than a Rust helper (measured).
            headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in items]
            await send({"type": "http.response.start", "status": res.status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
        elif kind == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return

    async def __rsgi__(self, scope: Any, protocol: Any) -> None:
        """Granian's RSGI interface (``granian --interface rsgi module:app``): no per-request ASGI
        message dicts, and one call sends the whole response."""
        if scope.proto != "http":
            return
        method = scope.method

        async def receive() -> dict[str, Any]:
            try:
                return {"type": "http.request", "body": await protocol(), "more_body": False}
            except Exception as exc:
                if type(exc).__name__ != "RSGIProtocolClosed":  # Granian is not imported here
                    raise
                return {"type": "http.disconnect"}

        res = await self.handle(method, scope.path, scope.query_string.encode("latin-1"), scope.headers, receive)
        if isinstance(res, _Unsent):
            return
        protocol.response_bytes(res.status, *_wire(res, method))

    async def request(
        self,
        path: str,
        *,
        method: str = "GET",
        json: Any = None,
        body: bytes | str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        """Call the app without a server, e.g. in tests: ``await app.request("/todos/1")``. The path is
        percent-decoded, as servers do."""
        path, _, query = path.partition("?")
        path = unquote(path)
        merged = {k.lower(): v for k, v in (headers or {}).items()}
        if json is not None:
            payload = dumps(json, self._json_default)
            merged.setdefault("content-type", "application/json")
        else:
            payload = body.encode() if isinstance(body, str) else (body or b"")
        raw_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in merged.items()]

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": payload, "more_body": False}

        return await self.handle(method.upper(), path, query.encode(), raw_headers, receive)


class _Unsent(Response):
    """What a request whose client has left is answered with, for middleware to see."""

    __slots__ = ()


def _answer_unreadable(exc: MalformedJSONError | ClientDisconnectedError, c: Context[Any]) -> Response:
    """The answer when the body cannot be read, wherever that was tried: not an error of the app."""
    if isinstance(exc, ClientDisconnectedError):
        log.info("%s", exc)
        return _Unsent(b"", 499)  # the status nginx logs for this
    return problem(400, "Bad Request", "The request body is not valid JSON.", c.req.path)  # RFC 9110 15.5.1


def _server_error(c: Context[Any]) -> Response:
    return problem(500, "Internal Server Error", "An unexpected error occurred.", c.req.path)


def _name(fn: Callable[..., Any]) -> str:
    return getattr(fn, "__qualname__", None) or type(fn).__qualname__


def _check_headers(headers: Mapping[str, Any]) -> None:
    """Raises for a header that cannot be sent, saying which one it is."""
    for name, values in headers.items():
        for value in values if isinstance(values, list) else (values,):
            if not isinstance(value, str):
                raise TypeError(f"the response header {name!r} is {type(value).__name__}, not a str")
            if not value.isprintable() and any(c in value for c in "\r\n\0"):
                raise ValueError(f"the response header {name!r} has a line break or NUL in its value")
            if not value.isascii():
                try:
                    value.encode("latin-1")
                except UnicodeEncodeError:
                    raise ValueError(
                        f"the response header {name!r} has characters outside Latin-1: percent-encode its value "
                        "(urllib.parse.quote)"
                    ) from None


def _sendable(headers: Mapping[str, Any]) -> bool:
    try:
        _check_headers(headers)
    except (TypeError, ValueError):
        return False
    return True


def _wire(res: Response, method: str) -> tuple[list[tuple[str, str]], bytes]:
    """The headers and the body as they are sent, with the ``content-length`` that RFC 9110 8.6 asks for."""
    items = [item for item in _header_items(res.headers) if item[0].lower() != "content-length"]
    own = res.headers.get("content-length")
    if res.status == 204 or res.status < 200:  # never
        return items, b""
    if res.status == 304 or (method == "HEAD" and own is not None and not res.body):
        # The length of what a GET would answer with 200, which only the handler can know.
        if isinstance(own, str):
            items.append(("content-length", own))
        return items, b""
    items.append(("content-length", str(len(res.body))))
    return items, b"" if method == "HEAD" else res.body


def _header_items(headers: Mapping[str, str | list[str]]) -> list[tuple[str, str]]:
    """The headers as (name, value) pairs: a list value (several ``Set-Cookie``) is one pair per item."""
    items: list[tuple[str, str]] = []
    for name, value in headers.items():
        if isinstance(value, list):
            items.extend((name, v) for v in value)
        else:
            items.append((name, value))
    return items


async def _check_request(entry: _Entry, c: Context[Any]) -> Response | None:
    """Fill ``c.req.valid(...)``; the error response when a part does not match its type."""
    req = c.req
    for target, checker, required in entry.checks:
        try:
            if target == "param":
                data = checker.decode(req._params, coerce=True)
            elif target == "query":
                queries = req._queries()
                raw = {name: v if repeats else v[0] for name, repeats in checker.names if (v := queries.get(name))}
                data = checker.decode(raw, coerce=True)
            elif target == "header":
                headers = req.header()
                raw = {name: headers[name.lower()] for name, _ in checker.names if name.lower() in headers}
                data = checker.decode(raw, coerce=True)
            elif target == "cookie":
                cookies = req.cookie()
                raw = {name: cookies[name] for name, _ in checker.names if name in cookies}
                data = checker.decode(raw, coerce=True)
            else:
                content_type = req.header("content-type") or ""
                if not required and not await req.body():  # not sent
                    req._valid.setdefault(target, None)
                    continue
                if not is_json(content_type):
                    if _accepts(entry.other_bodies, content_type):  # the handler reads it
                        req._valid.setdefault(target, None)
                        continue
                    detail = f"Content-Type {content_type or '(none)'} is not supported here"
                    return problem(415, "Unsupported Media Type", detail, req.path)  # RFC 9110 15.5.16
                try:  # parsed and checked in one pass
                    data = checker.decode_json(await req.body())
                except ValueError:  # RFC 9110 15.5.1 (ValidationError is not a ValueError)
                    return problem(400, "Bad Request", "The request body is not valid JSON.", req.path)
        except ValidationError as exc:  # well-formed but of the wrong type: RFC 9110 15.5.21
            more = len(exc.issues) > LISTED_ISSUES
            return await _answer_invalid(entry.hook, ValidationResult(target, exc.issues[:LISTED_ISSUES]), c, more)
        req._valid[target] = data
    return None


def _accepts(media_types: Sequence[str], content_type: str) -> bool:
    """Whether ``content_type`` is one of ``media_types``, which may be ranges (``image/*``)."""
    sent = content_type.partition(";")[0].strip().lower()
    return any(sent == m or m == "*/*" or (m.endswith("/*") and sent.startswith(m[:-1])) for m in media_types if sent)


async def _answer_invalid(hook: _Hook | None, result: ValidationResult, c: Context[Any], more: bool) -> Response:
    """The hook's response, or the built-in 422 without a hook or when it returns ``None``."""
    if hook is not None:
        out = hook.fn(result, c)
        if inspect.isawaitable(out):
            out = await out
        if out is not None:
            if not isinstance(out, Response):
                raise TypeError(f"defaultHook returned {type(out).__name__}, not a Response (use c.json(...))")
            return out
    return _validation_problem(result.target, result.issues, c.req.path, more)


def _validation_problem(target: str, issues: list[dict[str, Any]], instance: str, more: bool) -> Response:
    """422 Problem Details with one entry per issue (``ValidationProblem`` in the document); ``more``: there
    are others."""
    location = _LOCATIONS[target]
    errors = [
        {
            "in": location,
            "path": _shortened(".".join(_shortened(str(p)) for p in issue["path"])),
            "code": issue["code"],
            "message": issue["message"],
        }
        for issue in issues
    ]
    detail = f"The request {location} is invalid." if location == "body" else f"Invalid {location} parameters."
    if more:
        detail += f" Only the first {LISTED_ISSUES} errors are listed."
    return problem(422, "Unprocessable Content", detail, instance, VALIDATION_PROBLEM_TYPE, errors=errors)


def _shortened(text: str) -> str:
    """The keys of a request can be of any length, and a path has them once for every error under them."""
    return text if len(text) <= 1000 else f"{text[:1000]}…"


def _check_handler(route: type[AnyRoute], handler: Callable[..., Any]) -> None:
    """Routes are named classes and handlers say which one they serve: ``c: Context[route]``."""
    if route._generated:
        raise TypeError(
            f"declare the route as a class to name it in the handler: "
            f"class getTodoRoute(createRoute({{...}})) (got {route.__name__})"
        )
    name = getattr(handler, "__qualname__", repr(handler))
    expected = f"def {route.__name__}Handler(c: Context[{route.__name__}])"
    params = list(inspect.signature(handler).parameters.values())
    if not params:
        raise TypeError(f"{name} takes no context; write it as {expected}")
    try:
        annotation = typing.get_type_hints(handler).get(params[0].name)
    except Exception as exc:
        raise TypeError(
            f"cannot resolve the annotations of {name} ({exc}); define {route.__name__} at module level"
        ) from exc
    if get_origin(annotation) is not Context or get_args(annotation) != (route,):
        raise TypeError(f"{name} must take the route's context: {expected}")


def _chain(fallbacks: list[_Fallback], path: str) -> list[_Fallback]:
    """The handlers for ``path``: the more deeply mounted first, then in registration order."""
    return sorted((f for f in fallbacks if f.prefix.covers(path)), key=lambda f: -f.depth)


def _arity(fn: Callable[..., Any]) -> int:
    try:
        return len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):  # a builtin or a callable without a signature: ``h(c)``
        return 1


__all__ = [
    "Fallback",
    "FallbackHandler",
    "FallbackMiddleware",
    "FallbackNext",
    "Hook",
    "Middleware",
    "Next",
    "TakibiAPI",
    "ValidationResult",
]
