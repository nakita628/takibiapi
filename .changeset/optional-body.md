---
"takibiapi": minor
---

`c.req.valid("json")` is `None` when a body without `"required": True` is not sent, where it answered 500. The type checker says so too (`NewTodo | None`): add `"required": True` where the body has to be there. An optional body with a content type that the route does not declare is a 415, as a required one is, and other declared content types (`image/png`) go to the handler
