from __future__ import annotations

import asyncio
import datetime as dt
import json
import sys
from typing import Annotated, Any, Literal, NoReturn

import pytest
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, computed_field
from pydantic.alias_generators import to_camel

import takibiapi
from pydantic_takibiapi import (
    Context,
    Model,
    Next,
    ResponseValidationError,
    TakibiAPI,
    ValidationResult,
    createRoute,
)


class Todo(Model):
    id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=20, examples=["Buy milk"])
    completed: bool = False
    due: dt.date | None = None


class NewTodo(Model):
    title: str = Field(min_length=1, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=3)


class TodoIdParams(Model):
    todoId: int = Field(ge=1, description="The todo's id")


class ListQuery(Model):
    limit: int = Field(20, ge=1, le=100)
    status: Literal["open", "done"] | None = None
    tag: list[str] = Field(default_factory=list)


class AuthHeaders(Model):
    api_key: str = Field(alias="x-api-key", min_length=3)


class NotFound(Model):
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


class getBrokenRoute(
    createRoute(
        {
            "method": "get",
            "path": "/broken",
            "responses": {200: {"description": "", "content": {"application/json": {"schema": Todo}}}},
        }
    )
):
    pass


TODOS = {1: Todo(id=1, title="Buy milk")}


def getTodoRouteHandler(c: Context[getTodoRoute]):
    params = c.req.valid("param")
    todo = TODOS.get(params.todoId)
    if todo is None:
        return c.json(NotFound(message="no such todo"), 404)
    return c.json(todo)


def listTodosRouteHandler(c: Context[listTodosRoute]):
    q = c.req.valid("query")
    return c.json(
        [Todo(id=1, title=f"{q.status} {q.limit}"[:20]), *(Todo(id=i + 2, title=t) for i, t in enumerate(q.tag))]
    )


def postTodosRouteHandler(c: Context[postTodosRoute]):
    body = c.req.valid("json")
    headers = c.req.valid("header")
    assert isinstance(body, NewTodo)
    assert headers.api_key == "key"
    return c.json(Todo(id=2, title=body.title), 201)


def getBrokenRouteHandler(c: Context[getBrokenRoute]):
    return c.json({"id": 0, "title": "x"})  # breaks ge=1


def make_app() -> TakibiAPI:
    app = TakibiAPI()
    app.openapi(getTodoRoute, getTodoRouteHandler)
    app.openapi(listTodosRoute, listTodosRouteHandler)
    app.openapi(postTodosRoute, postTodosRouteHandler)
    app.openapi(getBrokenRoute, getBrokenRouteHandler)
    app.doc("/doc", {"openapi": "3.1.0", "info": {"title": "Todo API", "version": "1.0.0"}})
    return app


def run(app: takibiapi.TakibiAPI, path: str, **kwargs: Any):
    return asyncio.run(app.request(path, **kwargs))


def errors(res: takibiapi.Response) -> list[tuple[str, str, str]]:
    assert res.status == 422, res.text()
    return [(e["in"], e["path"], e["code"]) for e in res.json()["errors"]]


HEADERS = {"x-api-key": "key"}


def test_path_params_with_constraints() -> None:
    app = make_app()
    assert run(app, "/todos/1").json() == {"id": 1, "title": "Buy milk", "completed": False, "due": None}
    assert run(app, "/todos/9").status == 404
    assert errors(run(app, "/todos/0")) == [("path", "todoId", "greater_than_equal")]  # ge=1 is checked
    assert errors(run(app, "/todos/x")) == [("path", "todoId", "int_parsing")]


def test_query() -> None:
    app = make_app()
    assert [t["title"] for t in run(app, "/todos?status=done&limit=5&tag=a&tag=b").json()] == ["done 5", "a", "b"]
    assert run(app, "/todos").json()[0]["title"] == "None 20"
    assert errors(run(app, "/todos?limit=0&status=nope")) == [
        ("query", "limit", "greater_than_equal"),
        ("query", "status", "literal_error"),
    ]
    assert run(app, "/todos?utm_source=mail").status == 200  # only the declared keys are taken


