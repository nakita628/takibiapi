from __future__ import annotations

import asyncio
import builtins
import sys
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal, NotRequired, TypedDict

import pytest

from takibiapi import Context, Response, TakibiAPI, ValidationProblem, ValidationResult, createRoute, schema
from takibiapi.app import FallbackNext, Next


@dataclass
class Todo:
    id: int
    title: Annotated[str, {"minLength": 1, "example": "Buy milk"}]
    completed: bool = False


@dataclass
class NewTodo:
    title: Annotated[str, {"minLength": 1}]  # documentation: not checked
    tags: list[str] | None = None


class TodoIdParams(TypedDict):
    todoId: Annotated[int, {"minimum": 1, "description": "The todo's id"}]


class ListQuery(TypedDict):
    limit: NotRequired[int]
    status: NotRequired[Literal["open", "done"]]
    tag: NotRequired[list[str]]


AuthHeaders = TypedDict("AuthHeaders", {"x-api-key": str})


class NotFound(TypedDict):
    message: str


class getTodoRoute(
    createRoute(
        {
            "method": "get",
            "path": "/todos/{todoId}",
            "request": {"params": TodoIdParams},
            "responses": {
                200: {"description": "The todo", "content": {"application/json": {"schema": Todo}}},
                404: {"description": "Not found", "content": {"application/json": {"schema": NotFound}}},
            },
        }
    )
):
    """Get one todo."""


class listTodosRoute(
    createRoute(
        {
            "method": "get",
            "path": "/todos",
            "request": {"query": ListQuery},
            "responses": {200: {"description": "Todos", "content": {"application/json": {"schema": list[Todo]}}}},
        }
    )
):
    pass


class postTodosRoute(
    createRoute(
        {
            "method": "post",
            "path": "/todos",
            "request": {
                "headers": AuthHeaders,
                "body": {"content": {"application/json": {"schema": NewTodo}}, "required": True},
            },
            "responses": {201: {"description": "Created", "content": {"application/json": {"schema": Todo}}}},
        }
    )
):
    pass


class deleteTodoRoute(
    createRoute(
        {
            "method": "delete",
            "path": "/todos/{todoId}",
            "request": {"params": TodoIdParams},
            "responses": {204: {"description": "Deleted"}},
        }
    )
):
    pass


class getFailRoute(
    createRoute({"method": "get", "path": "/fail", "responses": {200: {"description": ""}}, "hide": True})
):
    pass


TODOS = {1: Todo(1, "Buy milk")}


# Every test runs on both engines: Rust (takibiapi._core) and the pure-Python reference.
@pytest.fixture(autouse=True, params=["rust", "python"])
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "rust" and schema._core is None:
        pytest.skip("the Rust engine (takibiapi._core) is not built")
    if request.param == "python":
        monkeypatch.setattr(schema, "_core", None)
    return request.param


def getTodoRouteHandler(c: Context[getTodoRoute]):
    params = c.req.valid("param")  # todoId: an int, checked and converted from the path text
    assert isinstance(params["todoId"], int)
    todo = TODOS.get(params["todoId"])
    if todo is None:
        return c.json({"message": f"no todo {params['todoId']}"}, 404)
    return c.json(todo)


async def listTodosRouteHandler(c: Context[listTodosRoute]):
    q = c.req.valid("query")
    return c.json([Todo(1, f"{q.get('status')} {q.get('tag')} {q.get('limit')!r}")])


async def postTodosRouteHandler(c: Context[postTodosRoute]):
    body = c.req.valid("json")  # a NewTodo instance
    assert isinstance(body, NewTodo)
    c.header("location", "/todos/2")
    return c.json(Todo(2, body.title), 201)


def deleteTodoRouteHandler(c: Context[deleteTodoRoute]):
    return c.body(status=204)


def getFailRouteHandler(c: Context[getFailRoute]):
    raise RuntimeError("boom")


def make_app() -> TakibiAPI:
    app = TakibiAPI()
    app.openapi(getTodoRoute, getTodoRouteHandler)
    app.openapi(listTodosRoute, listTodosRouteHandler)
    app.openapi(postTodosRoute, postTodosRouteHandler)
    app.openapi(deleteTodoRoute, deleteTodoRouteHandler)
    app.openapi(getFailRoute, getFailRouteHandler)
    app.doc("/doc", {"openapi": "3.0.0", "info": {"title": "Todo API", "version": "1.0.0"}})
    return app


