## 1. Replies return values

- [ ] 1.1 Return `send = {url, ticket, path, part_bytes}`, plus `page` where the lane has one, from `save_source` and `save_evidence` with `upload`, `upload_files` in its single and batch forms, and `transfer_artifact` with operation `upload`. Delete `_RUN*`, `_sender_line`, `_cloud_line`, `render_sender`, `_shell_path`, the `shell` steps, the batch `shell` and `cli`, and the `recipe` field. Verify: the reply-shape test of task 7.2 passes and `tests/test_upload_send_line.py` holds no line text.
- [ ] 1.2 Return the file's `path` as a value from the Cloud download reply, and drop `next_step`. Make the image-view refusal say that images are not shown here and carry the `path`. Verify: `tests/test_cloud_original_download.py` asserts the reply holds `path` and no command, and the refusal holds no command text.
- [ ] 1.3 In the gateway, return values and the Home URL from the import and status views, with no argument list. Read the `routes` shape first and make a route's name a value. Verify: the gateway's tests for `import_handoff` and the export view assert no `argv`, `cli` text or command at any depth.
- [ ] 1.4 Move the text that `run` carried into the tool descriptions and the skill. Say that an upload reply carries `send` values, that a skill asking for `send.shell` is out of date, and that the plugin needs an update. Edit `public_tools.py` and `public_surface.py`. Verify: `tests/test_tool_schema_budget.py` passes with the budget re-measured, and `fixtures/mcp_tool_schemas.json` is regenerated.
- [ ] 1.5 Refuse `upload` when a Cloud cell with sessions off issues the reply, with an `outcome` that says the cell cannot take a file upload yet and no ticket. Verify: `tests/test_one_step_upload_cloud.py` shows the refusal with the switch off and the ticket with it on.

## 2. Sessions

- [ ] 2.1 Let `POST /upload/sessions` accept every ticket the upload tools issue, at any length within the session cap. Verify: `tests/test_large_upload_in_parts.py` opens a session for a small held Evidence file, a Source, an import archive and a destination save, and each ends as its one-request send ends.
- [ ] 2.2 Admit a login that is not the owner's at create for a length within one request's cap, and keep the typed refusal above it. Take authority from the request that sends the last part. Verify: a restricted login saves a small file through the block and cannot reach a path, a scope or a size that it cannot reach today; a full review reads this hunk.
- [ ] 2.3 Give each gateway-made upload refusal a JSON body that leads with `outcome`, and move the `_GATEWAY_ANSWERS` sentences into those bodies. Verify: gateway tests assert the refused ticket, body too large, 429, 503, timeout and ended-session bodies, and the block prints each sentence.

## 3. The block

- [ ] 3.1 Write the block in one scaffold reference file, in POSIX `sh` and `curl`, within 1,200 characters. It hashes the file, creates a session or reopens the record under the ticket's hash, patches from the server's offset, reads the state and prints the `outcome`. It discards its record only on the two terminal refusals. Verify: task 7.1 passes, and a size test fails above 1,200 characters.
- [ ] 3.2 Have `package_skills.py` fill the block's protocol constants from `upload_sessions.py`. Verify: a build after a changed constant carries the new value in every edition with no edit to the block's source.

## 4. Retire the sender

- [ ] 4.1 Delete `src/evermatter/upload_sender.sh`, the cell's `GET /upload/sessions/sender` route, the gateway's relay (after the cells move), the digest pin, the `upload-sender` proof purpose and `sender` in `infra/contracts/cloud-upload-sessions-v1.json` and the gateway's copy. Verify: both repositories' contract tests pass on the same bytes, and the route answers 404 on the cell and through the gateway.
- [ ] 4.2 Update `docs/deployment.md` and `docs/runbooks/cloud-upload-handoff.md` to drop the sender and to state the rollout order of D6. Verify: the runbook check passes and `grep -rn "sender" docs` finds no live reference.

## 5. Skill text