def test_json_body_is_strict() -> None:
    app = make_app()
    res = run(app, "/todos", method="POST", json={"title": "Walk"}, headers=HEADERS)
    assert (res.status, res.json()["title"]) == (201, "Walk")
    assert errors(run(app, "/todos", method="POST", json={"title": ""}, headers=HEADERS)) == [
        ("body", "title", "string_too_short")
    ]
    assert errors(run(app, "/todos", method="POST", json={"title": 1}, headers=HEADERS)) == [
        ("body", "title", "string_type")
    ]
    assert errors(run(app, "/todos", method="POST", json={"title": "x", "extra": 1}, headers=HEADERS)) == [
        ("body", "extra", "extra_forbidden")
    ]
    assert errors(run(app, "/todos", method="POST", json={"title": "x", "tags": ["a"] * 4}, headers=HEADERS)) == [
        ("body", "tags", "too_long")
    ]


def test_headers_use_aliases() -> None:
    app = make_app()
    assert errors(run(app, "/todos", method="POST", json={"title": "x"})) == [("header", "x-api-key", "missing")]
    assert errors(run(app, "/todos", method="POST", json={"title": "x"}, headers={"X-Api-Key": "k"})) == [
        ("header", "x-api-key", "string_too_short")
    ]


def test_malformed_and_unsupported_bodies() -> None:
    app = make_app()
    for body in ("{", "[" * 100_000):  # nested too deep to be read
        res = run(app, "/todos", method="POST", body=body, headers={**HEADERS, "content-type": "application/json"})
        assert (res.status, res.headers["content-type"]) == (400, "application/problem+json")
    assert run(app, "/todos", method="POST", body="x", headers={**HEADERS, "content-type": "text/plain"}).status == 415


def test_responses_are_checked() -> None:
    app = make_app()
    assert run(app, "/broken").status == 500
    seen: list[BaseException] = []

    def on_error(c: Context[Any]):
        assert c.error is not None
        seen.append(c.error)
        return c.text("broken", 500)

    app.onError(on_error)
    run(app, "/broken")
    assert isinstance(seen[0], ResponseValidationError)
    assert seen[0].issues[0]["code"] == "greater_than_equal"


def test_document_31_and_30() -> None:
    doc = run(make_app(), "/doc").json()
    get = doc["paths"]["/todos/{todoId}"]["get"]
    assert get["parameters"] == [
        {
            "name": "todoId",
            "in": "path",
            "required": True,
            "schema": {"type": "integer", "minimum": 1, "description": "The todo's id"},
            "description": "The todo's id",
        }
    ]
    assert set(get["responses"]) == {"200", "404", "422"}
    schemas = doc["components"]["schemas"]
    assert {"Todo", "NewTodo", "NotFound", "ValidationProblem", "ValidationErrorItem"} <= set(schemas)
    assert schemas["Todo"]["properties"]["due"] == {
        "anyOf": [{"format": "date", "type": "string"}, {"type": "null"}],
        "default": None,
        "title": "Due",
    }
    assert schemas["Todo"]["additionalProperties"] is False
    headers = doc["paths"]["/todos"]["post"]["parameters"]
    assert headers == [
        {"name": "x-api-key", "in": "header", "required": True, "schema": {"type": "string", "minLength": 3}}
    ]
    query = {p["name"]: p for p in doc["paths"]["/todos"]["get"]["parameters"]}
    assert query["limit"]["required"] is False
    assert query["limit"]["schema"] == {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}

    doc30 = make_app().getOpenAPIDocument({"openapi": "3.0.0", "info": {"title": "t", "version": "1"}})
    todo30 = doc30["components"]["schemas"]["Todo"]
    assert todo30["properties"]["due"] == {
        "format": "date",
        "type": "string",
        "default": None,
        "title": "Due",
        "nullable": True,
    }
    assert todo30["properties"]["title"]["example"] == "Buy milk"


class Loose(BaseModel):  # pydantic's defaults: converts "1" to 1, ignores extra keys
    x: int


class StrictButOpen(BaseModel):
    model_config = ConfigDict(strict=True)
    x: int


class Wrapper(Model):
    inner: list[Loose]