def run(app: TakibiAPI, path: str, **kwargs: Any):
    return asyncio.run(app.request(path, **kwargs))


HEADERS = {"x-api-key": "k"}


def test_path_params_are_checked_and_converted() -> None:
    app = make_app()
    res = run(app, "/todos/1")
    assert (res.status, res.json()) == (200, {"id": 1, "title": "Buy milk", "completed": False})
    assert res.headers["content-type"] == "application/json"
    assert run(app, "/todos/9").status == 404
    bad = run(app, "/todos/abc")
    assert (bad.status, bad.headers["content-type"]) == (422, "application/problem+json")
    assert bad.json() == {
        "type": "/problems/validation-error",
        "title": "Unprocessable Content",
        "status": 422,
        "detail": "Invalid path parameters.",
        "instance": "/todos/abc",
        "errors": [
            {"in": "path", "path": "todoId", "code": "invalid_type", "message": "Expected integer, received str"}
        ],
    }


def test_constraints_are_not_checked() -> None:
    app = make_app()
    assert run(app, "/todos/0").status == 404  # minimum: 1 is documentation: 0 is an int
    assert run(app, "/todos", method="POST", json={"title": ""}, headers=HEADERS).status == 201  # minLength too


def test_query() -> None:
    app = make_app()
    res = run(app, "/todos?status=done&tag=a&tag=b&limit=5&other=x")
    assert res.json()[0]["title"] == "done ['a', 'b'] 5"
    assert run(app, "/todos").json()[0]["title"] == "None None None"
    bad = run(app, "/todos?status=nope&limit=x")
    assert [(e["path"], e["code"]) for e in bad.json()["errors"]] == [
        ("limit", "invalid_type"),
        ("status", "invalid_value"),
    ]


def test_json_body() -> None:
    app = make_app()
    res = run(app, "/todos", method="POST", json={"title": "Walk", "extra": 1}, headers=HEADERS)
    assert (res.status, res.json(), res.headers["location"]) == (
        201,
        {"id": 2, "title": "Walk", "completed": False},
        "/todos/2",
    )
    bad = run(app, "/todos", method="POST", json={"title": 1, "tags": ["a", 2]}, headers=HEADERS)
    assert bad.status == 422
    assert [(e["in"], e["path"], e["code"]) for e in bad.json()["errors"]] == [
        ("body", "title", "invalid_type"),
        ("body", "tags.1", "invalid_type"),
    ]
    assert run(app, "/todos", method="POST", json={}, headers=HEADERS).json()["errors"][0]["code"] == "missing"


def test_headers_are_checked() -> None:
    res = run(make_app(), "/todos", method="POST", json={"title": "Walk"})
    assert res.status == 422
    assert res.json()["errors"] == [{"in": "header", "path": "x-api-key", "code": "missing", "message": "Required"}]


def test_malformed_json_and_wrong_content_type() -> None:
    app = make_app()
    res = run(app, "/todos", method="POST", body="{", headers={**HEADERS, "content-type": "application/json"})
    assert (res.status, res.headers["content-type"]) == (400, "application/problem+json")
    assert run(app, "/todos", method="POST", body="x", headers={**HEADERS, "content-type": "text/plain"}).status == 415


def test_a_body_nested_too_deep_is_malformed() -> None:
    app = make_app()
    for body in ("[" * 100_000, '{"title": "a", "x": ' + "[" * 100_000):
        res = run(app, "/todos", method="POST", body=body, headers={**HEADERS, "content-type": "application/json"})
        assert (res.status, res.headers["content-type"]) == (400, "application/problem+json")


def test_no_content() -> None:
    res = run(make_app(), "/todos/1", method="DELETE")
    assert (res.status, res.body) == (204, b"")


def test_not_found_method_not_allowed_and_errors() -> None:
    app = make_app()
    missing = run(app, "/nope")
    assert (missing.status, missing.json()["title"]) == (404, "Not Found")
    wrong = run(app, "/todos/1", method="PATCH")
    assert (wrong.status, wrong.headers["allow"]) == (405, "DELETE, GET")
    assert run(app, "/fail").status == 500
    app.onError(lambda c: c.text(f"failed: {c.error}", 503))
    assert (run(app, "/fail").status, run(app, "/fail").text()) == (503, "failed: boom")
    app.notFound(lambda c: c.text("custom", 404))
    assert run(app, "/nope").text() == "custom"
    assert run(app, "/todos/1", method="PATCH").status == 405  # a known path still answers 405


