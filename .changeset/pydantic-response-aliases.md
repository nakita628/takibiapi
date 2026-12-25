---
"pydantic-takibiapi": minor
---

**Breaking**: a response has the aliases of its model's fields, as the OpenAPI document does. `from_: str = Field(alias="from")` was answered as `from_`, and is now `from`. To keep answering `from_`, use `validation_alias="from"` in place of `alias`
