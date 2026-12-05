## 1. One setting

- [x] 1.1 Make `EXOMEM_UPLOAD_SESSION_MAX_BYTES` the only per-file limit of a standalone server, with a 10 GiB default. Remove the ticket, preserve and transfer copies. Verify: one test sets it and sees every route take the new limit.
- [x] 1.2 Clamp the single-request limits on both listeners to it. Verify: the same test.

## 2. Every lane in parts

- [x] 2.1 Route `upload_files` by declared size on every lane of a personal server, and give the `open`, `send` and `check` shell steps. Verify: a 100 MiB + 1 byte request gets the steps on each lane.
- [x] 2.2 Let a ticket session hold, save on arrival or keep its import identity, as a one-request send does. Verify: the reply's shell lines, run against a real listener, end in a saved file on each lane.
- [x] 2.3 Name the size, the limit and the setting in the `TOO_LARGE` refusal. Verify: the refusal text test.
- [x] 2.4 Update the upload guides, the shipped tool reference and the deployment guide.

## 3. Ship

- [ ] 3.1 After release, send a file larger than 2 GiB from a remote sandbox through `upload_files` and save it. Verify: the save's row hash equals the file's digest.
- [ ] 3.2 Archive this change with `openspec archive`. Verify: the strict gate passes before and after.
