One build lane does sections 1 to 4. The gateway's tasks are in Substrate's change of the same name. The owner does section 5.

## 1. Shared contract

- [ ] 1.1 Add `infra/contracts/cloud-download-ticket-v1.json` with the content that the design names. Verify: a new `tests/test_cloud_download_ticket.py` recomputes the key, the address, the MAC and the ticket from the fixture's inputs. Substrate copies the file byte for byte.

## 2. Cell

- [ ] 2.1 Read the key header in `cloud_origin.py` after the proof verifies, and keep the key with the request's origin. Verify: a header that is absent, malformed, expired, under two conflicting spellings, or for another tenant, cell, grant or family gives no key, and the MCP request is still served.
- [ ] 2.2 Return `fetch` from the Cloud branch of `transfer_artifact`, and set `valid_for_seconds` when the batch is complete. Update the comment there that says no bearer leaves the cell. Verify in `tests/test_cloud_original_download.py`: the fixture's header and path give the fixture's `fetch`; a batch gives each file its own ticket; one refused page leaves the others intact; the `link` and the `outcome` equal those of a reply without the header.
- [ ] 2.3 Omit `fetch` in each case that the design lists. Verify: a test for each of no header, uploads off, no time left, a path with no UTF-8 form, and a path that looks like a credential. No reply holds a blanked address or ticket.
- [ ] 2.4 Keep the ticket and the key out of logs and stored state. Verify: after a call with the fixture's header, neither value stands in the captured log records, in an error text or in any file under the vault or the state folder.
- [ ] 2.5 Keep the reply free of commands. Verify: the existing walk over text values in `tests/` covers a Cloud reply with `fetch` and finds no command, and `outcome` holds no ticket.

## 3. Block and skill

- [ ] 3.1 Add the download branch to the block in `references/upload-block.md`, and fill its prefix and maximum length from `cloud_origin.py` in `upload_block.py`. Verify: `tests/test_upload_block.py` runs every upload case unchanged against the new block, and the packaging check still finds one block with one digest.
- [ ] 3.2 Prove the branch against a loopback server. Verify: a good file is kept under its digest and exits 0; a changed file and a cut file exit 1 and leave no file; 401, 404, 429, 500 and 503 each exit 1 with their sentence; a redirect is not followed; an unreachable host exits 3; a second run succeeds.
- [ ] 3.3 Prove that values cannot run or escape. Verify: an address whose path decodes to a quote, `../`, a newline or a leading dash writes only inside the download folder; a value with a raw quote, a space, `;` or `$(` sends nothing and exits 2; a download folder that is a symlink exits 2; no `curl` argument and no argument of the block's `sh` holds the ticket.
- [ ] 3.4 Rewrite "Recover a stored original" in `references/tools.md` and the download text in `references/upload-block.md`: with `fetch` and a shell, run the block once for each file; otherwise give the `link`. Remove the `cloud download` command from both. State the characters that a download address may hold. Verify: the scaffold leak test, the install lint and the skill text tests pass, and no skill text names `cloud download`.
- [ ] 3.5 Add the sentence on `fetch` to `_RECOVER` in `directory_edition.py`. Verify: `tests/test_directory_edition.py` finds the sentence, no block and no run command, and the build's refusals still pass.

## 4. Delivery

- [ ] 4.1 Add one file under `user-notes/`. Verify: the user-note check passes.
- [ ] 4.2 Run the gates: strict OpenSpec validation, the public-artifact privacy gate and the changed test files. Verify: each passes in the pull request.
- [ ] 4.3 Get a blind review and a second blind pass for credentials. Both read D1 and D2. Verify: no open finding.

## 5. Owner, after the gateway and the canary cell are deployed

- [ ] 5.1 End-to-end check on the canary cell with an invented PDF. Ask a fresh Claude Code session with the plugin for the original and its page count. Verify: the SHA-256 matches, the page count is right, no browser opens and the assistant's text shows no ticket.
- [ ] 5.2 Disconnect the app, then replay the ticket of 5.1 inside its life. Verify: the gateway answers 401.
- [ ] 5.3 Repeat 5.1 in Codex. Verify: the same result.
- [ ] 5.4 Ask for the same file in a client without a shell. Verify: the assistant gives the `link` and shows no `fetch` value.
- [ ] 5.5 Sync the deltas and archive this change after the three changes that the proposal names. Verify: the strict gate passes before and after.
