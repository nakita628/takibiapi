"""The handler's ``c``: the request (``c.req``) and the response builders (``c.json`` / ...)."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Generic, Literal, Self, TypeVar, overload
from urllib.parse import unquote

from .route import AnyRoute, Route
from .schema import ValidationError, dumps, loads, parse_query

if TYPE_CHECKING:
    from .schemas import ResponseEncoders

Receive = Callable[[], Awaitable[dict[str, Any]]]
# ASGI's (bytes, bytes) pairs, or an RSGI headers object (``.items()`` of str pairs).
RawHeaders = list[tuple[bytes, bytes]] | Any

# The route a context belongs to. Covariant, so ``Context[getTodoRoute]`` (a subclass of
# ``Route[TodoIdParams, ...]``) matches the self-typed overloads below.
TR = TypeVar("TR", bound=AnyRoute, covariant=True)
_P = TypeVar("_P")
_Q = TypeVar("_Q")
_J = TypeVar("_J")
_H = TypeVar("_H")
_B = TypeVar("_B")
_S = TypeVar("_S")

JSON_TYPE = "application/json"
PROBLEM_JSON = "application/problem+json"


# A header's value; a list sends the header once per item (several ``Set-Cookie``).
HeaderValue = str | list[str]


class Headers(dict[str, HeaderValue]):
    """The headers of a response. The case of a name does not matter: they are kept in lower case."""

    __slots__ = ()

    def __init__(self, headers: Mapping[str, HeaderValue] | None = None) -> None:
        super().__init__()
        if headers:  # lists are copied too: ``headers`` may be a constant, and middleware changes these
            for k, v in headers.items():
                super().__setitem__(k.lower(), list(v) if isinstance(v, list) else v)

    def __getitem__(self, name: str) -> HeaderValue:
        return super().__getitem__(name.lower())

    def __setitem__(self, name: str, value: HeaderValue) -> None:
        super().__setitem__(name.lower(), value)

    def __delitem__(self, name: str) -> None:
        super().__delitem__(name.lower())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and super().__contains__(name.lower())

    def get(self, name: str, default: Any = None) -> Any:
        return super().get(name.lower(), default)

    def pop(self, name: str, *default: Any) -> Any:
        return super().pop(name.lower(), *default)

    def setdefault(self, name: str, default: Any = "") -> Any:
        return super().setdefault(name.lower(), default)

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update({k.lower(): v for k, v in dict(*args, **kwargs).items()})

    def __ior__(self, other: Any) -> Self:  # type: ignore[override]
        self.update(other)
        return self

    def copy(self) -> Headers:
        return Headers(self)


class Response:
    """What a handler returns: body bytes, status and headers (``c.json(...)`` builds one)."""

    # ``_from_context``: the headers it has from the context (``c.header``), as they were then.
    __slots__ = ("_from_context", "body", "headers", "status")

    def __init__(self, body: bytes = b"", status: int = 200, headers: Mapping[str, HeaderValue] | None = None) -> None:
        self.body = body
        self.status = status
        self.headers: dict[str, HeaderValue] = Headers(headers)
        self._from_context: dict[str, HeaderValue] | None = None

    def json(self) -> Any:
        return json.loads(self.body) if self.body else None

    def text(self) -> str:
        return self.body.decode()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.status}, {self.body[:60]!r})"


class TypedResponse(Response):
    """A response built by ``c.json`` / ``c.text`` / ``c.body``, whose status the type checker has
    matched against the route's responses. A handler registered with ``app.openapi`` must return
    one, so a ``Response`` built by hand is a type error there."""

    __slots__ = ()


def is_json(media_type: str) -> bool:
    """Whether a content type is JSON: ``application/json`` or ``...+json``, in any case and with or
    without parameters."""
    media_type = media_type.partition(";")[0].strip().lower()
    return media_type == JSON_TYPE or media_type.endswith("+json")


def own_copy(res: Response) -> Response:
    """``res`` with headers of its own: what ``await next()`` gives a middleware to change. ``res`` itself
    may be a constant of the app or come from a cache, and answer other requests too."""
    if type(res) is TypedResponse or type(res) is Response:
        out = type(res)(res.body, res.status, res.headers)
        out._from_context = res._from_context
        return out
    out = copy.copy(res)  # a subclass, which may have more attributes
    out.headers = Headers(res.headers)
    return out


def problem(status: int, title: str, detail: str, instance: str, type_: str = "about:blank", **extra: Any) -> Response:
    """An RFC 9457 Problem Details response (``application/problem+json``)."""
    body = {"type": type_, "title": title, "status": status, "detail": detail, "instance": instance, **extra}
    return Response(dumps(body), status, {"content-type": PROBLEM_JSON})


class ResponseValidationError(Exception):
    """A ``c.json(...)`` does not match the type the route declares for that status or, where none is
    declared, an instance does not match its own (only with schemas that check responses). The server
    broke its own contract: a 500."""

    def __init__(self, status: int, media_type: str, issues: list[dict[str, Any]]) -> None:
        super().__init__(f"response {status} {media_type} does not match its schema: {issues}")
        self.status = status
        self.media_type = media_type
        self.issues = issues


class MalformedJSONError(ValueError):
    """``await c.req.json()`` on a body that is not JSON; the app answers 400 Bad Request."""


class ClientDisconnectedError(Exception):
    """The client closed the connection before its whole body had arrived. Raised by what reads the body,
    so that the handler does not take a part for all of it; the app stops there and answers nobody."""


# The names of cookies seen in the wild, and ASCII 32-126 but `"`, `;` and `\` for their values (space
# and comma allowed).
_COOKIE_NAME = re.compile(r"^[!#-:<>-\[\]-~]+$")
_COOKIE_VALUE = re.compile(r"^[ !#-:<-\[\]-~]*$")


def parse_cookies(cookie: str, name: str | None = None) -> dict[str, str]:
    """The cookies of a ``Cookie`` header value (``name``: that one only); the first of a name wins."""
    if name is not None and name not in cookie:
        return {}
    parsed: dict[str, str] = {}
    for pair in cookie.split(";"):
        key, sep, value = pair.partition("=")
        if not sep:
            continue
        key = key.strip(" \t")
        if (name is not None and key != name) or not _COOKIE_NAME.match(key) or key in parsed:
            continue
        value = value.strip(" \t")
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        if _COOKIE_VALUE.match(value):
            parsed[key] = unquote(value)
            if name is not None:
                break
    return parsed


class Request(Generic[TR]):
    """The request. ``valid(...)`` gives the parts the route declares, checked against their types
    (and converted: ``"1"`` -> ``1`` for an ``int`` parameter) before the handler runs; the other
    methods give the raw request (parameters as the strings that were sent)."""

    __slots__ = (
        "_body",
        "_headers",
        "_json",
        "_params",
        "_query",
        "_query_string",
        "_raw_headers",
        "_receive",
        "_valid",
        "method",
        "path",
    )

    def __init__(
        self,
        method: str,
        path: str,
        params: dict[str, str],
        query_string: bytes,
        raw_headers: RawHeaders,
        receive: Receive | None,
    ) -> None:
        self.method = method
        self.path = path
        self._params = params
        self._query_string = query_string
        self._query: dict[str, list[str]] | None = None
        self._raw_headers = raw_headers
        self._headers: dict[str, str] | None = None
        self._receive = receive
        self._body: bytes | None = None
        self._json: Any = _UNSET
        self._valid: dict[str, Any] = {}

    # The checked part's type comes from the route: Route[params, query, json, headers, ...].
    @overload
    def valid(self: Request[Route[_P, Any, Any, Any, Any, Any]], target: Literal["param"]) -> _P: ...
    @overload
    def valid(self: Request[Route[Any, _Q, Any, Any, Any, Any]], target: Literal["query"]) -> _Q: ...
    @overload
    def valid(self: Request[Route[Any, Any, _J, Any, Any, Any]], target: Literal["json"]) -> _J: ...
    @overload
    def valid(self: Request[Route[Any, Any, Any, _H, Any, Any]], target: Literal["header"]) -> _H: ...
    @overload
    def valid(self, target: Literal["cookie"]) -> Any: ...

    def valid(self, target: str) -> Any:
        """The request part the route declares (``"param"``, ``"query"``, ``"json"``,
        ``"header"``, ``"cookie"``), checked against its type: a dataclass instance, a dict for a
        ``TypedDict``, ... Only types are checked, never ``Annotated`` keywords. ``"json"`` is ``None``
        when the body is optional (no ``"required": True``) and was not sent."""
        try:
            return self._valid[target]
        except KeyError:
            raise KeyError(f"no {target!r} type in this route's request config") from None

    @overload
    def param(self) -> dict[str, str]: ...
    @overload
    def param(self, name: str) -> str: ...

    def param(self, name: str | None = None) -> Any:
        """Path parameters: ``/todos/{todoId}`` -> ``c.req.param("todoId")`` (always present)."""
        return dict(self._params) if name is None else self._params[name]

    def _queries(self) -> dict[str, list[str]]:
        if self._query is None:
            self._query = parse_query(self._query_string)
        return self._query

    @overload
    def query(self) -> dict[str, str]: ...
    @overload
    def query(self, name: str) -> str | None: ...

    def query(self, name: str | None = None) -> Any:
        """The first value of each query key."""
        if name is None:
            return {k: v[0] for k, v in self._queries().items()}
        values = self._queries().get(name)
        return values[0] if values else None

    @overload
    def queries(self) -> dict[str, list[str]]: ...
    @overload
    def queries(self, name: str) -> list[str]: ...

    def queries(self, name: str | None = None) -> Any:
        """Every value of each query key: ``?tag=a&tag=b`` -> ``["a", "b"]``."""
        if name is None:
            return {k: list(v) for k, v in self._queries().items()}
        return list(self._queries().get(name, ()))

    @overload
    def header(self) -> dict[str, str]: ...
    @overload
    def header(self, name: str) -> str | None: ...

    def header(self, name: str | None = None) -> Any:
        """Request headers; names are lowercase. One that was sent several times has all the values,
        joined with ``, `` (cookies with ``; ``)."""
        if self._headers is None:
            raw: Any = self._raw_headers
            if type(raw) is list:
                pairs = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in raw]
            else:  # RSGI (Granian): already text
                pairs = [(k.lower(), v) for k, v in raw.items()]
            headers = dict(pairs)
            if len(headers) < len(pairs):  # RFC 9110 5.3, and RFC 9113 8.2.3 for cookies
                headers = {}
                for k, v in pairs:
                    headers[k] = f"{headers[k]}{'; ' if k == 'cookie' else ', '}{v}" if k in headers else v
            self._headers = headers
        return dict(self._headers) if name is None else self._headers.get(name.lower())

    @overload
    def cookie(self) -> dict[str, str]: ...
    @overload
    def cookie(self, name: str) -> str | None: ...

    def cookie(self, name: str | None = None) -> Any:
        """The cookies, decoded, as :func:`takibiapi.cookie.getCookie` gives them."""
        jar = parse_cookies(self.header("cookie") or "", name)
        return jar if name is None else jar.get(name)

    async def body(self) -> bytes:
        """The raw request body. Raises :class:`ClientDisconnectedError` when the rest of it never came."""
        if self._body is None:
            chunks: list[bytes] = []
            more = self._receive is not None
            while more:
                assert self._receive is not None
                message = await self._receive()
                if message["type"] == "http.disconnect":
                    raise ClientDisconnectedError(
                        f"{self.method} {self.path}: the client left before the body had arrived"
                    )
                chunks.append(message.get("body", b""))
                more = message.get("more_body", False)
            self._body = b"".join(chunks)
        return self._body

    async def text(self) -> str:
        """The body as text; what is not UTF-8 in it is replaced (``\ufffd``), as in the Fetch API."""
        return (await self.body()).decode(errors="replace")

    async def json(self) -> Any:
        """The body parsed as JSON (not checked: use ``c.req.valid("json")`` for the checked one)."""
        if self._json is _UNSET:
            data = await self.body()
            try:
                self._json = loads(data) if data else None
            except ValueError as exc:
                raise MalformedJSONError(str(exc)) from None
        return self._json


_UNSET: Any = object()


class Context(Generic[TR]):
    """``c`` in a handler. ``Context[getTodoRoute]`` types ``c.req.valid(...)`` from the route's
    request types and ``c.json(...)`` from its responses."""

    __slots__ = ("_headers", "_json_default", "_responses", "_vars", "error", "req")

    def __init__(
        self,
        req: Request[TR],
        responses: ResponseEncoders | None = None,
        json_default: Callable[[Any], Any] | None = None,
    ) -> None:
        self.req = req
        self.error: Exception | None = None  # the exception an ``onError`` handler answers
        self._headers: dict[str, HeaderValue] | None = None
        self._vars: dict[str, Any] | None = None
        self._responses = responses  # what ``json`` checks, or None when responses are not checked
        self._json_default = json_default  # ``dumps``'s, for what ``json`` writes without a declared response

    # ``value`` is one of the route's response bodies, and ``status`` one of its statuses (any status
    # when the route declares "default"). A status left out is 200, so it must be declared too.
    @overload
    def json(
        self: Context[Route[Any, Any, Any, Any, _B, Literal["default"]]],
        value: _B,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...
    @overload
    def json(
        self: Context[Route[Any, Any, Any, Any, _B, _S]],
        value: _B,
        status: _S = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...

    def json(
        self: Context[Any], value: Any, status: Any = 200, headers: Mapping[str, str] | None = None
    ) -> TypedResponse:
        """A JSON response. ``value`` and ``status`` are typed by the route's responses (for the
        type checker). With takibi's own schemas it is written as it is; schemas that check
        responses (``pydantic-takibiapi``) take a dict as well, and raise
        :class:`ResponseValidationError` when ``value`` does not match. Where no response is
        declared (``app.notFound``, middleware, ...), they write a dict as it is and an instance as
        its own class says."""
        media_type, encoder = JSON_TYPE, None
        if self._responses is not None:
            encoders = self._responses.get(status)
            if encoders is None:  # not declared: the "default" response describes it, if there is one
                encoders = self._responses.get("default")
            if encoders:
                if headers:
                    for k, v in headers.items():
                        if k.lower() == "content-type":
                            media_type = v.split(";", 1)[0].strip().lower()
                if media_type in encoders:
                    encoder = encoders[media_type]
                else:  # the status is declared with another JSON media type (application/problem+json)
                    encoder = next((e for name, e in encoders.items() if e is not None and is_json(name)), None)
        try:
            body = dumps(value, self._json_default) if encoder is None else encoder.encode_json(value)
        except ValidationError as exc:
            raise ResponseValidationError(status, media_type, exc.issues) from None
        return self._respond(body, status, headers, JSON_TYPE)

    @overload
    def text(
        self: Context[Route[Any, Any, Any, Any, Any, Literal["default"]]],
        text: str,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...
    @overload
    def text(
        self: Context[Route[Any, Any, Any, Any, Any, _S]],
        text: str,
        status: _S = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...

    def text(
        self: Context[Any], text: str, status: Any = 200, headers: Mapping[str, str] | None = None
    ) -> TypedResponse:
        """A ``text/plain`` response, with a status the route declares."""
        return self._respond(text.encode(), status, headers, "text/plain; charset=utf-8")

    @overload
    def body(
        self: Context[Route[Any, Any, Any, Any, Any, Literal["default"]]],
        data: bytes = b"",
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...
    @overload
    def body(
        self: Context[Route[Any, Any, Any, Any, Any, _S]],
        data: bytes = b"",
        status: _S = 200,
        headers: Mapping[str, str] | None = None,
    ) -> TypedResponse: ...

    def body(
        self: Context[Any], data: bytes = b"", status: Any = 200, headers: Mapping[str, str] | None = None
    ) -> TypedResponse:
        """Raw bytes (``c.body(status=204)`` for no content), with a status the route declares; set
        the content type in ``headers``."""
        return self._respond(data, status, headers, None)

    def header(self, name: str, value: str | None, *, append: bool = False) -> None:
        """Set a header on the answer to this request, whoever builds it: the handler, a middleware, or
        the app (404, 422, 500, ...). One that the response sets itself wins. ``append=True`` adds a value to the
        ones already set (a second ``Set-Cookie`` is sent as its own header), ``None`` removes it."""
        name = name.lower()
        if self._headers is None:
            self._headers = {}
        if value is None:
            self._headers.pop(name, None)
            return
        current = self._headers.get(name) if append else None
        if current is None:
            self._headers[name] = value
        elif isinstance(current, list):
            current.append(value)
        elif name == "set-cookie":
            self._headers[name] = [current, value]
        else:
            self._headers[name] = f"{current}, {value}"

    def set(self, key: str, value: Any) -> None:
        """Store a value for this request (e.g. the user a middleware authenticated)."""
        if self._vars is None:
            self._vars = {}
        self._vars[key] = value

    def get(self, key: str) -> Any:
        return None if self._vars is None else self._vars.get(key)

    def _respond(
        self, payload: bytes, status: int, headers: Mapping[str, str] | None, content_type: str | None
    ) -> TypedResponse:
        res = TypedResponse(payload, status)
        merged = res.headers
        if content_type is not None:
            merged["content-type"] = content_type
        if self._headers:
            merged.update(Headers(self._headers))
            res._from_context = Headers(self._headers)
        if headers:
            merged.update(headers)
        return res

    def _complete(self, res: Response) -> Response:
        """``res`` with the headers set on this context that it does not have yet. Those it was given
        before are left as they are now: a middleware may have changed or removed them."""
        given = getattr(res, "_from_context", None) or {}
        current = self._headers or {}
        if given == current:
            return res
        res = own_copy(res)  # it may be a constant of the app
        for name in {**given, **current}:
            before, now = given.get(name), current.get(name)
            if before == now or res.headers.get(name) != before:  # nothing new, or the response has its own
                continue
            if now is None:
                del res.headers[name]
            else:
                res.headers[name] = list(now) if isinstance(now, list) else now
        res._from_context = Headers(current)
        return res
