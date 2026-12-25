# pyright: reportUnnecessaryTypeIgnoreComment=true
"""Static types of ``serveStatic`` (checked by pyright; see test_typing.py)."""

from pathlib import Path
from typing import Any

from takibiapi import Context, TakibiAPI
from takibiapi.serve_static import ServeStaticOptions, serveStatic


async def onFound(path: str, c: Context[Any]) -> None:
    c.header("cache-control", "no-cache")


# One middleware for both: next() gives a response in app.use, maybe None in app.notFound.
app = TakibiAPI()
app.use(serveStatic({"root": "./dist"}), prefix="/assets")
app.notFound(serveStatic({"root": Path("dist"), "path": "index.html"}))
app.notFound(serveStatic({"root": "./dist"}), lambda c: c.text("not here", 404))

options: ServeStaticOptions = {
    "root": "./dist",
    "rewriteRequestPath": lambda path: path.removeprefix("/static"),
    "mimes": {"md": "text/markdown; charset=utf-8"},
    "onFound": onFound,
    "onNotFound": lambda path, c: c.set("missing", path),
}
serveStatic({})  # pyright: ignore[reportArgumentType]  # no default root: it would be the project
serveStatic({"root": "./dist", "index": "home.html"})  # pyright: ignore[reportArgumentType]  # no such option
