# pydantic-takibiapi

## 0.5.1

### Patch Changes

- The answer to an invalid request lists the first 100 errors, and says so when there are more (`result.issues` of a `defaultHook` too). A body of 1 MB could make it 49 MB long
- Require takibiapi 0.4.1

## 0.5.0

### Minor Changes

- Require takibiapi 0.4.0

### Patch Changes

- An enum that may be `null` lists `null` in the OpenAPI document: without it, `nullable` does not allow it

## 0.4.0

### Minor Changes

- **Breaking**: a response has the aliases of its model's fields, as the OpenAPI document does. `from_: str = Field(alias="from")` was answered as `from_`, and is now `from`. To keep answering `from_`, use `validation_alias="from"` in place of `alias`

### Patch Changes

- A query, header or cookie parameter with a `validation_alias` is read and documented under that name. It was documented under its Python name, which answered 422. A path parameter was read, and is now documented under that name too. With `AliasChoices` each name is read and the document has the first; an `AliasPath` alone is a `TypeError` in `app.openapi`

## 0.3.0

### Minor Changes

- `TakibiAPI(defaultHook=...)`: the app's own response to a request that does not match its schemas, as in `@hono/zod-openapi`. `defaultHookResponses` describes it in the OpenAPI document, in place of the built-in 422. Exports `Hook` and `ValidationResult`
- `c.json` takes a dict, or a list of dicts for an array: `c.json({"message": "takibi🔥"}, 200)`. Like an instance, it is checked at run time against the schema the route declares, and answers 500 when it does not match
- **Breaking**: `c.json` is also checked for a status that only the `"default"` response covers, and for one declared only as `application/problem+json`. A dict that does not match was sent as it was, and is now a 500. The schema of a `"default"` response has to be strict, like the others
- Require takibiapi 0.3.0

### Patch Changes

- `c.json` takes an instance of a schema where no response is declared for the status, as in `app.notFound`, `app.onError` and middleware. It answered 500

## 0.2.0

### Minor Changes

- Require takibiapi 0.2: typed response statuses (`c.json(..., status)` takes only a status the route declares, and handlers return a `TypedResponse`)
- Export `StatusCode` and `TypedResponse`

## 0.1.1

### Patch Changes

- Move to the takibiapi repository (https://github.com/nakita628/takibiapi); the project URLs point there

## 0.1.0

### Minor Changes

- Initial release
