# takibiapi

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
