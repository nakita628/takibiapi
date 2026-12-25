---
"zopy-takibiapi": patch
"pydantic-takibiapi": patch
---

`c.json` takes an instance of a schema where no response is declared for the status, as in `app.notFound`, `app.onError` and middleware. It answered 500
