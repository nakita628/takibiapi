# TakibiAPI

REST APIs whose OpenAPI document, request checks and handler types come from Python's own types (dataclasses, `TypedDict`, `Literal`, `Enum`, `Annotated`). No runtime dependencies; JSON, routing and type checks run in a Rust extension. ASGI and Granian's RSGI.

```sh
pip install takibiapi
```

## Quick start

```python
from dataclasses import dataclass

from takibiapi import Context, TakibiAPI, createRoute


@dataclass
class Message:
    message: str


class getTakibiRoute(
    createRoute(
        {
            "method": "get",
            "path": "/takibi",
            "responses": {200: {"description": "takibi🔥", "content": {"application/json": {"schema": Message}}}},
        }
    )
):
    """Say takibi🔥."""


def getTakibiRouteHandler(c: Context[getTakibiRoute]):
    return c.json(Message("takibi🔥"))


app = TakibiAPI()
app.openapi(getTakibiRoute, getTakibiRouteHandler)
app.doc("/doc", {"openapi": "3.1.0", "info": {"title": "takibi API", "version": "1.0.0"}})
```

```bash
granian --interface rsgi myapp:app   # or: uvicorn myapp:app
curl localhost:8000/takibi           # {"message":"takibi🔥"}
```

## Routes and handlers

A route is a class made with `createRoute`, and its handler takes `c: Context[thatRoute]`. `app.openapi(route, handler)` raises `TypeError` for anything else, and the type checker sees the route's types: `c.req.valid(...)` is the declared request type and `c.json(...)` takes only the declared responses.

The response's status is typed too. `c.json`, `c.text` and `c.body` take only a status the route declares (200 when none is given, so a route without 200 must name its status), and the handler must return what they build (a `TypedResponse`):

```python
"responses": {201: {...Todo}, 404: {...Problem}}

return c.json(Todo(...), 201)      # ok
return c.json(Todo(...), 200)      # type error: 200 is not declared
return c.body(status=204)          # type error: nor 204
return Response(b"...")            # type error at app.openapi: not a declared response
```

A `"default"` response allows any status. The statuses are inferred from the literal keys, so annotate shared responses with theirs: `errors: Mapping[Literal[400, 404], ResponseConfig[Problem]]`, spread as `{**errors, 200: ...}` (a `dict[int, ...]` is a type error). Which body goes with which status is not checked: `c.json(Todo(...), 404)` passes when both are declared.

## Requests

The request parts in `request` (`params`, `query`, `headers`, `cookies`, a JSON `body`) are checked against their **types** before the handler runs and read with `c.req.valid("param" | "query" | "header" | "cookie" | "json")`:

```python
params = c.req.valid("param")  # "/todos/7" -> {"todoId": 7}: text converted to the declared int
```

Query keys, headers and cookies that the route does not declare are ignored.

A body may be left out unless the route says `"required": True`: `c.req.valid("json")` is `None` then, for the type checker too.

Only types are checked: `Annotated` keywords (`minLength`, `maximum`, ...) are written to the document but not checked, and responses are not checked at run time. For those, use [pydantic-takibiapi](../pydantic-takibiapi) or [zopy-takibiapi](../zopy-takibiapi).

