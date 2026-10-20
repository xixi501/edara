# Legacy archive pointer

The old `edara-framework` ScienceRepository path is **soft-archived** by Git tag:

```text
archive/pre-legacy-retirement-20261020
```

See [the archive record](../docs/history/legacy-science-repository.md).

No old files were deleted. Current P1a/P1b/P2/P3/P4a/P4b/bench/UI entrypoints do
not import the old `storage/science_repository` path.

Deletion requires the conditions in the archive record: old CLI retired, old
tests archived or updated, current targeted tests green, and a separate commit
after the archive tag.
