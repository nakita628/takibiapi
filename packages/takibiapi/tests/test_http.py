"""What HTTP and the JSON, cookie and OpenAPI standards ask of requests and responses."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, Required, TypedDict

import pytest

from takibiapi import Context, Response, TakibiAPI, createRoute, problem, schema
from takibiapi.app import Next
from takibiapi.cookie import getCookie, getSignedCookie, setCookie


@pytest.fixture(autouse=True, params=["rust", "python"])
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "rust" and schema._core is None:
        pytest.skip("the Rust engine (takibiapi._core) is not built")
    if request.param == "python":
        monkeypatch.setattr(schema, "_core", None)
    return request.param


def app_for(handler: Any, method: str = "GET", path: str = "/x", **request: Any) -> TakibiAPI:
    """An app with one route, ``handler``, whose ``request`` config is given."""

    class route(createRoute({"method": "get", "path": "/x", "responses": {200: {"description": "ok"}}})):
        pass

    route.method, route.path = method.lower(), path
    route.config = {**route.config, "method": route.method, "path": path, "request": request}

    def registered(c: Context[Any]) -> Any:
        return handler(c)

    async def registered_async(c: Context[Any]) -> Any:
        return await handler(c)

    fn: Any = registered_async if asyncio.iscoroutinefunction(handler) else registered
    fn.__annotations__ = {"c": Context[route]}
    return TakibiAPI().openapi(route, fn)


def run(app: TakibiAPI, path: str = "/x", **kwargs: Any) -> Response:
    return asyncio.run(app.request(path, **kwargs))


def serve(
    app: TakibiAPI, method: str = "GET", headers: Any = (), messages: Any = None
) -> tuple[int, list[Any], bytes] | None:
    """What the app sends to an ASGI server; ``None`` for nothing."""
    incoming = iter(messages or [{"type": "http.request", "body": b"", "more_body": False}])
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return next(incoming)

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": "/x", "query_string": b"", "headers": list(headers)}
    asyncio.run(app(scope, receive, send))
    return (sent[0]["status"], sent[0]["headers"], sent[1]["body"]) if sent else None


# -- TypedDict (#29) ----------------------------------------------------------------------------- #
class TodoId(TypedDict):
    id: int


class PatchTodo(TodoId, total=False):
    title: str


class TodoOptions(TypedDict, total=False):
    note: str
    kept: Required[str]


class NewTodo(TodoOptions):
    title: str


class Search(TypedDict):
    q: Annotated[NotRequired[str], {"example": "milk"}]
    r: NotRequired[Annotated[str, {"example": "tea"}]]


@pytest.mark.parametrize(
    ("tp", "required"), [(PatchTodo, ["id"]), (NewTodo, ["kept", "title"]), (Search, None), (TodoId, ["id"])]
)
def test_a_key_is_required_by_the_class_that_declares_it(tp: Any, required: list[str] | None) -> None:
    builder = schema.SchemaBuilder()
    builder.of(tp)
    assert builder.components[tp.__name__].get("required") == required
    if required is None:
        assert schema.Codec(tp).decode_json(b"{}") == {}
        return
    with pytest.raises(schema.ValidationError) as failure:
        schema.Codec(tp).decode_json(b"{}")
    assert [i["path"] for i in failure.value.issues] == [[name] for name in required]


def test_keywords_count_on_either_side_of_not_required() -> None:
    builder = schema.SchemaBuilder()
    builder.of(Search)
    examples = [p["example"] for p in builder.components["Search"]["properties"].values()]
    assert examples == ["milk", "tea"]


# -- request headers and cookies (#30) --------------------------------------------------------------- #
class Cookies(TypedDict, total=False):
    name: str


@pytest.mark.parametrize(
    ("sent", "value"),
    [("name=%E5%B1%B1%E7%94%B0", "山田"), ("name=first; name=second", "first"), ('name="q"', "q"), ("a=1", None)],
)
def test_the_three_ways_to_read_a_cookie_agree(sent: str, value: str | None) -> None:
    def handler(c: Context[Any]) -> Response:
        return c.json([c.req.valid("cookie").get("name"), c.req.cookie("name"), c.req.cookie().get("name")])

    assert run(app_for(handler, cookies=Cookies), headers={"cookie": sent}).json() == [value] * 3


def test_a_header_sent_several_times_has_every_value() -> None:
    def handler(c: Context[Any]) -> Response:
        return c.json([getCookie(c), c.req.header("x-forwarded-for")])

    headers = [(b"cookie", b"session=abc"), (b"X-Forwarded-For", b"a"), (b"cookie", b"theme=dark")]
    sent = serve(app_for(handler), headers=[*headers, (b"x-forwarded-for", b"b")])
    assert sent is not None
    assert Response(sent[2]).json() == [{"session": "abc", "theme": "dark"}, "a, b"]


# -- headers set on the context (#31), and their case (#41) ------------------------------------------- #
async def requestId(c: Context[Any], next: Next) -> Response:
    c.header("X-Request-Id", "42")
    setCookie(c, "seen", "1")
    return await next()


def fail(c: Context[Any]) -> Response:
    raise RuntimeError("no")


def ask_for_login(c: Context[Any]) -> Response:
    setCookie(c, "session", "", {"maxAge": 0})
    return problem(401, "Unauthorized", "Sign in again.", c.req.path)


CONSTANT = Response(b"same", 200, {"X-Request-Id": "own"})


@pytest.mark.parametrize(
    ("app", "request_", "status"),
    [
        (app_for(lambda c: c.text("ok")), {}, 200),
        (app_for(ask_for_login), {}, 401),
        (app_for(ask_for_login), {"path": "/none"}, 404),
        (app_for(ask_for_login), {"method": "POST"}, 405),
        (app_for(ask_for_login, query=TodoId), {}, 422),
        (app_for(fail), {}, 500),
    ],
)
def test_headers_set_on_the_context_are_on_every_answer(app: TakibiAPI, request_: Any, status: int) -> None:
    app._middleware.clear()
    res = run(app.use(requestId), **request_)
    assert (res.status, res.headers["x-request-id"]) == (status, "42")
    cookies = res.headers["set-cookie"]
    assert cookies == (["seen=1; Path=/", "session=; Max-Age=0; Path=/"] if status == 401 else "seen=1; Path=/")


def test_a_header_of_the_response_wins_and_a_constant_stays_as_it_is() -> None:
    app = app_for(lambda c: CONSTANT).use(requestId)
    assert run(app).headers == {"x-request-id": "own", "set-cookie": "seen=1; Path=/"}
    assert CONSTANT.headers == {"x-request-id": "own"}


def test_a_middleware_can_change_what_the_context_set() -> None:
    async def outer(c: Context[Any], next: Next) -> Response:
        res = await next()
        c.header("x-late", "yes")
        return res

    async def inner(c: Context[Any], next: Next) -> Response:
        c.header("x-gone", "1")
        c.header("x-changed", "1")
        res = await next()
        del res.headers["X-Gone"]
        res.headers["X-Changed"] = "2"
        return res

    for handler in (lambda c: c.text("ok"), lambda c: Response(b"ok")):
        res = run(app_for(handler).use(outer).use(inner))
        assert {k: v for k, v in res.headers.items() if k[0] == "x"} == {"x-changed": "2", "x-late": "yes"}


def test_the_case_of_a_response_header_does_not_matter() -> None:
    headers = Response(headers={"Cache-Control": "public", "Set-Cookie": ["a=1"]}).headers
    headers["CACHE-control"] = "no-store"
    headers.update({"X-A": "1"})
    headers |= {"X-B": "2"}
    assert headers == {"cache-control": "no-store", "set-cookie": ["a=1"], "x-a": "1", "x-b": "2"}
    assert ("X-a" in headers, headers.get("X-A"), headers.pop("X-A"), headers.setdefault("X-B", "3")) == (
        True, "1", "1", "2",
    )  # fmt: skip
    del headers["Set-Cookie"]
    assert list(headers.copy()) == ["cache-control", "x-b"]


# -- bodies (#32, #33, #34, #36) ------------------------------------------------------------------------ #
class Options(TypedDict, total=False):
    dryRun: bool


JSON_BODY = {"application/json": {"schema": Options}}


def show_body(c: Context[Any]) -> Response:
    return c.json({"body": c.req.valid("json")})


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize(
    ("content_type", "body", "with_required", "with_optional"),
    [
        (None, b"", 415, None),
        ("application/json", b"", 400, None),
        ("application/json", b"{}", {}, {}),
        ("Application/JSON; charset=utf-8", b"{}", {}, {}),
        ("application/merge-patch+json", b"{}", {}, {}),
        ("application/jsonlines", b"{}", 415, 415),
        ("text/x-not-json", b"{}", 415, 415),
        ("text/plain", b"hi", 415, 415),
        ("image/png", b"hi", None, None),  # declared, and not JSON: the handler reads it
    ],
)
def test_content_types(
    required: bool, content_type: str | None, body: bytes, with_required: Any, with_optional: Any
) -> None:
    content = {**JSON_BODY, "image/*": {}}
    app = app_for(show_body, "POST", body={"required": required, "content": content})
    res = run(app, method="POST", body=body, headers={"content-type": content_type} if content_type else {})
    expected = with_required if required else with_optional
    assert (res.status if isinstance(expected, int) else res.json()["body"]) == expected


def test_text_that_is_not_utf_8_is_replaced() -> None:
    async def handler(c: Context[Any]) -> Response:
        return c.text(await c.req.text())

    assert run(app_for(handler, "POST"), method="POST", body=b"caf\xe9").text() == "caf\ufffd"


def test_malformed_json_is_a_400_in_a_middleware_too() -> None:
    async def read(c: Context[Any], next: Next) -> Response:
        await c.req.json()
        return await next()

    app = app_for(lambda c: c.text("ok"), "POST").use(read)
    assert run(app, method="POST", body=b"{").status == 400


@dataclass
class Range:
    low: float
    high: float = 0

    def __post_init__(self) -> None:
        if self.low > self.high:
            raise ValueError("low is above high")


class Page(TypedDict, total=False):
    n: int
    f: float
    range: Range | str


@pytest.mark.parametrize(
    ("body", "issue"),
    [
        (b'{"low": 1' + b"0" * 400 + b"}", ("low", "invalid_type", "Expected number, received int")),
        (b'{"low": 2, "high": 1}', ("", "invalid_value", "low is above high")),
    ],
)
def test_a_value_that_cannot_be_built_is_an_issue(body: bytes, issue: tuple[str, str, str]) -> None:
    content = {"application/json": {"schema": Range}}
    app = app_for(show_body, "POST", body={"required": True, "content": content})
    res = run(app, method="POST", body=body, headers={"content-type": "application/json"})
    assert res.status == 422
    assert [(e["path"], e["code"], e["message"]) for e in res.json()["errors"]] == [issue]


def test_numbers_that_are_too_long_are_an_issue_of_the_parameter() -> None:
    app = app_for(lambda c: c.text("ok"), query=Page)
    for query in ("n=" + "1" * 5000, "f=" + "1" * 400, "f=1e999"):
        res = run(app, f"/x?{query}")
        assert (res.status, res.json()["errors"][0]["code"]) == (422, "invalid_type")


def test_a_dataclass_that_refuses_the_values_is_one_member_of_a_union() -> None:
    with pytest.raises(schema.ValidationError, match="any of the allowed types"):
        schema.Codec(Range | int).decode({"low": 2, "high": 1})


def test_a_signature_outside_ascii_is_a_wrong_one() -> None:
    app = app_for(lambda c: c.json(getSignedCookie(c, "secret", "a")))
    assert run(app, headers={"cookie": "a=1." + "%C3%A9" * 43 + "%3D"}).json() is False


def test_nothing_is_done_with_a_part_of_a_body(caplog: pytest.LogCaptureFixture) -> None:
    saved: list[str] = []

    async def handler(c: Context[Any]) -> Response:
        saved.append(await c.req.text())
        return c.text("saved")

    seen: list[int] = []

    async def log(c: Context[Any], next: Next) -> Response:
        res = await next()
        seen.append(res.status)
        return res

    app = app_for(handler, "POST").use(log).onError(lambda c: c.text("error", 500))
    part = {"type": "http.request", "body": b"half of the te", "more_body": True}
    with caplog.at_level(logging.WARNING):
        assert serve(app, "POST", messages=[part, {"type": "http.disconnect"}]) is None
    assert (saved, seen, caplog.records) == ([], [499], [])


# -- responses (#35) ---------------------------------------------------------------------------------------- #
@dataclass
class Ratio:
    ratio: float


def test_nan_is_null() -> None:
    nan, inf = float("nan"), float("inf")
    for value in ({"ratio": nan}, Ratio(inf), {"ratio": -inf}):
        assert schema.dumps(value) == b'{"ratio":null}'
    assert (
        schema.dumps({1: [nan, 1.5, "\ud800"], nan: Ratio(nan)}) == b'{"1":[null,1.5,"\\ud800"],"NaN":{"ratio":null}}'
    )
    loop: list[Any] = [nan]
    loop.append(loop)
    with pytest.raises((ValueError, RecursionError)):
        schema.dumps(loop)


@pytest.mark.parametrize(
    ("method", "response", "length", "body"),
    [
        ("GET", Response(b"abc"), b"3", b"abc"),
        ("GET", Response(b"abc", 200, {"Content-Length": "99"}), b"3", b"abc"),
        ("HEAD", Response(b"abc"), b"3", b""),
        ("HEAD", Response(b"", 200, {"content-length": "99"}), b"99", b""),
        ("GET", Response(b"", 204), None, b""),
        ("GET", Response(b"", 204, {"content-length": "0"}), None, b""),
        ("GET", Response(b"", 304), None, b""),
        ("GET", Response(b"", 304, {"content-length": "99"}), b"99", b""),
    ],
)
def test_content_length(method: str, response: Response, length: bytes | None, body: bytes) -> None:
    sent = serve(app_for(lambda c: response), method)
    assert sent is not None
    assert [v for k, v in sent[1] if k == b"content-length"] == ([] if length is None else [length])
    assert sent[2] == body


# -- middleware (#37) ------------------------------------------------------------------------------------------- #
def test_a_middleware_may_leave_out_the_return() -> None:
    async def timing(c: Context[Any], next: Next) -> None:
        res = await next()
        res.headers["x-time"] = "1"

    res = run(app_for(lambda c: c.text("ok")).use(timing).use(timing))
    assert (res.text(), res.headers["x-time"]) == ("ok", "1")


def test_a_header_that_cannot_be_sent_does_not_take_the_others_with_it() -> None:
    def handler(c: Context[Any]) -> Response:
        c.header("x-bad", "検索")
        return c.text("ok")

    res = run(app_for(handler).use(requestId))
    assert (res.status, res.headers.get("x-bad"), res.headers["x-request-id"]) == (500, None, "42")


async def neither(c: Context[Any], next: Next) -> None:
    pass


async def a_dict(c: Context[Any], next: Next) -> Any:
    return {}


@pytest.mark.parametrize(
    ("app", "message"),
    [
        (app_for(lambda c: c.text("ok")).use(neither), "middleware neither returned NoneType, not a Response"),
        (app_for(lambda c: c.text("ok")).use(a_dict), "middleware a_dict returned dict, not a Response"),
        (app_for(lambda c: c.body(b"", 302, {"Location": "/検索"})), "'location' has characters outside Latin-1"),
        (app_for(lambda c: Response(headers={"x-a": "1\r\nx-b: 2"})), "'x-a' has a line break"),
        (app_for(lambda c: Response(headers={"x-a": 1})), "'x-a' is int, not a str"),  # type: ignore[dict-item]
    ],
)
def test_mistakes_reach_on_error(app: TakibiAPI, message: str) -> None:
    res = run(app)
    assert (res.status, res.json()["title"]) == (500, "Internal Server Error")
    app._on_error_fallbacks.clear()
    assert message in run(app.onError(lambda c: c.text(str(c.error), 503))).text()
    app._on_error_fallbacks.clear()
    app.onError(lambda c: c.text("", 503, {"x-bad": "検索"}))
    assert run(app).json()["title"] == "Internal Server Error"


# -- the document (#38, #39) and the path (#39, #40) ------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("openapi31", "schema_"),
    [
        (True, {"type": ["string", "null"], "enum": ["open", "done", None]}),
        (False, {"type": "string", "enum": ["open", "done", None], "nullable": True}),
    ],
)
def test_an_enum_that_may_be_null_says_so(openapi31: bool, schema_: dict[str, Any]) -> None:
    for tp in (Literal["open", "done"] | None, Literal["open", "done", None]):  # noqa: PYI061
        assert schema.SchemaBuilder(openapi31).of(tp) == schema_
    mixed = schema.SchemaBuilder(openapi31).of(Literal["a", 1] | None)
    assert mixed == ({"enum": ["a", 1, None]} if openapi31 else {"enum": ["a", 1, None], "nullable": True})


@pytest.mark.parametrize("path", ["/api/*", "*", "/orgs/:orgId", "/files/{name}.json", "/todos/{id:[0-9]+}", "/{}"])
def test_what_the_router_does_not_know_is_refused(path: str) -> None:
    async def mw(c: Context[Any], next: Next) -> Response:
        return await next()

    app = TakibiAPI()
    for register in (
        lambda: app.use(mw, prefix=path),
        lambda: app.route(path, TakibiAPI()),
        lambda: app.notFound(lambda c: None, prefix=path),
        lambda: app.doc(path, {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}}),
        lambda: app_for(lambda c: c.text("ok"), path=path),
    ):
        with pytest.raises(ValueError, match=r"a prefix covers|no wildcards|a whole segment"):
            register()


def test_the_message_has_the_form_to_write() -> None:
    with pytest.raises(ValueError, match="every path under it: '/api'"):
        TakibiAPI().route("/api/*", TakibiAPI())
    with pytest.raises(ValueError, match=r"a whole segment, '\{orgId\}', not ':orgId'"):
        TakibiAPI().route("/orgs/:orgId", TakibiAPI())


def test_a_path_without_a_leading_slash_is_documented_with_one() -> None:
    app = app_for(lambda c: c.text("ok"), path="todos")
    document = app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})
    assert list(document["paths"]) == ["/todos"]


def test_app_request_decodes_the_path_as_servers_do() -> None:
    app = app_for(lambda c: c.text(c.req.param("tag")), path="/tags/{tag}")
    assert [run(app, f"/tags/{t}").text() for t in ("a%20b", "%E6%9C%A8", "a b")] == ["a b", "木", "a b"]


# -- many errors ------------------------------------------------------------------------------------------------- #
class Items(TypedDict, total=False):
    items: list[int]
    options: list[TodoId]
    unions: list[int | bool | None]
    by_key: dict[str, list[int]]


@pytest.mark.parametrize(
    ("body", "path"),
    [
        (b'{"items": [' + b",".join([b'"x"'] * 5000) + b"]}", "items.99"),
        (b'{"options": [' + b",".join([b'{"id": "x"}'] * 5000) + b"]}", "options.99.id"),
        # The issues inside the members of a union are not listed, and do not count.
        (b'{"unions": [' + b",".join([b"true"] * 5000 + [b'"x"'] * 5000) + b"]}", "unions.5099"),
        (
            b'{"by_key": {"' + b"k" * 100_000 + b'": [' + b",".join([b'"x"'] * 5000) + b"]}}",
            "by_key." + "k" * 993 + "…",
        ),
    ],
)
def test_the_first_hundred_errors_are_listed(body: bytes, path: str) -> None:
    app = app_for(show_body, "POST", body={"required": True, "content": {"application/json": {"schema": Items}}})
    res = run(app, method="POST", body=body, headers={"content-type": "application/json"})
    problem_ = res.json()
    assert (res.status, len(problem_["errors"]), problem_["errors"][-1]["path"]) == (422, 100, path)
    assert problem_["detail"] == "The request body is invalid. Only the first 100 errors are listed."
    assert len(res.body) < 150_000


def test_a_hundred_errors_are_all_of_them() -> None:
    app = app_for(show_body, "POST", body={"required": True, "content": {"application/json": {"schema": Items}}})
    problem_ = run(app, method="POST", json={"items": ["x"] * 100}).json()
    assert (len(problem_["errors"]), problem_["detail"]) == (100, "The request body is invalid.")
