---
"takibiapi": patch
"pydantic-takibiapi": patch
"zopy-takibiapi": patch
---

The answer to an invalid request lists the first 100 errors, and says so when there are more (`result.issues` of a `defaultHook` too). A body of 1 MB could make it 49 MB long
