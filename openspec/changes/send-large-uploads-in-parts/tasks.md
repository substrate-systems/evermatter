## 1. One setting

- [x] 1.1 Make `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` the only per-file limit of a standalone server, with a 10 GiB default. Remove the ticket, preserve and transfer copies. Verify: one test sets it and sees every route take the new limit.
- [x] 1.2 Clamp the single-request limits on both listeners to it. Verify: the same test.
- [x] 1.3 Route a ticket by the smaller of the single-request and proxy edge settings. Verify: a raised single-request setting still sends 200 MiB in parts.
- [x] 1.4 Refuse an import ticket above the import expansion cap. Verify: the refusal names the cap's setting.

## 2. Every lane in parts

- [x] 2.1 Route `upload_files` by declared size on every lane of a personal server, and give the `open`, `send` and `check` shell steps. Verify: a 100 MiB + 1 byte request gets the steps on each lane.
- [x] 2.2 Let a ticket session hold, save on arrival or keep its import identity, as a one-request send does. Verify: the reply's shell lines, run against a real listener, end in a saved file on each lane.
- [x] 2.3 Name the size, the limit and the setting in the `TOO_LARGE` refusal. Verify: the refusal text test.
- [x] 2.4 Update the upload guides, the shipped tool reference and the deployment guide.
- [x] 2.5 Link a held session's verified part into the hold store instead of copying it. Verify: one copy in private state when a save on arrival starts.
- [x] 2.6 Extend a destination ticket's status record with each accepted part. Verify: parts over three hours leave the status arriving.
- [x] 2.7 Name the cause and the remedy in the restricted-login and digestless page refusals, and keep `size_bytes` in the guide's name fallback. Verify: the restricted-login refusal test.
- [x] 2.8 Settle a destination status as `refused` or `failed` when its session keeps nothing, and make the `send` line print a refused part's answer and exit non-zero. Verify: the digest, cancel, open-limit and 503 part tests.
- [x] 2.9 Report a parked save on arrival as `waiting` with its code, reason and retry hint, and settle it as `failed` when its session expires. Verify: the parked and expired save tests.

## 3. Ship

- [ ] 3.1 After release, send a file larger than 2 GiB from a remote sandbox through `upload_files` and save it. Verify: the save's row hash equals the file's digest.
- [x] 3.2 Prove the agent upload flow on real models. The pre-release one-step journey sent a file in one part under a lowered cap. The installed check sent several parts against the shipped cap and verified the save receipt, original bytes and saved Source.
- [ ] 3.3 Archive this change with `openspec archive`. Verify: the strict gate passes before and after.
