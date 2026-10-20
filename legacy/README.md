# Legacy archive pointer

The old `edara-framework` ScienceRepository path is **retired from the current tree** and preserved here. Snapshot tag:

```text
archive/pre-legacy-retirement-20261020
```

See [the archive record](../docs/history/legacy-science-repository.md).

The old code/tests were deleted from the working tree after the archive tag.
Restore with `git show archive/pre-legacy-retirement-20261020:<path>`. The
`edara-framework` console entrypoint was removed. Current P1a/P1b/P2/P3/P4a/P4b/
bench/UI entrypoints do not import the old `storage/science_repository` path.
