---
"takibiapi": patch
---

NaN and infinity are written as `null`, 204 and 304 have no `content-length: 0`, a `content-length` of your own is not sent twice, and `Allow` names `HEAD` with `GET`
