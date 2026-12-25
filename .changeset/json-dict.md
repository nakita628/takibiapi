---
"zopy-takibiapi": minor
"pydantic-takibiapi": minor
---

`c.json` takes a dict, or a list of dicts for an array: `c.json({"message": "takibi🔥"}, 200)`. Like an instance, it is checked at run time against the schema the route declares, and answers 500 when it does not match
