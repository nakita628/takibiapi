# takibiapi

## 0.4.1

### Patch Changes

- The answer to an invalid request lists the first 100 errors, and says so when there are more (`result.issues` of a `defaultHook` too). A body of 1 MB could make it 49 MB long

## 0.4.0

### Minor Changes

- Headers and cookies set with `c.header`, `setCookie` or `deleteCookie` are on every answer: also on `problem(...)`, a `Response` of your own, and the built-in 404, 405, 422 and 500
- `c.req.valid("cookie")` and `c.req.cookie()` decode cookies as `getCookie` does, and take the first of two with the same name. A request header that comes several times has all its values (`c.req.header`), where only the last one was kept: over HTTP/2 that lost cookies
- The case of a name does not matter in `res.headers`, whose names are in lower case. `Cache-Control` set by a middleware was sent next to the `cache-control` of the handler
- A middleware may leave out the `return`, as in Hono: the answer is then what `next()` gave. One that neither answers nor calls `next()`, and a response header that cannot be sent (characters outside Latin-1, a line break), go to `onError` with a message that names them
- `c.req.valid("json")` is `None` when a body without `"required": True` is not sent, where it answered 500. The type checker says so too (`NewTodo | None`): add `"required": True` where the body has to be there. An optional body with a content type that the route does not declare is a 415, as a required one is, and other declared content types (`image/png`) go to the handler
- When a client leaves in the middle of a body, reading it raises `ClientDisconnectedError` and the handler stops. It got the part that had arrived, as if that were all
- Paths and prefixes that the router does not support are a `ValueError`: `/api/*` (write `/api` as a prefix), `/orgs/:orgId` (write `/orgs/{orgId}`), `/files/{name}.json`, `/todos/{id:[0-9]+}`. They were accepted and never matched, so a middleware with such a prefix never ran

### Patch Changes

- `app.request` decodes the path, as servers do
- NaN and infinity are written as `null`, 204 and 304 have no `content-length: 0`, a `content-length` of your own is not sent twice, and `Allow` names `HEAD` with `GET`
- Requests that were answered with 500 are a 4xx: malformed JSON read in a middleware, numbers too long for `int` or `float`, and values that a dataclass refuses with a `ValueError` in `__post_init__` (422, with its message). `c.req.text()` replaces what is not UTF-8, and `getSignedCookie` gives `False` for a signature outside ASCII
- A content type is JSON when it is `application/json` or ends in `+json`, in any case: `Application/JSON` was a 415, and `application/jsonlines` was read as JSON
- An enum that may be `null` lists `null` in the OpenAPI document: without it, `nullable` does not allow it
- `TypedDict` keys are required as the class that declares them says, inherited ones too, and `NotRequired` counts inside `Annotated`

## 0.3.2

### Patch Changes

- **Security**: JSON nested more than 200 levels deep is answered with 400 Bad Request, as pydantic-takibiapi's request checks do already. This package, zopy-takibiapi and `c.req.json()` had no limit
- **Security**: what middleware sets in `res.headers` is for one request. A dict of headers given to `Response`, or a response that a handler or a cache returns for several requests, kept it for the next ones
- **Security**: middleware with a `prefix`, the middleware of a mounted app, and `onError` / `notFound` handlers with a `prefix` run for every path that the router finds under it. They were skipped where a path had an empty segment (`//admin`), where the prefix had no leading slash, and where it had a parameter: `app.route("/orgs/{orgId}", orgs)` never ran the middleware of `orgs`
- **Security**: the time it takes to check a value of a recursive type (`reply: Comment | None`, or a union that contains itself) grows with the size of the value. It doubled with every level

## 0.3.1

### Patch Changes

- Cookies that a route does not declare are ignored, as query keys and headers are. With the strict schemas of pydantic-takibiapi and zopy-takibiapi, one such cookie (`_ga`) made the route answer 422. A pydantic field that has an alias and `validate_by_name=True` is now read from the cookie with the alias only, the one in the document

## 0.3.0

### Minor Changes

- `TakibiAPI(defaultHook=...)`: the app's own response to a request that does not match its schemas, as in `@hono/zod-openapi`. `defaultHookResponses` describes it in the OpenAPI document, in place of the built-in 422. Exports `Hook` and `ValidationResult`
- `serveStatic` (`takibiapi.serve_static`): serve the files under a root, as Hono's does, so that one server answers for an API and its built frontend

### Patch Changes

- On RSGI, the response to `HEAD` has the `content-length` that `GET` sends, as on ASGI
- A value that `c.json` cannot write raises a `TypeError` that names its type, no longer "Circular reference detected"

## 0.2.0

### Minor Changes

- Typed response statuses: `c.json`, `c.text` and `c.body` take only a status the route declares (200 when none is given; any status when the route declares `"default"`), and a handler registered with `app.openapi` must return what they build, a `TypedResponse`. A `Response` built by hand, or a status the route does not declare, is a type error
- **Breaking (types only)**: the statuses are inferred from the literal keys of `responses`, so a status passed as an `int` variable, or shared responses typed `dict[int, ResponseConfig[...]]`, are type errors; annotate them with their codes, `Mapping[Literal[400, 404], ResponseConfig[Problem]]`. `Route` takes a sixth type parameter, the statuses. Nothing changes at run time
- Export `StatusCode` and `TypedResponse`

## 0.1.1

### Patch Changes

- Move to the takibiapi repository (https://github.com/nakita628/takibiapi); the project URLs point there

## 0.1.0

### Minor Changes

- Initial release
