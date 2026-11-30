## 1. Specification

- [x] 1.1 Create the change with the `client-artifact-preservation` additions and pass the strict gate.

## 2. File handles on upload_files

- [x] 2.1 Add failing coverage: Evidence with a destination and `files` saves with the `save_evidence` receipt; any other `files` call is refused before any fetch with `UPLOAD_FILES_USE_SAVE`; `files` with an excluded argument names that argument; a Cloud cell refuses before any fetch.
- [x] 2.2 Add `files` with the OpenAI file-parameter meta to `upload_files`, translate the Evidence-with-destination case to the `save_evidence` leaf, and add the refusals.

## 3. Text and refusals

- [x] 3.1 Rewrite the `upload_files` description, the handoff outcome and steps, the file guide and the scaffold references, within the schema byte budget.
- [x] 3.2 Name the passed field in every `upload_files` refusal; add the `COLLECTION_STORE_BUSY` resend text on file captures and set its `committed` to null, with coverage that includes a two-file capture whose second file meets the busy store.

- [x] 3.3 Lead the `download_files` reply with the outcome for its delivery (HTTPS link, Cloud `next_step`, MCP resource), size, SHA-256, the no-outage line and counted refusals, with coverage.

## 4. Page-ticket status

- [x] 4.1 Add failing coverage: status moves from `not_received` to `arriving` to `saved`, `held` or `refused`; another session and an unknown name get one identical answer; reading status leaves a claimed ticket spent.
- [x] 4.2 Add the status store and its writes at issue, claim, refusal, hold and save; return the status name in the destination ticket reply; add `inspect_memory` `uploads.status`.

- [ ] 4.3 Store the ticket expiry in the status record, report `expired`, and sweep expired records on write.

## 5. Delivery

- [ ] 5.1 Add a user note; regenerate the tool-schema baseline and plugin artifacts; run the scoped suites, lint, the privacy gate and the strict gate.
- [x] 5.2 Add the OpenAI actor's HTTP mode and the four incident cases to the incidents suite, with no-model tests of the connection and the digest check.
- [ ] 5.3 Confirm the cost, then run base against change, three draws per case, and record the per-case difference, pass^3 and the cost in the eval-runs collection.

## 6. Live acceptance

- [ ] 6.1 After release and the ChatGPT action-schema refresh, re-attach the missing originals in ChatGPT and confirm each stored SHA-256 matches the original and no outage is claimed.