def _route(schema: Any) -> Any:
    class postLooseRoute(
        createRoute(
            {
                "method": "post",
                "path": "/loose",
                "request": {"body": {"content": {"application/json": {"schema": schema}}}},
                "responses": {200: {"description": ""}},
            }
        )
    ):
        pass

    return postLooseRoute


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        (Loose, "Loose is not strict"),
        (StrictButOpen, "StrictButOpen is not strict"),
        (Wrapper, "Loose is not strict"),  # nested models too
        (dict[str, Annotated[Loose, "x"]], "Loose is not strict"),
    ],
)
def test_models_must_be_strict(schema: Any, message: str) -> None:
    route = _route(schema)

    def handler(c: Context[Any]):
        return c.text("x")

    handler.__annotations__["c"] = Context[route]
    with pytest.raises(TypeError, match=message):
        TakibiAPI().openapi(route, handler)


def test_cannot_mount_a_plain_takibi_app() -> None:
    with pytest.raises(TypeError, match="other schemas"):
        TakibiAPI().route("/v1", takibiapi.TakibiAPI())


# -- more of the public surface -------------------------------------------------------------- #
class Session(Model):
    session: str = Field(min_length=2)
    theme: Literal["light", "dark"] = "light"


class Problem(Model):
    title: str
    status: int


class Item(Model):  # reads and writes differently: label only exists in responses
    name: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def label(self) -> str:
        return self.name.upper()


class postItemRoute(
    createRoute(
        {
            "method": "post",
            "path": "/items",
            "request": {
                "cookies": Session,
                "body": {"content": {"application/json": {"schema": Item}}, "required": True},
            },
            "responses": {
                200: {"description": "The item", "content": {"application/json": {"schema": Item}}},
                409: {"description": "Conflict", "content": {"application/problem+json": {"schema": Problem}}},
            },
        }
    )
):
    pass


def postItemRouteHandler(c: Context[postItemRoute]):
    body = c.req.valid("json")
    cookies = c.req.valid("cookie")
    if body.name == "taken":
        return c.json(Problem(title="Conflict", status=409), 409, {"content-type": "application/problem+json"})
    if body.name == "bad-problem":
        return c.json({"title": 1}, 409, {"content-type": "application/problem+json"})
    if body.name == "undeclared":
        return c.json({"anything": True}, 299)  # pyright: ignore[reportArgumentType]  # no schema: not checked
    return c.json(Item(name=f"{body.name}:{cookies.theme}"))


def items_app() -> TakibiAPI:
    return TakibiAPI().openapi(postItemRoute, postItemRouteHandler)


COOKIE = {"cookie": "session=s1; theme=dark"}


def test_cookies_are_checked() -> None:
    app = items_app()
    assert run(app, "/items", method="POST", json={"name": "x"}, headers=COOKIE).json() == {
        "name": "x:dark",
        "label": "X:DARK",
    }
    assert errors(run(app, "/items", method="POST", json={"name": "x"}, headers={"cookie": "session=s"})) == [
        ("cookie", "session", "string_too_short")
    ]
    assert errors(run(app, "/items", method="POST", json={"name": "x"})) == [("cookie", "session", "missing")]
    # Only the declared cookies are taken, so those of other tools pass.
    others = {"cookie": f"_ga=GA1.1; {COOKIE['cookie']}"}
    assert run(app, "/items", method="POST", json={"name": "x"}, headers=others).json()["name"] == "x:dark"


def test_responses_by_status_and_media_type() -> None:
    app = items_app()
    res = run(app, "/items", method="POST", json={"name": "taken"}, headers=COOKIE)
    assert (res.status, res.headers["content-type"], res.json()) == (
        409,
        "application/problem+json",
        {"title": "Conflict", "status": 409},
    )
    assert (
        run(app, "/items", method="POST", json={"name": "bad-problem"}, headers=COOKIE).status == 500
    )  # checked against Problem
    res = run(app, "/items", method="POST", json={"name": "undeclared"}, headers=COOKIE)
    assert (res.status, res.json()) == (299, {"anything": True})  # an undeclared status is written as it is


class Listing(Model):
    items: list[Todo]


class getPlainRoute(
    createRoute(
        {
            "method": "get",
            "path": "/plain/{case}",
            "responses": {
                200: {"description": "The todos", "content": {"application/json": {"schema": list[Todo]}}},
                201: {"description": "Nested", "content": {"application/json": {"schema": Listing}}},
                409: {"description": "Conflict", "content": {"application/problem+json": {"schema": Problem}}},
                "default": {"description": "Error", "content": {"application/json": {"schema": NotFound}}},
            },
        }
    )
):
    pass


