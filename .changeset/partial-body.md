---
"takibiapi": minor
---

When a client leaves in the middle of a body, reading it raises `ClientDisconnectedError` and the handler stops. It got the part that had arrived, as if that were all