A wrong type gets **422** Problem Details (`errors: [{in, path, code, message}]`, the first 100), or [your own response](#validation-errors); invalid JSON, or JSON nested more than 200 levels deep, gets **400**, a body with a Content-Type that the route does not declare **415**.

## Errors

```python
app.onError(lambda c: c.json({"error": str(c.error)}, 500))  # exceptions from handlers and middleware
app.notFound(lambda c: c.text("not here", 404))  # paths with no route
```

Both take handlers `def h(c)` (the exception is `c.error`) and middleware `async def mw(c, next)`, and registrations compose instead of replacing each other: middleware runs around the handlers registered after it (`await next()` is their response, `None` when none answered), a handler ends the chain by returning a response, and `prefix="/api"` limits a registration to those paths. The handlers of a mounted app (`app.route("/v1", v1)`) come first for its paths, then the parent's in registration order.

```python
async def report(c, next):
    res = await next()
    log.warning("%s %s -> %s", c.req.method, c.req.path, res.status if res else "default")
    return res


app.onError(report, lambda c: c.text("API failed", 500), prefix="/api")
app.notFound(report, lambda c: c.text("no such API", 404), prefix="/api")
```

Without them, Takibi answers 500 / 404 Problem Details (and 405 with `Allow` for a known path), which also answer when a chain ends without a response.

### Validation errors

`defaultHook` answers a request part that does not match its type, as in `@hono/zod-openapi`:

```python
@dataclass
class ApiError:
    code: str
    fields: dict[str, str]


def defaultHook(result: ValidationResult, c: Context[Any]):
    fields = {".".join(map(str, issue["path"])): issue["message"] for issue in result.issues}
    return c.json(ApiError(f"invalid_{result.target}", fields), 400)


app = TakibiAPI(
    defaultHook=defaultHook,
    defaultHookResponses={
        400: {"description": "Invalid request", "content": {"application/json": {"schema": ApiError}}},
    },
)
```

`result.target` is the part (`"param"`, `"query"`, `"header"`, `"cookie"` or `"json"`) and `result.issues` its `[{path, code, message}]`. Return `None` to leave the answer to the built-in 422.

`defaultHookResponses` is what the hook answers, for the document: it takes the place of the built-in 422 in every operation that checks a request, except for a status the route declares itself. Without it, the document has only the responses the routes declare.

A mounted app has its own hook, or its parent's when it has none. Invalid JSON (400) and another Content-Type (415) have no issues to report and do not go through the hook.

## Middleware and CORS

`app.use(middleware, prefix="/api")` runs `async def mw(c, next)` around the handlers:

```python
async def signedIn(c, next):
    user = await findUser(c.req.header("authorization"))
    if user is None:
        return problem(401, "Unauthorized", "Sign in first.", c.req.path)
    c.set("user", user)
    res = await next()
    res.headers["cache-control"] = "private"
    return res


app.use(signedIn, prefix="/orgs/{orgId}")  # /orgs/7 and everything under it
```

`prefix` is whole path segments, read as in a route's path (`/orgs/{orgId}`, not `/orgs/:orgId`, and `/api` rather than `/api/*`; other forms are a `ValueError`), and without one the middleware runs for every request. The middleware of a mounted app (`app.route("/orgs/{orgId}", orgs)`) runs for the paths under its prefix. `await next()` is the response, for the middleware to change: what it sets in `res.headers` is for this request only.

CORS, as Hono's `hono/cors`:

```python
from takibiapi.cors import cors

app.use(cors())  # Access-Control-Allow-Origin: *
app.use(cors({"origin": ["https://a.example"], "credentials": True, "maxAge": 600}), prefix="/api")
```

Options: `origin` (`"*"`, an origin, a list, or `(origin, c) -> origin | None`), `allowMethods`, `allowHeaders`, `exposeHeaders`, `maxAge`, `credentials`. Preflights (`OPTIONS`) are answered with 204.

## Static files

`serveStatic` answers `GET` and `HEAD` with the files under `root`, as Hono's: the request path is the file's path (a directory gives its `index.html`), and a path without a file goes on to the rest of the app.

```python
from takibiapi.serve_static import serveStatic

app.use(serveStatic({"root": "./public"}), prefix="/assets")  # /assets/app.js is ./public/assets/app.js
```

`app.use` looks for a file before the routes run, and `app.notFound` only for the paths without a route. That is the place for the page of a single-page app, one file (`path`) whatever the request path:

```python
dist = Path(__file__).parent / "dist"


def noSuchPath(c: Context[Any]):
    return problem(404, "Not Found", f"No route for {c.req.method} {c.req.path}.", c.req.path)


app.use(serveStatic({"root": dist}), prefix="/assets")
app.notFound(noSuchPath, prefix="/api")  # an unknown API path is still a 404,
app.notFound(noSuchPath, prefix="/assets")  # and so is a missing asset;
app.notFound(serveStatic({"root": dist, "path": "index.html"}))  # any other path gets the page
```

**Every file under `root` is public**, dotfiles too, so point it at a build directory and not at the project. Nothing outside it is served: not for `..`, encoded separators or absolute paths, nor through a symlink that leaves it.

| Option | |
| --- | --- |
| `root` | the directory with the files; a relative one is taken from the directory the app starts in |
| `path` | the one file under `root` to answer with |
| `rewriteRequestPath` | `(path) -> path`, the file for a request path: `lambda path: path.removeprefix("/static")` |
| `mimes` | content types by extension, on top of the built-in ones: `{"md": "text/markdown; charset=utf-8"}` |
| `onFound` | called as `(path, c)` before a file is sent, e.g. to set `cache-control` with `c.header(...)` |
| `onNotFound` | called as `(path, c)` when there is no file |

Files are read into memory and sent whole, without `etag`, `last-modified` or range requests: enough for a built frontend, not for large downloads or video. Files whose names change with their content need no revalidation when `onFound` says so:

```python
def cacheForever(path: str, c: Context[Any]) -> None:
    c.header("cache-control", "public, max-age=31536000, immutable")


app.use(serveStatic({"root": dist, "onFound": cacheForever}), prefix="/assets")
```

## Cookies

`takibiapi.cookie` reads and sets cookies, plain or signed:

```python
from takibiapi.cookie import deleteCookie, getCookie, getSignedCookie, setCookie, setSignedCookie


def getProfileRouteHandler(c: Context[getProfileRoute]):
    theme = getCookie(c, "theme")  # str | None; getCookie(c) is every cookie as a dict
    session = getSignedCookie(c, secret, "session")  # the value, False if tampered with, None if absent
    setCookie(c, "theme", "dark", {"maxAge": 86400, "httpOnly": True, "sameSite": "Lax"})
    setSignedCookie(c, "session", "42", secret)
    deleteCookie(c, "old")  # Max-Age=0; returns the value the request carried
    return c.json(profile)
```

`setCookie` adds a `Set-Cookie` header to the answer, whoever builds it (`c.header(name, value, append=True)` underneath); `path` is `/` unless given, and the options are the header's attributes (`domain`, `expires`, `httpOnly`, `maxAge`, `path`, `secure`, `sameSite`, `priority`, `partitioned`) plus `prefix`: `"secure"` names the cookie `__Secure-<name>`, `"host"` `__Host-<name>`, each with the attributes it requires. A signed cookie carries an HMAC-SHA256 of its value, in the format Takibi (npm) uses, so the two read each other's cookies with the same secret. `generateCookie` / `generateSignedCookie` give the header value alone.

## OpenAPI

`app.doc(path, config)` serves the document and `app.getOpenAPIDocument(config)` returns it; `config` must give `openapi` (3.0.x or 3.1.x) and `info`. Dataclasses, `TypedDict`s and `Enum`s become `components.schemas`. Swagger UI: [takibi-swagger-ui](../takibi-swagger-ui).

## Development

From the repository root: `uv sync` builds the extension into the virtualenv, and `uv run pytest packages/takibiapi` runs this package's tests (on both the Rust engine and the pure-Python reference). See the root README.

## License

Distributed under the MIT License. See [LICENSE](https://github.com/nakita628/takibiapi/blob/main/packages/takibiapi/LICENSE) for more information.
