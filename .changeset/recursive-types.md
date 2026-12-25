---
"takibiapi": patch
---

**Security**: the time it takes to check a value of a recursive type (`reply: Comment | None`, or a union that contains itself) grows with the size of the value. It doubled with every level