def getPlainRouteHandler(c: Context[getPlainRoute]):
    todo = {"id": 1, "title": "Walk", "due": dt.date(2026, 1, 2)}
    match c.req.param("case"):
        case "list":
            return c.json([todo, todo], 200)
        case "nested":
            return c.json({"items": [todo]}, 201)
        case "misspelled":
            return c.json([{**todo, "titel": "Walk"}], 200)
        case "problem":  # without the content type: still checked against 409's schema
            return c.json({"title": "Conflict", "status": 409}, 409)
        case "problem-instance":
            return c.json(Problem(title="Conflict", status=409), 409)
        case "bad-problem":
            return c.json({"title": "Conflict"}, 409)
        case "default":
            return c.json({"message": "down"}, 503)
        case "default-instance":
            return c.json(NotFound(message="down"), 503)
        case _:
            return c.json({"mesage": "down"}, 503)


def test_dicts_are_checked_like_instances() -> None:
    app = TakibiAPI().openapi(getPlainRoute, getPlainRouteHandler)
    todo = {"id": 1, "title": "Walk", "completed": False, "due": "2026-01-02"}
    answers = {
        "list": (200, [todo, todo]),
        "nested": (201, {"items": [todo]}),
        "problem": (409, {"title": "Conflict", "status": 409}),
        "problem-instance": (409, {"title": "Conflict", "status": 409}),
        "default": (503, {"message": "down"}),
        "default-instance": (503, {"message": "down"}),
    }
    for case, expected in answers.items():
        res = run(app, f"/plain/{case}")
        assert (res.status, res.json()) == expected, case
    for case in ("misspelled", "bad-problem", "bad-default"):
        assert run(app, f"/plain/{case}").json()["title"] == "Internal Server Error", case


class ApiError(Model):
    code: str
    fields: dict[str, str]


def api_error(result: ValidationResult, c: Context[Any]):
    if c.req.header("x-broken"):
        return c.json({"code": 1}, 400)  # not the declared ApiError
    fields = {".".join(map(str, issue["path"])): issue["code"] for issue in result.issues}
    return c.json(ApiError(code=f"invalid_{result.target}", fields=fields), 400)


