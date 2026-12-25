---
"takibiapi": patch
---

**Security**: what middleware sets in `res.headers` is for one request. A dict of headers given to `Response`, or a response that a handler or a cache returns for several requests, kept it for the next ones
