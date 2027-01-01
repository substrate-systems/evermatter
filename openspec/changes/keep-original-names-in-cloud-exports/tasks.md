## 1. Plan and pack

- [ ] 1.1 Write failing tests in `tests/test_cloud_export_steps.py`: one named original, two names for one object, an object of a page under Trash, a collision in letter case, a changed object, and the size limit.
- [ ] 1.2 Plan the names in the pause and raise the plan version.
- [ ] 1.3 Write the named members in the pack, and verify each against the plan's SHA-256.

## 2. Proof

- [ ] 2.1 Restore an export with named originals, open each original, and save a new file.
- [ ] 2.2 Measure the added time under the hold on an invented archive with many pages.
- [ ] 2.3 Update `docs/deployment.md` and add the user note.
- [ ] 2.4 Export the invented Cloud test memory in a browser after the release, and compare each file's SHA-256 with its page.