def test_default_hook() -> None:
    def hooked() -> TakibiAPI:
        return TakibiAPI(
            defaultHook=api_error,
            defaultHookResponses={
                400: {"description": "Invalid request", "content": {"application/json": {"schema": ApiError}}}
            },
        )

    app = hooked().openapi(getTodoRoute, getTodoRouteHandler).openapi(postTodosRoute, postTodosRouteHandler)
    app.route("/v1", TakibiAPI().openapi(getTodoRoute, getTodoRouteHandler))  # no hook of its own: this one answers
    for path in ("/todos/0", "/v1/todos/0"):
        res = run(app, path)
        assert (res.status, res.json()) == (400, {"code": "invalid_param", "fields": {"todoId": "greater_than_equal"}})
        assert run(app, path, headers={"x-broken": "1"}).status == 500  # checked against the declared response
    res = run(app, "/todos", method="POST", json={"title": ""}, headers=HEADERS)
    assert (res.status, res.json()) == (400, {"code": "invalid_json", "fields": {"title": "string_too_short"}})
    doc = app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})
    for path in ("/todos/{todoId}", "/v1/todos/{todoId}"):
        responses = doc["paths"][path]["get"]["responses"]
        assert set(responses) == {"200", "400", "404"}
        assert responses["400"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ApiError"}


class getBareRoute(
    createRoute({"method": "get", "path": "/bare", "responses": {418: {"description": "No schema"}}}),
):
    pass


def undeclared(place: str, value: Any) -> takibiapi.Response:
    """``c.json(value, 418)`` where no response is declared for it, so nothing says how to write it."""

    def answer(c: Context[Any]):
        return c.json(value, 418)

    async def middleware(c: Context[Any], next: Next) -> takibiapi.Response:
        return answer(c)

    def bare(c: Context[getBareRoute]):
        return answer(c)

    def broken(c: Context[getTodoRoute]) -> NoReturn:
        raise RuntimeError("broken")

    match place:
        case "notFound":
            return run(TakibiAPI().notFound(answer), "/nope")
        case "middleware":
            return run(TakibiAPI().openapi(getTodoRoute, getTodoRouteHandler).use(middleware), "/todos/1")
        case "onError":
            return run(TakibiAPI().openapi(getTodoRoute, broken).onError(answer), "/todos/1")
        case "defaultHook":
            app = TakibiAPI(defaultHook=lambda result, c: answer(c))
            return run(app.openapi(getTodoRoute, getTodoRouteHandler), "/todos/0")
        case _:
            return run(TakibiAPI().openapi(getBareRoute, bare), "/bare")


@pytest.mark.parametrize("place", ["notFound", "middleware", "onError", "defaultHook", "a status without a schema"])
def test_instances_without_a_declared_response(place: str) -> None:
    todo = TODOS[1]
    declared = run(make_app(), "/todos/1").body
    res = undeclared(place, todo)
    assert (res.status, res.headers["content-type"], res.body) == (418, "application/json", declared)
    wire = json.loads(declared)
    for value, expected in (
        ([todo, {"todo": todo}], [wire, {"todo": wire}]),
        (Listing(items=[todo]), {"items": [wire]}),
        ({"anything": True}, {"anything": True}),  # a dict is written as it is
    ):
        res = undeclared(place, value)
        assert (res.status, res.json()) == (418, expected)


def failure(value: Any) -> Exception:
    """What ``c.json(value)`` raises where no response is declared."""
    seen: list[Any] = []
    app = TakibiAPI().notFound(lambda c: c.json(value, 404)).onError(lambda c: seen.append(c.error))
    assert run(app, "/nope").status == 500
    return seen[0]


def test_what_cannot_be_written_is_named() -> None:
    class Opaque:
        pass

    assert repr(failure({"x": Opaque()})) == "TypeError('Object of type Opaque is not JSON serializable')"
    loose = failure(Loose(x=1))  # as in a declared response, only strict schemas are taken
    assert repr(loose) == "TypeError('Object of type Loose is not JSON serializable')"
    assert "Loose is not strict" in str(loose.__cause__)


def test_instances_as_a_request_body() -> None:
    res = run(make_app(), "/todos", method="POST", json=NewTodo(title="Walk"), headers=HEADERS)
    assert (res.status, res.json()["title"]) == (201, "Walk")


def test_input_and_output_schemas() -> None:
    doc = items_app().getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})
    op = doc["paths"]["/items"]["post"]
    assert op["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Item-Input"}
    assert op["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Item-Output"
    }
    assert op["responses"]["409"]["content"]["application/problem+json"]["schema"] == {
        "$ref": "#/components/schemas/Problem"
    }
    schemas = doc["components"]["schemas"]
    assert "label" not in schemas["Item-Input"]["properties"]
    assert schemas["Item-Output"]["properties"]["label"]["readOnly"] is True
    assert op["parameters"] == [
        {"name": "session", "in": "cookie", "required": True, "schema": {"type": "string", "minLength": 2}},
        {
            "name": "theme",
            "in": "cookie",
            "required": False,
            "schema": {"type": "string", "enum": ["light", "dark"], "default": "light"},
        },
    ]


class Message(Model):
    from_: str = Field(alias="from")


class Thread(Model):
    model_config = ConfigDict(alias_generator=to_camel)

    last_message: Message
    reply_count: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_new(self) -> bool:
        return self.reply_count == 0


class postThreadRoute(
    createRoute(
        {
            "method": "post",
            "path": "/threads",
            "request": {"body": {"content": {"application/json": {"schema": Message}}, "required": True}},
            "responses": {201: {"description": "Created", "content": {"application/json": {"schema": Thread}}}},
        }
    )
):
    pass


