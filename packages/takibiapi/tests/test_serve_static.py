"""``takibiapi.serve_static``: the files under a root, and nothing else. Request paths are written here
as servers pass them on: percent-decoded, so ``/..%2fx`` arrives as ``/../x``."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import pytest

from takibiapi import Context, Response, TakibiAPI, createRoute, problem
from takibiapi.serve_static import FileHook, serveStatic

PAGE = b"<!doctype html><title>app</title>"
SCRIPT = b'console.log("app")\n'
HTML = "text/html; charset=utf-8"
JS = "text/javascript; charset=utf-8"


class getPingRoute(
    createRoute({"method": "get", "path": "/api/ping", "responses": {200: {"description": "pong"}}}),
):
    """Ping."""


def getPingRouteHandler(c: Context[getPingRoute]):
    return c.text("pong")


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """A built frontend, next to files that must not be served."""
    for name, content in {
        "dist/index.html": PAGE,
        "dist/assets/app.js": SCRIPT,
        "dist/docs/index.html": b"docs",
        "dist/empty/deeper/x.txt": b"x",
        "secret.txt": b"secret",
        "dist-private/secret.txt": b"secret",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(content)
    return tmp_path / "dist"


def files(root: Path, **options: Any) -> TakibiAPI:
    opts: Any = {"root": root, **options}
    return TakibiAPI().use(serveStatic(opts))


def run(app: TakibiAPI, path: str, method: str = "GET") -> Response:
    return asyncio.run(app.handle(method, path))


# -- files ------------------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("path", "content", "content_type"),
    [
        ("/assets/app.js", SCRIPT, JS),
        ("/index.html", PAGE, HTML),
        ("/", PAGE, HTML),  # a directory: its index.html
        ("/docs", b"docs", HTML),
        ("/docs/", b"docs", HTML),
    ],
)
def test_the_request_path_is_the_file(dist: Path, path: str, content: bytes, content_type: str) -> None:
    res = run(files(dist), path)
    assert (res.status, res.body, res.headers) == (200, content, {"content-type": content_type})


@pytest.mark.parametrize(
    ("name", "content_type"),
    [
        ("STYLE.CSS", "text/css; charset=utf-8"),
        ("app.min.js", JS),
        ("logo.svg", "image/svg+xml; charset=utf-8"),
        ("font.woff2", "font/woff2"),
        ("app.js.map", "application/json"),
        ("LICENSE", "application/octet-stream"),
        ("data.unknown", "application/octet-stream"),
        (".well-known", "application/octet-stream"),
        ("a b.txt", "text/plain; charset=utf-8"),
        ("100%.txt", "text/plain; charset=utf-8"),
        ("%2e%2e.txt", "text/plain; charset=utf-8"),  # not decoded a second time
        ("あ.txt", "text/plain; charset=utf-8"),
        ("...", "application/octet-stream"),
        ("a..b.md", "text/markdown"),
    ],
)
def test_content_types_and_names(dist: Path, name: str, content_type: str) -> None:
    (dist / name).write_bytes(b"x")
    res = run(files(dist, mimes={"md": "text/markdown"}), f"/{name}")
    assert (res.status, res.body, res.headers["content-type"]) == (200, b"x", content_type)


@pytest.mark.parametrize(
    "path",
    [
        "/nope.js",
        "/empty",  # a directory without an index.html
        "/empty/",
        "/assets/app.js/",
        "/assets/app.js/x",
        "/" + "a" * 300,  # longer than a file name can be
    ],
)
def test_a_path_without_a_file_goes_on(dist: Path, path: str) -> None:
    res = run(files(dist), path)
    assert (res.status, res.headers["content-type"]) == (404, "application/problem+json")


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_only_get_and_head_are_answered(dist: Path, method: str) -> None:
    assert run(files(dist), "/index.html", method).status == 404


def test_the_rest_of_the_app_goes_on(dist: Path) -> None:
    app = files(dist).openapi(getPingRoute, getPingRouteHandler)
    assert run(app, "/api/ping").text() == "pong"
    app = TakibiAPI().use(serveStatic({"root": dist}), prefix="/assets")
    assert run(app, "/assets/app.js").body == SCRIPT
    assert run(app, "/index.html").status == 404  # outside the prefix


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_asgi_and_rsgi_send_the_same(dist: Path, method: str) -> None:
    app = files(dist)
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": "/assets/app.js", "query_string": b"", "headers": []}
    asyncio.run(app(scope, receive, send))
    body = SCRIPT if method == "GET" else b""
    assert (sent[0]["status"], sent[1]["body"]) == (200, body)
    assert dict(sent[0]["headers"]) == {b"content-type": JS.encode(), b"content-length": b"19"}

    class Scope:
        proto = "http"
        path = "/assets/app.js"
        query_string = ""
        headers: ClassVar = {}

    class Protocol:
        def response_bytes(self, *response: Any) -> None:
            self.sent = response

    rsgi: Any = Scope()
    rsgi.method = method
    protocol = Protocol()
    asyncio.run(app.__rsgi__(rsgi, protocol))
    # The server gives a body's length itself, but cannot know the one of the body HEAD leaves out.
    length = [] if method == "GET" else [("content-length", "19")]
    assert protocol.sent == (200, [("content-type", JS), *length], body)


def test_a_loop_other_than_asyncio(dist: Path) -> None:
    call = files(dist).handle("GET", "/assets/app.js")
    with pytest.raises(StopIteration) as done:
        call.send(None)  # no asyncio loop runs, as under trio: the file is read in place
    assert done.value.value.body == SCRIPT


# -- nothing outside the root ------------------------------------------------------------------ #
@pytest.mark.parametrize(
    "path",
    [
        "/../secret.txt",
        "/assets/../../secret.txt",
        "/../dist-private/secret.txt",
        "/..",
        "/..\\secret.txt",
        "/assets\\..\\..\\secret.txt",
        "/%2e%2e/secret.txt",  # sent as %252e%252e
        "{parent}/secret.txt",  # an absolute path
        "/{parent}/secret.txt",
        "/index.html\0",
        "/index.html\0.txt",
        "/link.txt",  # symlinks that leave the root
        "/up/secret.txt",
        "/private/secret.txt",
    ],
)
def test_nothing_outside_the_root_is_served(dist: Path, path: str) -> None:
    (dist / "link.txt").symlink_to("../secret.txt")
    (dist / "up").symlink_to("..")
    (dist / "private").symlink_to(dist.parent / "dist-private")
    path = path.replace("{parent}", str(dist.parent))
    res = run(files(dist), path)
    assert (res.status, b"secret" in res.body.replace(b"secret.txt", b"")) == (404, False)
    # The same where the request path is not the file's: nothing gets out through the rewrite.
    assert run(files(dist, rewriteRequestPath=lambda p: p), path).status == 404


@pytest.mark.parametrize(
    "path",
    ["//assets/app.js", "/assets//app.js", "/./assets/app.js", "/docs/../assets/app.js", "/../dist/assets/app.js"],
)
def test_a_file_has_one_path(dist: Path, path: str) -> None:
    """Or middleware for a prefix (say, one that checks a login) could be passed by."""

    async def login(c: Context[Any], next: Any) -> Response:
        return Response(b"log in", 401)

    app = TakibiAPI().use(login, prefix="/assets").use(serveStatic({"root": dist}))
    assert run(app, "/assets/app.js").status == 401
    assert run(app, path).status in (401, 404)


def test_symlinks_that_stay_in_the_root_are_served(dist: Path) -> None:
    (dist / "latest.js").symlink_to("assets/app.js")
    (dist / "static").symlink_to(dist / "assets")
    (dist / "loop").symlink_to("loop")
    app = files(dist)
    assert run(app, "/latest.js").body == run(app, "/static/app.js").body == SCRIPT
    assert run(app, "/loop").status == 404


def test_only_regular_files_are_read(dist: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dist)  # a socket's path must be short
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("socket")
        assert run(files(dist), "/socket").status == 404


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every file")
def test_a_file_that_cannot_be_read_is_an_error(dist: Path) -> None:
    (dist / "assets" / "app.js").chmod(0)
    app = files(dist).onError(lambda c: c.text(type(c.error).__name__, 500))
    res = run(app, "/assets/app.js")
    assert (res.status, res.text()) == (500, "PermissionError")  # not a 404 that hides it


# -- the root ---------------------------------------------------------------------------------- #
def test_the_root_may_change_while_the_app_runs(tmp_path: Path) -> None:
    for version in ("v1", "v2"):
        (tmp_path / version).mkdir()
        (tmp_path / version / "index.html").write_text(version)
    current = tmp_path / "current"  # deployed by pointing a symlink to the new version
    app = files(current)
    assert run(app, "/").status == 404  # not there yet
    current.symlink_to("v1")
    assert run(app, "/").text() == "v1"
    current.unlink()
    current.symlink_to("v2")
    assert run(app, "/").text() == "v2"


def test_a_relative_root_is_taken_from_where_the_app_starts(dist: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dist.parent)
    app = TakibiAPI().use(serveStatic({"root": "./dist"}))
    monkeypatch.chdir("/")
    assert run(app, "/assets/app.js").body == SCRIPT


def test_a_missing_root_or_path_is_logged(dist: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, "takibiapi"):
        serveStatic({"root": dist})
        serveStatic({"root": dist, "path": "index.html"})
        assert not caplog.messages
        serveStatic({"root": dist / "nope"})
        serveStatic({"root": dist, "path": "idnex.html"})
    assert caplog.messages == [
        f"serveStatic: {dist}/nope/ does not exist",
        f"serveStatic: {dist}/idnex.html does not exist",
    ]


# -- options ----------------------------------------------------------------------------------- #
def test_single_page_app(dist: Path) -> None:
    def noSuchPath(c: Context[Any]) -> Response:
        return problem(404, "Not Found", f"No route for {c.req.method} {c.req.path}.", c.req.path)

    app = TakibiAPI().openapi(getPingRoute, getPingRouteHandler)
    app.use(serveStatic({"root": dist}), prefix="/assets")
    app.notFound(noSuchPath, prefix="/api").notFound(noSuchPath, prefix="/assets")
    app.notFound(serveStatic({"root": dist, "path": "index.html"}))

    assert run(app, "/api/ping").text() == "pong"
    assert run(app, "/assets/app.js").body == SCRIPT
    for path in ("/", "/todos/7", "/todos/7/edit", "/../secret.txt"):  # the path does not matter
        res = run(app, path)
        assert (res.status, res.body, res.headers["content-type"]) == (200, PAGE, HTML)
    for path in ("/api/nope", "/assets/gone.js"):
        assert run(app, path).headers["content-type"] == "application/problem+json"
    assert run(app, "/api/ping", "POST").status == 405
    assert run(app, "/todos/7", "POST").status == 404


def test_not_found_files_come_after_the_routes(dist: Path) -> None:
    (dist / "api").mkdir()
    (dist / "api" / "ping").write_text("a file")
    app = TakibiAPI().openapi(getPingRoute, getPingRouteHandler)
    app.notFound(serveStatic({"root": dist}), lambda c: c.text("neither", 404))
    assert run(app, "/api/ping").text() == "pong"
    assert run(app, "/assets/app.js").body == SCRIPT
    assert run(app, "/nope").text() == "neither"


@pytest.mark.parametrize("path", ["../secret.txt", "assets/../../secret.txt", "..", "/etc/passwd"])
def test_the_fixed_path_stays_under_the_root(dist: Path, path: str) -> None:
    with pytest.raises(ValueError, match="stays under it"):
        serveStatic({"root": dist, "path": path})


def test_a_fixed_path_through_a_symlink_out_of_the_root(dist: Path) -> None:
    (dist / "link.txt").symlink_to("../secret.txt")
    assert run(files(dist, path="link.txt"), "/").status == 404
    assert run(files(dist, path="./docs"), "/anything").body == b"docs"


def test_rewrite_request_path(dist: Path) -> None:
    for rewrite in (
        lambda path: path.removeprefix("/static"),
        lambda path: path.removeprefix("/static/"),
        lambda path: "./" + path.removeprefix("/static"),
    ):
        app = files(dist, rewriteRequestPath=rewrite)
        assert run(app, "/static/assets/app.js").body == SCRIPT
        assert run(app, "/static/").body == PAGE
    for rewrite in (
        lambda path: "/.." + path,
        lambda path: path.replace("x", ""),
        lambda path: "..\\secret.txt",
        lambda path: "\ud800",  # not encodable as a file name
    ):
        assert run(files(dist, rewriteRequestPath=rewrite), "/.x./secret.txt").status == 404


@pytest.mark.parametrize("is_async", [False, True])
def test_hooks(dist: Path, is_async: bool) -> None:
    (dist / "association").write_text("{}")  # a file whose name does not tell its type
    missing: list[tuple[str, str]] = []

    def on_found(path: str, c: Context[Any]) -> None:
        if path.startswith(f"{dist}/assets/"):
            c.header("cache-control", "public, max-age=31536000, immutable")
        elif path == f"{dist}/association":
            c.header("content-type", "application/json")

    def on_not_found(path: str, c: Context[Any]) -> None:
        missing.append((path, c.req.path))

    def hook(fn: Callable[[str, Context[Any]], None]) -> FileHook:
        async def later(path: str, c: Context[Any]) -> None:
            fn(path, c)

        return later if is_async else fn

    app = files(dist, onFound=hook(on_found), onNotFound=hook(on_not_found))
    assert run(app, "/assets/app.js").headers == {
        "content-type": JS,
        "cache-control": "public, max-age=31536000, immutable",
    }
    assert run(app, "/").headers == {"content-type": HTML}
    assert run(app, "/association").headers == {"content-type": "application/json"}
    assert missing == []
    assert [run(app, path).status for path in ("/nope.js", "/../secret.txt")] == [404, 404]
    assert missing == [(f"{dist}/nope.js", "/nope.js"), ("/../secret.txt", "/../secret.txt")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
