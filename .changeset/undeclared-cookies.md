---
"takibiapi": patch
---

Cookies that a route does not declare are ignored, as query keys and headers are. With the strict schemas of pydantic-takibiapi and zopy-takibiapi, one such cookie (`_ga`) made the route answer 422. A pydantic field that has an alias and `validate_by_name=True` is now read from the cookie with the alias only, the one in the document