def test_error_and_not_found_handlers_compose() -> None:
    """As Hono v5: middleware ``(c, next)`` runs around the later registrations, a handler ``(c)``
    answers, ``prefix`` scopes, and a chain that ends without a response leaves the built-in one."""
    app = make_app()
    seen: list[str] = []

    async def tag(c: Context[Any], next: FallbackNext) -> Response | None:
        res = await next()
        seen.append("none" if res is None else str(res.status))
        if res is not None:
            res.headers["x-handled"] = "yes"
        return res

    app.onError(tag)
    res = run(app, "/fail")
    assert (res.status, "x-handled" in res.headers, seen) == (500, False, ["none"])  # nothing after tag
    app.onError(lambda c: c.text("api failed", 503), prefix="/api")  # not for /fail
    assert run(app, "/fail").status == 500
    app.onError(lambda c: c.text(f"failed: {c.error}", 503))
    res = run(app, "/fail")
    assert (res.status, res.text(), res.headers["x-handled"]) == (503, "failed: boom", "yes")
    app.notFound(tag, lambda c: c.text("not here", 404))
    res = run(app, "/nope")
    assert (res.status, res.text(), res.headers["x-handled"]) == (404, "not here", "yes")
    app.notFound(lambda c: c.text("no such API", 404), prefix="/api")  # later, but a prefix is no priority
    assert run(app, "/api/nope").text() == "not here"
    app.notFound(lambda c: None)  # answers nothing: the next handler is asked
    assert run(app, "/nope").text() == "not here"


def test_mounted_apps_handle_their_own_errors() -> None:
    v1 = TakibiAPI().openapi(getFailRoute, getFailRouteHandler)
    v1.onError(lambda c: c.text(f"v1: {c.error}", 503))
    v1.notFound(lambda c: c.text("v1: not here", 404))
    v2 = TakibiAPI().openapi(getFailRoute, getFailRouteHandler)  # no handler of its own
    app = TakibiAPI().route("/v1", v1).route("/v2", v2)
    app.onError(lambda c: c.text(f"root: {c.error}", 500))
    app.notFound(lambda c: c.text("root: not here", 404))
    assert (run(app, "/v1/fail").status, run(app, "/v1/fail").text()) == (503, "v1: boom")  # the sub-app's comes first
    assert run(app, "/v2/fail").text() == "root: boom"  # else the parent's
    assert run(app, "/v1/nope").text() == "v1: not here"  # notFound too, for its paths
    assert run(app, "/nope").text() == "root: not here"
    outer = TakibiAPI().route("/api", TakibiAPI().route("/v1", v1))
    assert run(outer, "/api/v1/fail").text() == "v1: boom"  # through nested mounts too


def test_a_failing_error_handler_still_answers() -> None:
    app = make_app()

    def broken(c: Context[Any]):
        raise RuntimeError("the handler broke")

    app.onError(broken)
    res = run(app, "/fail")
    assert (res.status, res.json()["title"]) == (500, "Internal Server Error")


def test_head_falls_back_to_get() -> None:
    assert run(make_app(), "/todos/1", method="HEAD").status == 200


def test_middleware() -> None:
    app = make_app()
    calls: list[str] = []

    async def cors(c: Context[Any], next: Next):
        calls.append(c.req.path)
        res = await next()
        res.headers["access-control-allow-origin"] = "*"
        return res

    async def auth(c: Context[Any], next: Next):
        if c.req.header("x-api-key") is None:
            return c.text("unauthorized", 401)
        c.set("user", "alice")
        return await next()

    app.use(cors)
    app.use(auth, prefix="/todos")
    assert run(app, "/todos/1").status == 401
    res = run(app, "/todos/1", headers={"X-Api-Key": "k"})
    assert (res.status, res.headers["access-control-allow-origin"]) == (200, "*")
    assert run(app, "/doc").status == 200  # outside /todos: no auth
    assert calls == ["/todos/1", "/todos/1", "/doc"]


def test_mounted_sub_app() -> None:
    api = TakibiAPI().openapi(getTodoRoute, getTodoRouteHandler)
    app = TakibiAPI().route("/v1", api)
    assert run(app, "/v1/todos/1").status == 200
    assert (
        "/v1/todos/{todoId}"
        in app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})["paths"]
    )


