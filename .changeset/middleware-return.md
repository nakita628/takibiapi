---
"takibiapi": minor
---

A middleware may leave out the `return`, as in Hono: the answer is then what `next()` gave. One that neither answers nor calls `next()`, and a response header that cannot be sent (characters outside Latin-1, a line break), go to `onError` with a message that names them
