---
"takibiapi": minor
---

Headers and cookies set with `c.header`, `setCookie` or `deleteCookie` are on every answer: also on `problem(...)`, a `Response` of your own, and the built-in 404, 405, 422 and 500
