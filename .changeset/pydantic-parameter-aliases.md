---
"pydantic-takibiapi": patch
---

A query, header, cookie or path parameter with a `validation_alias` is read and documented under that name. It was documented under its Python name, which answered 422. With `AliasChoices` each name is read and the document has the first; an `AliasPath` alone is a `TypeError` in `app.openapi`