def test_doc_endpoint() -> None:
    doc = run(make_app(), "/doc").json()
    assert doc["openapi"] == "3.0.0"
    assert doc["info"] == {"title": "Todo API", "version": "1.0.0"}
    assert "/fail" not in doc["paths"]  # hide: True
    get = doc["paths"]["/todos/{todoId}"]["get"]
    assert get["description"] == "Get one todo."
    assert get["parameters"] == [
        {
            "name": "todoId",
            "in": "path",
            "required": True,
            "schema": {"type": "integer", "minimum": 1, "description": "The todo's id"},
            "description": "The todo's id",
        }
    ]
    assert set(get["responses"]) == {"200", "404", "422"}  # 422: what takibi answers for wrong types
    post = doc["paths"]["/todos"]["post"]
    assert post["parameters"] == [{"name": "x-api-key", "in": "header", "required": True, "schema": {"type": "string"}}]
    assert post["requestBody"] == {
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/NewTodo"}}},
        "required": True,
    }
    assert set(doc["components"]["schemas"]) == {
        "Todo",
        "NewTodo",
        "NotFound",
        "ValidationProblem",
        "ValidationErrorItem",
    }


def test_openapi_version_is_required() -> None:
    app = make_app()
    with pytest.raises(ValueError, match="openapi"):
        app.doc("/spec", {"info": {"title": "t", "version": "1"}})
    with pytest.raises(ValueError, match="openapi"):
        app.getOpenAPIDocument({"openapi": "2.0", "info": {"title": "t", "version": "1"}})
    with pytest.raises(ValueError, match="info"):
        app.doc("/spec", {"openapi": "3.1.0"})


def test_route_must_be_a_class() -> None:
    value_route = createRoute({"method": "get", "path": "/x", "responses": {200: {"description": ""}}})

    def handler(c: Context[Any]):
        return c.text("x")

    with pytest.raises(TypeError, match="declare the route as a class"):
        TakibiAPI().openapi(value_route, handler)


def test_handler_must_take_its_routes_context() -> None:
    app = TakibiAPI()

    def bare(c: Context):  # type: ignore[type-arg]
        return c.text("x")

    def unannotated(c):  # type: ignore[no-untyped-def]
        return c.text("x")

    def no_args():
        return Response(b"x")

    for handler in (bare, unannotated, no_args, lambda c: c.text("x"), listTodosRouteHandler):
        with pytest.raises(TypeError, match=r"getTodoRouteHandler\(c: Context\[getTodoRoute\]\)|takes no context"):
            app.openapi(getTodoRoute, handler)  # type: ignore[arg-type]


def test_handler_must_return_a_response() -> None:
    app = TakibiAPI()

    def getFailRouteHandler(c: Context[getFailRoute]):
        return {"not": "a response"}

    app.openapi(getFailRoute, getFailRouteHandler)  # pyright: ignore[reportArgumentType]  # the type checker rejects it too
    assert run(app, "/fail").status == 500


def test_asgi() -> None:
    app = make_app()
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "/todos/1", "query_string": b"", "headers": []}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 200
    assert (b"content-type", b"application/json") in sent[0]["headers"]
    assert sent[1]["body"] == b'{"id":1,"title":"Buy milk","completed":false}'


