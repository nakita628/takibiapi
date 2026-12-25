"""``serveStatic``: middleware that answers with files, as Hono's ``serveStatic``.

    from takibiapi.serve_static import serveStatic

    app.use(serveStatic({"root": "./public"}), prefix="/assets")  # /assets/app.js: public/assets/app.js

``GET`` and ``HEAD`` get the file the request path names under ``root`` (the ``index.html`` of a
directory); where there is none, and for other methods, the request goes on to ``next()``. In
``app.notFound`` it answers only the paths that have no route, and with ``path`` always the same
file: the page of a single-page app.

    app.notFound(serveStatic({"root": "./public", "path": "index.html"}))

Every file under ``root`` is public, and nothing outside it is served, not even through a symlink.
A file is read into memory and sent whole: this is for a built frontend, not for large downloads.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import logging
import os
import re
import stat
from collections.abc import Awaitable, Callable, Mapping
from pathlib import PurePath
from typing import Any, Protocol, Required, TypedDict, TypeVar

from .context import Context, Response

log = logging.getLogger("takibiapi")

FileHook = Callable[[str, Context[Any]], Awaitable[None] | None]


class ServeStaticOptions(TypedDict, total=False):
    # The directory with the files. A relative one is taken from the directory the app starts in.
    root: Required[str | os.PathLike[str]]
    # The one file under root to answer with, whatever the request path.
    path: str
    # The file under root for a request path, when it is not the same: (path) -> path.
    rewriteRequestPath: Callable[[str], str]
    # Content types by extension, on top of the built-in ones: {"m3u8": "application/vnd.apple.mpegurl"}.
    mimes: Mapping[str, str]
    # Called as (path, c) with the file's path before it is sent, e.g. to set cache-control with c.header.
    onFound: FileHook
    # Called as (path, c) with the path looked for, before next().
    onNotFound: FileHook


# What ``next()`` gives: a response in ``app.use``, a response or None in ``app.notFound``.
_N = TypeVar("_N", bound=Response | None)


class StaticMiddleware(Protocol):
    """Middleware for ``app.use`` and for ``app.notFound``."""

    def __call__(self, c: Context[Any], next: Callable[[], Awaitable[_N]], /) -> Awaitable[Response | _N]: ...


# Hono's table. Not the standard library's ``mimetypes``: that one depends on the machine.
_MIME_TYPES = {
    "3g2": "video/3gpp2",
    "3gp": "video/3gpp",
    "aac": "audio/aac",
    "av1": "video/av1",
    "avi": "video/x-msvideo",
    "avif": "image/avif",
    "bin": "application/octet-stream",
    "bmp": "image/bmp",
    "css": "text/css; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "eot": "application/vnd.ms-fontobject",
    "epub": "application/epub+zip",
    "gif": "image/gif",
    "glb": "model/gltf-binary",
    "gltf": "model/gltf+json",
    "gz": "application/gzip",
    "htm": "text/html; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "ico": "image/x-icon",
    "ics": "text/calendar; charset=utf-8",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "js": "text/javascript; charset=utf-8",
    "json": "application/json",
    "jsonld": "application/ld+json",
    "map": "application/json",
    "mid": "audio/x-midi",
    "midi": "audio/x-midi",
    "mjs": "text/javascript; charset=utf-8",
    "mp3": "audio/mpeg",
    "mp4": "video/mp4",
    "mpeg": "video/mpeg",
    "oga": "audio/ogg",
    "ogv": "video/ogg",
    "ogx": "application/ogg",
    "opus": "audio/opus",
    "otf": "font/otf",
    "pdf": "application/pdf",
    "png": "image/png",
    "rtf": "application/rtf",
    "svg": "image/svg+xml; charset=utf-8",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "ts": "video/mp2t",
    "ttf": "font/ttf",
    "txt": "text/plain; charset=utf-8",
    "wasm": "application/wasm",
    "weba": "audio/webm",
    "webm": "video/webm",
    "webmanifest": "application/manifest+json",
    "webp": "image/webp",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "xhtml": "application/xhtml+xml; charset=utf-8",
    "xml": "application/xml; charset=utf-8",
    "zip": "application/zip",
}

# A request path that names no file: "." and ".." segments, "//" (another way to write a path, which
# the prefix of a middleware would not match), "\" (a separator on Windows) and NUL.
_NOT_A_FILE = re.compile(r"(?:^|/)\.\.?(?:/|$)|//|[\\\0]")
# The errors of a path with no file. Others (a file that may not be read, too many open files) are
# the server's, and go to ``onError``.
_NO_FILE = {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG, errno.EINVAL}


def serveStatic(options: ServeStaticOptions) -> StaticMiddleware:  # noqa: N802
    """The middleware for ``app.use`` and ``app.notFound`` (see the module docstring)."""
    root = os.path.abspath(options["root"])
    fixed = options.get("path")
    if fixed is not None and (os.path.isabs(fixed) or ".." in PurePath(fixed).parts):
        raise ValueError(f"path is relative to root and stays under it, not {fixed!r}")
    if not os.path.exists(start := os.path.join(root, fixed or "")):
        log.warning("serveStatic: %s does not exist", start)
    rewrite = options.get("rewriteRequestPath")
    mimes = {**_MIME_TYPES, **options.get("mimes", {})}
    on_found = options.get("onFound")
    on_not_found = options.get("onNotFound")

    async def middleware(c: Context[Any], next: Callable[[], Awaitable[_N]]) -> Response | _N:
        if c.req.method not in ("GET", "HEAD"):
            return await next()
        path = c.req.path
        if fixed is not None:
            name = fixed
        elif _NOT_A_FILE.search(path):
            name = None
        else:
            name = path if rewrite is None else rewrite(path)
        found = None
        if name is not None:
            # normpath: no trailing slash and, on Windows, its own separators.
            path = os.path.normpath(os.path.join(root, name.lstrip("/")))
            found = await _load(root, path, only_directory=name.endswith("/"))
        if found is None:
            if on_not_found is not None:
                await _settle(on_not_found(path, c))
            return await next()
        path, content = found
        if on_found is not None:
            await _settle(on_found(path, c))
        content_type = mimes.get(path.rpartition(".")[2].lower(), "application/octet-stream")
        return c._respond(content, 200, None, content_type)

    return middleware


async def _settle(value: Awaitable[None] | None) -> None:
    if inspect.isawaitable(value):
        await value


async def _load(root: str, path: str, *, only_directory: bool) -> tuple[str, bytes] | None:
    """The file at ``path`` (for a directory its ``index.html``) and its content, or ``None``."""
    try:
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            path = os.path.join(path, "index.html")
            mode = os.stat(path).st_mode
        elif only_directory:  # "/app.js/"
            return None
        if not stat.S_ISREG(mode):  # reading a pipe would wait for its writer
            return None
        real = os.path.realpath(path)
        if not real.startswith(os.path.join(os.path.realpath(root), "")):  # a symlink out of root
            return None
        return path, await _read(real)  # not path, whose symlinks may have changed since
    except OSError as exc:
        if exc.errno in _NO_FILE:
            return None
        raise
    except ValueError:  # a name the file system cannot encode
        return None


async def _read(path: str) -> bytes:
    """The content of the file, read in a thread so that a slow disk does not hold up the event loop."""

    def read() -> bytes:
        with open(path, "rb") as file:
            return file.read()

    try:
        asyncio.get_running_loop()
    except RuntimeError:  # not asyncio (Hypercorn with trio)
        return read()
    return await asyncio.to_thread(read)


__all__ = ["ServeStaticOptions", "StaticMiddleware", "serveStatic"]