def test_responses_have_the_names_in_the_document() -> None:
    def thread(message: Message) -> Thread:
        return Thread.model_validate({"lastMessage": message, "replyCount": 0})

    def handler(c: Context[postThreadRoute]):
        message = c.req.valid("json")
        if message.from_ == "dict":
            return c.json({"lastMessage": {"from": message.from_}, "replyCount": 0}, 201)
        return c.json(thread(message), 201)

    message = Message.model_validate({"from": "takibi"})
    app = TakibiAPI().openapi(postThreadRoute, handler).notFound(lambda c: c.json(thread(message), 404))
    wire = {"lastMessage": {"from": "takibi"}, "replyCount": 0, "isNew": True}
    for path, body, expected in (
        ("/threads", {"from": "takibi"}, (201, wire)),
        ("/threads", {"from": "dict"}, (201, {**wire, "lastMessage": {"from": "dict"}})),
        ("/threads", message, (201, wire)),  # an instance is sent as the document has it too
        ("/nope", {}, (404, wire)),  # no declared response
    ):
        res = run(app, path, method="POST", json=body)
        assert (res.status, res.json()) == expected
    schemas = app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})["components"][
        "schemas"
    ]
    assert set(schemas["Thread"]["properties"]) == set(wire)
    assert set(schemas["Message"]["properties"]) == {"from"}


class PageParams(Model):
    page_size: int = Field(validation_alias="pageSize")
    sort_by: str = Field("id", validation_alias=AliasChoices("sortBy", "sort"))


class PageId(Model):
    page_id: int = Field(validation_alias="pageId")


class PageIdByName(Model):  # the alias is for responses only
    model_config = ConfigDict(validate_by_alias=False, validate_by_name=True)

    page_id: int = Field(alias="pageId")


class OnlyAliasPath(Model):
    page_id: int = Field(validation_alias=AliasPath("ids", 0))


def parameters_app(path: str, part: str, schema: Any, answer: Any) -> TakibiAPI:
    request: Any = {part: schema}

    class getPageRoute(
        createRoute(
            {"method": "get", "path": path, "request": request, "responses": {200: {"description": "The page"}}}
        )
    ):
        pass

    def handler(c: Context[Any]):
        return c.text(answer(c.req))

    handler.__annotations__["c"] = Context[getPageRoute]
    return TakibiAPI().openapi(getPageRoute, handler)


def documented_parameters(app: TakibiAPI, path: str) -> list[str]:
    doc = app.getOpenAPIDocument({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}})
    return [p["name"] for p in doc["paths"][path]["get"]["parameters"]]


@pytest.mark.parametrize(("part", "target"), [("query", "query"), ("headers", "header"), ("cookies", "cookie")])
def test_parameters_have_the_names_pydantic_reads(part: str, target: Any) -> None:
    def answer(req: Any) -> str:
        page = req.valid(target)
        return f"{page.page_size} {page.sort_by}"

    def send(**names: str) -> takibiapi.Response:
        if part == "query":
            return run(app, "/pages?" + "&".join(f"{k}={v}" for k, v in names.items()))
        return run(app, "/pages", headers=names if part == "headers" else cookie(names))

    def cookie(names: dict[str, str]) -> dict[str, str]:
        return {"cookie": "; ".join(f"{k}={v}" for k, v in names.items())}

    app = parameters_app("/pages", part, PageParams, answer)
    assert documented_parameters(app, "/pages") == ["pageSize", "sortBy"]
    assert send(pageSize="5").text() == "5 id"
    assert send(pageSize="5", sortBy="name").text() == "5 name"
    assert send(pageSize="5", sort="name").text() == "5 name"  # the other choice
    assert send(pageSize="5", sort="date", sortBy="name").text() == "5 name"  # both: the first choice
    assert errors(send(sortBy="name")) == [(target, "pageSize", "missing")]


@pytest.mark.parametrize(("schema", "name"), [(PageId, "pageId"), (PageIdByName, "page_id")])
def test_path_parameters_have_the_names_in_the_path(schema: Any, name: str) -> None:
    path = f"/pages/{{{name}}}"
    app = parameters_app(path, "params", schema, lambda req: str(req.valid("param").page_id))
    assert documented_parameters(app, path) == [name]
    assert run(app, "/pages/7").text() == "7"


def test_a_parameter_needs_a_name() -> None:
    with pytest.raises(TypeError, match=r"OnlyAliasPath\.page_id .*AliasPath"):
        parameters_app("/pages", "query", OnlyAliasPath, str)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
