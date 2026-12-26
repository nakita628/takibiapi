---
"takibiapi": minor
---

The case of a name does not matter in `res.headers`, whose names are in lower case. `Cache-Control` set by a middleware was sent next to the `cache-control` of the handler