def test_rsgi() -> None:
    class Scope:
        proto = "http"
        method = "POST"
        path = "/todos"
        query_string = ""
        headers: ClassVar = {"Content-Type": "application/json", "x-api-key": "k"}  # RSGI: str pairs

    class Protocol:
        sent: tuple[int, list[tuple[str, str]], bytes] | None = None

        async def __call__(self) -> bytes:
            return b'{"title": "Walk"}'

        def response_bytes(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
            self.sent = (status, headers, body)

    protocol = Protocol()
    asyncio.run(make_app().__rsgi__(Scope(), protocol))
    assert protocol.sent is not None
    status, headers, body = protocol.sent
    assert (status, body) == (201, b'{"id":2,"title":"Walk","completed":false}')
    assert ("location", "/todos/2") in headers


# -- more of the public surface -------------------------------------------------------------- #
@dataclass
class Session:
    session: str
    theme: Literal["light", "dark"] = "light"


@dataclass
class Echo:
    cookie: str
    theme: str
    raw_tags: list[str]
    text: str


class postEchoRoute(
    createRoute(
        {
            "method": "post",
            "path": "/echo",
            "summary": "Echo the request",
            "tags": ["debug"],
            "operationId": "postEcho",
            "deprecated": True,
            "security": [{"Bearer": []}],
            "request": {"cookies": Session},
            "responses": {200: {"description": "The echo", "content": {"application/json": {"schema": Echo}}}},
        }
    )
):
    pass


async def postEchoRouteHandler(c: Context[postEchoRoute]):
    cookies = c.req.valid("cookie")  # Session: checked, theme defaulted
    assert isinstance(cookies, Session)
    return c.json(Echo(c.req.cookie("session") or "", cookies.theme, c.req.queries("tag"), await c.req.text()))


def test_cookies_are_checked() -> None:
    app = TakibiAPI().openapi(postEchoRoute, postEchoRouteHandler)
    res = run(app, "/echo?tag=a&tag=b", method="POST", body="hi", headers={"cookie": "session=s1; theme=dark"})
    assert res.json() == {"cookie": "s1", "theme": "dark", "raw_tags": ["a", "b"], "text": "hi"}
    assert run(app, "/echo", method="POST", headers={"cookie": "session=s1"}).json()["theme"] == "light"
    bad = run(app, "/echo", method="POST", headers={"cookie": "theme=blue"})
    assert bad.status == 422
    assert [(e["in"], e["path"], e["code"]) for e in bad.json()["errors"]] == [
        ("cookie", "session", "missing"),
        ("cookie", "theme", "invalid_value"),
    ]


def test_operation_metadata_and_config_in_the_document() -> None:
    app = TakibiAPI().openapi(postEchoRoute, postEchoRouteHandler)
    config: Any = {
        "openapi": "3.1.0",
        "info": {"title": "t", "version": "1"},
        "servers": [{"url": "https://api.example.com"}],
        "tags": [{"name": "debug"}],
        "security": [{"Bearer": []}],
        "components": {"securitySchemes": {"Bearer": {"type": "http", "scheme": "bearer"}}},
    }
    doc = app.getOpenAPIDocument(config)
    op = doc["paths"]["/echo"]["post"]
    assert {k: op[k] for k in ("summary", "tags", "operationId", "deprecated", "security")} == {
        "summary": "Echo the request",
        "tags": ["debug"],
        "operationId": "postEcho",
        "deprecated": True,
        "security": [{"Bearer": []}],
    }
    assert op["parameters"][0] == {"name": "session", "in": "cookie", "required": True, "schema": {"type": "string"}}
    assert doc["servers"] == [{"url": "https://api.example.com"}]
    assert doc["components"]["securitySchemes"] == {"Bearer": {"type": "http", "scheme": "bearer"}}
    # Merged with the given components; Session's fields are parameters, so it is no schema.
    assert set(doc["components"]["schemas"]) == {"Echo", "ValidationProblem", "ValidationErrorItem"}


def test_the_served_document_follows_new_routes() -> None:
    app = TakibiAPI().openapi(getTodoRoute, getTodoRouteHandler)
    app.doc("/doc", {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})
    assert set(run(app, "/doc").json()["paths"]) == {"/todos/{todoId}"}
    app.openapi(postEchoRoute, postEchoRouteHandler)
    assert set(run(app, "/doc").json()["paths"]) == {"/todos/{todoId}", "/echo"}


def test_mounted_middleware_is_prefixed() -> None:
    seen: list[str] = []

    async def mark(c: Context[Any], next: Next):
        seen.append(c.req.path)
        return await next()

    v1 = TakibiAPI().openapi(getTodoRoute, getTodoRouteHandler)
    v1.use(mark)  # all of v1: /v1/* once mounted
    app = TakibiAPI().route("/v1", v1).openapi(listTodosRoute, listTodosRouteHandler)
    run(app, "/v1/todos/1")
    run(app, "/todos")
    assert seen == ["/v1/todos/1"]


class getBareRoute(createRoute({"method": "get", "path": "bare", "responses": {200: {"description": "ok"}}})):
    pass


def getBareRouteHandler(c: Context[getBareRoute]):
    return c.text("bare")


async def locked(c: Context[Any], next: Next):
    return c.text("locked", 401)


@pytest.mark.parametrize(
    ("prefix", "paths"),
    [
        ("/todos", ["/todos", "/todos/", "/todos/1", "//todos", "//todos/1", "/todos//1", "///todos///1///"]),
        ("/todos/", ["/todos", "//todos/1"]),
        ("todos", ["/todos", "/todos/1", "//todos/1"]),
        ("//todos//{todoId}", ["/todos/1", "//todos//1"]),
        ("/{anything}", ["/todos", "/todos/1", "//echo"]),
        ("/", ["/todos", "//echo", "/", "/nothing/here"]),
    ],
)
def test_a_prefix_covers_every_path_the_router_finds_under_it(prefix: str, paths: list[str]) -> None:
    app = with_routes(TakibiAPI()).use(locked, prefix=prefix)
    assert {path: run(app, path).status for path in paths} == dict.fromkeys(paths, 401)


def test_a_prefix_covers_whole_segments_only() -> None:
    app = with_routes(TakibiAPI())
    for prefix in ("/todo", "/todos/2", "/todos/{todoId}/items", "/todos/1.", "/x/todos", "/{todos"):
        app.use(locked, prefix=prefix)
    assert [run(app, path).status for path in ("/todos", "/todos/1", "/todos/12")] == [200, 200, 404]


@pytest.mark.parametrize("prefix", ["/v1", "v1", "/v1/", "//v1", "/orgs/{orgId}", "orgs/{orgId}/"])
def test_a_mounted_app_keeps_its_middleware_and_handlers(prefix: str) -> None:
    def org(c: Context[Any]) -> str:
        return c.req.param().get("orgId", "")

    at = "/v1" if "v1" in prefix else "/orgs/7"
    v1 = with_routes(TakibiAPI()).use(locked, prefix="/todos").openapi(getFailRoute, getFailRouteHandler)
    v1.onError(lambda c: c.text(f"v1 {org(c)}", 503)).notFound(lambda c: c.text("v1", 404))
    for app in (TakibiAPI().route(prefix, v1), TakibiAPI().route("", TakibiAPI().route(prefix, v1))):
        for path in (f"{at}/todos", f"{at}/todos/1", f"/{at}//todos/1"):
            assert run(app, path).status == 401, path
        for path in (f"{at}/fail", f"/{at}//fail"):
            assert run(app, path).text() == ("v1 7" if "orgs" in prefix else "v1 "), path
        for path in (at, f"{at}/none", f"/{at}//none"):
            assert run(app, path).text() == "v1", path
        for path in ("/", "/none", "/orgs", "/v12/none", "/orgs7/none", f"/x{at}"):
            assert run(app, path).json()["title"] == "Not Found", path
        shown = "/orgs/{orgId}" if "orgs" in prefix else "/v1"
        paths = app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})["paths"]
        assert set(paths) == {f"{shown}/todos", f"{shown}/todos/{{todoId}}", f"{shown}/echo"}


