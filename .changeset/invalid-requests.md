---
"takibiapi": patch
---

Requests that were answered with 500 are a 4xx: malformed JSON read in a middleware, numbers too long for `int` or `float`, and values that a dataclass refuses with a `ValueError` in `__post_init__` (422, with its message). `c.req.text()` replaces what is not UTF-8, and `getSignedCookie` gives `False` for a signature outside ASCII
