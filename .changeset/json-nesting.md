---
"takibiapi": patch
---

**Security**: JSON nested more than 200 levels deep is answered with 400 Bad Request, as pydantic-takibiapi's request checks do already. This package, zopy-takibiapi and `c.req.json()` had no limit
