# takibiapi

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