def test_a_route_without_a_leading_slash_is_mounted_under_the_prefix() -> None:
    v1 = TakibiAPI().openapi(getBareRoute, getBareRouteHandler)
    app = TakibiAPI().route("/v1", v1)
    assert (run(v1, "/bare").text(), run(app, "/v1/bare").text(), run(app, "/v1bare").status) == ("bare", "bare", 404)
    assert list(app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})["paths"]) == [
        "/v1/bare"
    ]
    assert run(TakibiAPI().route("/v1", v1.use(locked)), "/v1/bare").status == 401


def test_what_middleware_changes_is_for_one_request() -> None:
    """Headers and responses that an app keeps for every request, as constants or in a cache."""
    headers: dict[str, Any] = {"x-app": "1", "set-cookie": ["a=1"]}
    kept = Response(b"kept", 404, {"x-app": "1"})
    cache: list[Response] = []
    users = iter(["alice", "bob"] * 4)

    async def session(c: Context[Any], next: Next):
        res = await next()
        res.headers["x-user"] = next_user = builtins.next(users)
        res.headers["vary"] = f"{res.headers.get('vary', '')}{next_user}"
        return res

    async def cached(c: Context[Any], next: Next):
        if not cache:
            cache.append(await next())
        return cache[0]

    async def refused(c: Context[Any], next: Next):
        return kept

    def answers(app: TakibiAPI) -> list[dict[str, Any]]:
        return [dict(run(app, "/none").headers) for _ in range(2)]

    for inner in (
        TakibiAPI().use(session).notFound(lambda c: Response(b"none", 404, headers)),
        TakibiAPI().use(session).notFound(lambda c: kept),
        TakibiAPI().use(session).use(refused),
        TakibiAPI().use(session).use(cached).notFound(lambda c: Response(b"none", 404, headers)),
    ):
        first, second = answers(inner)
        assert (first["x-user"], first["vary"], second["x-user"], second["vary"]) == ("alice", "alice", "bob", "bob")
    assert headers == {"x-app": "1", "set-cookie": ["a=1"]}
    assert kept.headers == {"x-app": "1"}

    async def around(c: Context[Any], next: FallbackNext) -> Response | None:
        res = await next()
        assert res is not None
        res.headers["x-user"] = "carol"
        return res

    app = TakibiAPI().notFound(around, lambda c: kept)
    assert run(app, "/none").headers == {"x-app": "1", "x-user": "carol"}
    assert kept.headers == {"x-app": "1"}

    res = Response(b"", 200, headers)  # built from them, and changed by the handler itself
    res.headers["x-user"] = "dave"
    res.headers["set-cookie"].append("b=2")  # type: ignore[union-attr]
    assert headers == {"x-app": "1", "set-cookie": ["a=1"]}


