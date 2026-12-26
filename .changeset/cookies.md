---
"takibiapi": minor
---

`c.req.valid("cookie")` and `c.req.cookie()` decode cookies as `getCookie` does, and take the first of two with the same name. A request header that comes several times has all its values (`c.req.header`), where only the last one was kept: over HTTP/2 that lost cookies
