# Changesets

A changeset is a Markdown file in this directory that says which packages a pull request changes, how far each one moves (`patch`, `minor` or `major`), and the line that goes into their `CHANGELOG.md`. Add one, under any name, in every pull request that changes what a package ships; a change to tests, docs or CI needs none.

```md
---
"zopy-takibiapi": minor
"pydantic-takibiapi": minor
---

`c.json` takes a dict where the route declares a schema, and checks it
```

Write the text for someone reading the changelog: what changed for a user of the package, in one or two sentences. While a package is `0.x`, a breaking change is a `minor`.

After a merge to `main`, [release.yml](../.github/workflows/release.yml) opens a release pull request, which applies every pending changeset: it bumps the versions, writes the changelogs and deletes the files. It merges that pull request itself once CI passes on it, and publishes the packages to PyPI. So a changeset is released as soon as its pull request merges, and nobody edits a version or a `CHANGELOG.md` by hand.

What is released together is what was tested together:

- As soon as one changeset is pending, every package whose code has changed since its last release needs one. CI says which.
- A package with a changeset requires the `takibiapi` it is released with. Any other package is only released when `takibiapi` leaves the range it allows, to widen that range.

`uv run python scripts/version_packages.py --check` shows what the pending changesets would release.
