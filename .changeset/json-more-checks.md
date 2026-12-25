---
"zopy-takibiapi": minor
"pydantic-takibiapi": minor
---

**Breaking**: `c.json` is also checked for a status that only the `"default"` response covers, and for one declared only as `application/problem+json`. A dict that does not match was sent as it was, and is now a 500. The schema of a `"default"` response has to be strict, like the others
