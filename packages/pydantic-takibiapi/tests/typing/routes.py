# pyright: reportUnnecessaryTypeIgnoreComment=true
"""Static types of routes and handlers (checked by pyright; see typing_test.py)."""

from typing import Any, TypedDict, reveal_type

from pydantic import Field

from pydantic_takibiapi import Context, Model, TakibiAPI, createRoute


class TodoParams(Model):
    todoId: int = Field(ge=1)


class NewTodo(Model):
    title: str = Field(min_length=1)


class Todo(Model):
    id: int
    title: str


class Problem(Model):
    detail: str


class putTodoRoute(
    createRoute(
        {
            "method": "put",
            "path": "/todos/{todoId}",
            "request": {
                "params": TodoParams,
                "body": {"required": True, "content": {"application/json": {"schema": NewTodo}}},
            },
            "responses": {
                200: {"description": "ok", "content": {"application/json": {"schema": Todo}}},
                404: {"description": "missing", "content": {"application/json": {"schema": Problem}}},
            },
        }
    )
):
    pass


def putTodoRouteHandler(c: Context[putTodoRoute]):
    reveal_type(c.req.valid("param"), expected_text="TodoParams")
    reveal_type(c.req.valid("param").todoId, expected_text="int")
    reveal_type(c.req.valid("json").title, expected_text="str")
    c.json(Problem(detail="x"), 404)
    c.json({"id": 1, "title": "x"})  # a dict: its keys and values are checked at run time
    c.json({"id": 1, "title": "x"}, 500)  # pyright: ignore[reportArgumentType]  # its status here
    c.json(TodoParams(todoId=1))  # pyright: ignore[reportArgumentType]  # not a declared body
    params = c.req.valid("param")
    body = c.req.valid("json")
    return c.json(Todo(id=params.todoId, title=body.title))


class getOtherRoute(createRoute({"method": "get", "path": "/other", "responses": {200: {"description": "ok"}}})):
    pass


def getOtherRouteHandler(c: Context[getOtherRoute]):
    return c.text("x")


class listTodosRoute(
    createRoute(
        {
            "method": "get",
            "path": "/todos",
            "responses": {200: {"description": "ok", "content": {"application/json": {"schema": list[Todo]}}}},
        }
    )
):
    pass


class TodoRow(TypedDict):
    id: int
    title: str


def listTodosRouteHandler(c: Context[listTodosRoute]):
    return c.json([Todo(id=1, title="x")])


def dicts(c: Context[listTodosRoute], rows: list[dict[str, Any]], typed: list[TodoRow]):
    c.json([{"id": 1, "title": "x"}])
    c.json(rows)
    c.json(typed)
    c.json([1])  # pyright: ignore[reportArgumentType]  # not dicts
    c.json("x")  # pyright: ignore[reportArgumentType]
    c.json([{"id": 1, "title": "x"}], 201)  # pyright: ignore[reportArgumentType]  # 201 is not declared


app = TakibiAPI()
app.openapi(putTodoRoute, putTodoRouteHandler)
app.openapi(listTodosRoute, listTodosRouteHandler)
app.openapi(putTodoRoute, getOtherRouteHandler)  # pyright: ignore[reportArgumentType]  # another route's handler