# -- defaultHook ------------------------------------------------------------------------------ #
@dataclass
class ApiError:
    code: str
    fields: dict[str, str]


def api_error(result: ValidationResult, c: Context[Any]):
    fields = {".".join(map(str, issue["path"])): issue["code"] for issue in result.issues}
    return c.json(ApiError(f"invalid_{result.target}", fields), 400)


API_ERROR: Any = {400: {"description": "Invalid request", "content": {"application/json": {"schema": ApiError}}}}
INFO: Any = {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}}


def with_routes(app: TakibiAPI) -> TakibiAPI:
    app.openapi(getTodoRoute, getTodoRouteHandler).openapi(listTodosRoute, listTodosRouteHandler)
    app.openapi(postTodosRoute, postTodosRouteHandler).openapi(postEchoRoute, postEchoRouteHandler)
    return app


def test_default_hook_answers_every_request_part() -> None:
    app = with_routes(TakibiAPI(defaultHook=api_error))
    post: dict[str, Any] = {"method": "POST", "json": {"title": 1, "tags": ["a", 2]}}
    for path, kwargs, code, fields in (
        ("/todos/abc", {}, "invalid_param", {"todoId": "invalid_type"}),
        ("/todos?limit=x&status=nope", {}, "invalid_query", {"limit": "invalid_type", "status": "invalid_value"}),
        ("/todos", post, "invalid_header", {"x-api-key": "missing"}),
        ("/echo", {"method": "POST"}, "invalid_cookie", {"session": "missing"}),
        ("/todos", {**post, "headers": HEADERS}, "invalid_json", {"title": "invalid_type", "tags.1": "invalid_type"}),
    ):
        res = run(app, path, **kwargs)
        assert (res.status, res.headers["content-type"]) == (400, "application/json"), path
        assert res.json() == {"code": code, "fields": fields}
    assert run(app, "/todos/1").status == 200


def test_default_hook_may_leave_the_built_in_response() -> None:
    seen: list[ValidationResult] = []

    async def bodies_only(result: ValidationResult, c: Context[Any]) -> Response | None:
        seen.append(result)
        return c.text("bad body", 400) if result.target == "json" else None

    app = with_routes(TakibiAPI(defaultHook=bodies_only))
    built_in = run(make_app(), "/todos/abc")
    res = run(app, "/todos/abc")
    assert (res.status, res.headers, res.json()) == (422, built_in.headers, built_in.json())
    assert run(app, "/todos", method="POST", json={}, headers=HEADERS).text() == "bad body"
    assert seen == [
        ("param", [{"path": ["todoId"], "code": "invalid_type", "message": "Expected integer, received str"}]),
        ("json", [{"path": ["title"], "code": "missing", "message": "Required"}]),
    ]


def test_default_hook_does_not_answer_a_body_that_cannot_be_read() -> None:
    app = with_routes(TakibiAPI(defaultHook=api_error))  # no issues to report: as without a hook
    for body, content_type, status in (("{", "application/json", 400), ("x", "text/plain", 415)):
        res = run(app, "/todos", method="POST", body=body, headers={**HEADERS, "content-type": content_type})
        assert (res.status, res.headers["content-type"]) == (status, "application/problem+json")


def test_a_failing_default_hook_is_an_error() -> None:
    def broken(result: ValidationResult, c: Context[Any]) -> Response:
        raise RuntimeError("the hook broke")

    app = with_routes(TakibiAPI(defaultHook=broken))
    app.onError(lambda c: c.text(str(c.error), 503))
    assert (run(app, "/todos/abc").status, run(app, "/todos/abc").text()) == (503, "the hook broke")
    not_a_response: Any = lambda result, c: {"not": "a response"}  # noqa: E731
    app = with_routes(TakibiAPI(defaultHook=not_a_response))
    app.onError(lambda c: c.text(str(c.error), 503))
    assert run(app, "/todos/abc").text() == "defaultHook returned dict, not a Response (use c.json(...))"