- [ ] 5.1 Rewrite `references/tools.md` and `references/importing.md` in the scaffold to name the block, the `send` values and the pinned `uvx evermatter@<exomem-release>` commands for Cloud downloads and imports. Add the sentences for a skill that meets an older server. Verify: `tests/test_scaffold_no_leak.py` passes and no document names an unpinned install.

## 6. Packaging and lint

- [ ] 6.1 Run the mutable-install lint and the scaffold leak test on the Claude editions as well as the OpenAI edition (`cloud_plugins.py`). Verify: a Claude edition with an unpinned `uvx evermatter` fails the build, and the pinned spelling passes.
- [ ] 6.2 Add a check that every generated copy of the block equals the build's output. Verify: a hand-edited copy fails the check and names the file.
- [ ] 6.3 Regenerate the editions, the plugin copies and the zips with `scripts/cloud-plugin.py build` and `sync_plugin`. Verify: the listed Claude edition holds only admitted file types and passes its size limit, and the packaging checks pass.
- [ ] 6.4 Decide the user note. Verify: the pull request adds one file under `user-notes/`, or its body says `User note: none` with a reason.

## 7. Proof

- [ ] 7.1 Top check: extract the block from the built package and run it with real `sh` (dash, and bash in `sh` mode) and real `curl` against a loopback server and a gateway double. Cut the send after the offset passes 0, wait past the ticket's expiry with a short test life, and rerun. Add a changed file, a rerun while the first run lives, and a refused part. Verify: the rerun makes no create, sends only the later parts, prints the saved sentence and exits 0, and the receipt's SHA-256 equals the file's.
- [ ] 7.2 Reply-shape test: walk every reply that D1 names, on a personal server and a Cloud cell. Verify: no reply holds a key named `shell`, `cli`, `argv`, `run` or `recipe` at any depth, and each upload reply holds `send` with the four values.
- [ ] 7.3 Real-model rerun of `benchmarks/membench/outcome/incidents/cases/one-step-upload.json`, following the `eval-loop` skill, with the block transcribed from the built skill. State the cost before the run. Verify: the recorded run shows each case's file saved or reported unsaved correctly, the agent repeats the block's outcome and narrates no step, and no case fails on a mistranscribed block.
- [ ] 7.4 Rewrite the tests that name the served line: `test_upload_send_line`, `test_one_step_upload`, `test_one_step_upload_cloud`, `test_large_upload_in_parts`, `test_cloud_upload_sessions`, `test_agent_upload_handoff`, `test_import_upload` and `test_cloud_original_download`. Delete a test that checked only the line's text. Verify: the scoped run of these modules passes, with the failure-name diff against `main`.

## 8. Rollout and closure

- [ ] 8.1 Before the release, read which Cloud cells serve sessions, read-only. Verify: the release note names the cells that lose the one-step path until sessions are on for them.
- [ ] 8.2 Close the open proofs that name the served line, by pointing each to task 7.1 or 8.4: `add-cloud-upload-sessions` 5.1, 6.6 and 6.7, `keep-a-sandbox-file-in-one-step` 7.1 and `send-large-uploads-in-parts` 3.1. Verify: each is ticked with a pointer or rewritten to name the block, and the strict gate passes.
- [ ] 8.3 Archive the changes in the proposal's order, then this change, with `openspec archive`, never by moving a directory. Verify: the strict gate reports no new warning before and after each archive.
- [ ] 8.4 After the release and gateway image reach the canary, have a real model run the block on a file of at least 1 GiB. Cut it after the offset passes 0, wait until the ticket expires, then rerun. This step changes production, so the owner runs it from a card. Verify: the recorded run shows the saved sentence, `uploads.status` reads `saved`, and the local, receipt and download SHA-256 values match.
- [ ] 8.5 Drop the gateway's sender relay once every cell has moved, then ship the release that carries this change by 2026-12-24. The directory resubmissions follow it and belong to the owner. Verify: the gateway's contract test holds no `sender`, and the release tag is dated on or before 2026-12-24.
