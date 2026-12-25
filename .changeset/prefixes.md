---
"takibiapi": patch
---

**Security**: middleware with a `prefix`, the middleware of a mounted app, and `onError` / `notFound` handlers with a `prefix` run for every path that the router finds under it. They were skipped where a path had an empty segment (`//admin`), where the prefix had no leading slash, and where it had a parameter: `app.route("/orgs/{orgId}", orgs)` never ran the middleware of `orgs`
