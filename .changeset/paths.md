---
"takibiapi": minor
---

Paths and prefixes that the router does not support are a `ValueError`: `/api/*` (write `/api` as a prefix), `/orgs/:orgId` (write `/orgs/{orgId}`), `/files/{name}.json`, `/todos/{id:[0-9]+}`. They were accepted and never matched, so a middleware with such a prefix never ran