def test_mounted_apps_keep_their_default_hook() -> None:
    v1 = with_routes(TakibiAPI(defaultHook=lambda result, c: c.text("v1", 400)))
    v2 = with_routes(TakibiAPI())  # no hook of its own
    app = with_routes(TakibiAPI(defaultHook=lambda result, c: c.text("root", 400))).route("/v1", v1).route("/v2", v2)
    assert run(app, "/v1/todos/abc").text() == "v1"
    assert run(app, "/v2/todos/abc").text() == "root"  # else the parent's
    assert run(app, "/todos/abc").text() == "root"
    assert run(v2, "/todos/abc").status == 422  # v2 alone is as it was
    outer = TakibiAPI(defaultHook=lambda result, c: c.text("outer", 400)).route("/api", app)
    assert [run(outer, f"/api{p}/todos/abc").text() for p in ("/v1", "/v2", "")] == ["v1", "root", "root"]


def test_default_hook_responses_are_documented() -> None:
    def statuses(app: TakibiAPI, path: str = "/todos/{todoId}", method: str = "get") -> dict[str, Any]:
        return app.getOpenAPIDocument(INFO)["paths"][path][method]["responses"]

    app = with_routes(TakibiAPI(defaultHook=api_error, defaultHookResponses=API_ERROR))
    app.openapi(getFailRoute, getFailRouteHandler).openapi(deleteTodoRoute, deleteTodoRouteHandler)
    assert list(statuses(app)) == ["400", "200", "404"]  # in place of the built-in 422
    assert statuses(app)["400"] == {
        "description": "Invalid request",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiError"}}},
    }
    components = app.getOpenAPIDocument(INFO)["components"]["schemas"]
    assert "ApiError" in components
    assert "ValidationProblem" not in components
    # Without declared responses the document cannot tell what the hook answers: only what routes declare.
    assert list(statuses(with_routes(TakibiAPI(defaultHook=api_error)))) == ["200", "404"]
    # A hook that answers some parts only declares the built-in response next to its own.
    problem_json = {"application/problem+json": {"schema": ValidationProblem}}
    both = {**API_ERROR, 422: {"description": "Invalid", "content": problem_json}}
    app = with_routes(TakibiAPI(defaultHook=api_error, defaultHookResponses=both))
    assert list(statuses(app)) == ["400", "422", "200", "404"]


def test_a_status_the_route_declares_is_documented_as_declared() -> None:
    class getStrictRoute(
        createRoute(
            {
                "method": "get",
                "path": "/strict/{todoId}",
                "request": {"params": TodoIdParams},
                "responses": {200: {"description": "ok"}, 400: {"description": "Its own"}},
            }
        )
    ):
        pass

    class getOpenRoute(createRoute({"method": "get", "path": "/open", "responses": {200: {"description": "ok"}}})):
        pass

    def strict(c: Context[Any]):
        return c.text("x")

    strict.__annotations__["c"] = Context[getStrictRoute]

    def open_(c: Context[Any]):
        return c.text("x")

    open_.__annotations__["c"] = Context[getOpenRoute]
    sub = TakibiAPI().openapi(getStrictRoute, strict).openapi(getOpenRoute, open_)
    app = TakibiAPI(defaultHook=api_error, defaultHookResponses=API_ERROR).route("/v1", sub)
    paths = app.getOpenAPIDocument(INFO)["paths"]
    assert paths["/v1/strict/{todoId}"]["get"]["responses"] == {
        "200": {"description": "ok"},
        "400": {"description": "Its own"},
    }
    assert list(paths["/v1/open"]["get"]["responses"]) == ["200"]  # nothing to check, nothing to answer
    assert list(sub.getOpenAPIDocument(INFO)["paths"]["/strict/{todoId}"]["get"]["responses"]) == ["422", "200", "400"]


def test_default_hook_responses_need_the_hook() -> None:
    with pytest.raises(TypeError, match="pass the hook too"):
        TakibiAPI(defaultHookResponses=API_ERROR)


def test_a_body_rust_cannot_read_is_read_by_python() -> None:
    # A lone surrogate escape: json.loads keeps it in the str, which Rust strings cannot hold.
    res = run(
        make_app(),
        "/todos",
        method="POST",
        body='{"title": "\\ud800"}',
        headers={**HEADERS, "content-type": "application/json"},
    )
    assert (res.status, res.json()["title"]) == (201, "\ud800")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
