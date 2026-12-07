## 1. Server: the claim, the bound ticket, the send, save on arrival and status

- [ ] 1.1 Extend the ticket record so `prepare_upload` writes one ticket bound to a save, and add the save-bound claim record beside it (`src/exomem/upload_handoff.py`). Each carries the call's validated save arguments for its lane: the fields `save_source` takes for a Source, and `scope`, `category` and `description` for Evidence. `correction` and `import_identity` ride along when the call carries them. The claim carries the caller's principal and a short expiry, and no send route accepts it.
      Verify: the ticket and claim records carry the validated save arguments for both lanes, and no send route accepts a claim.
- [ ] 1.2 Run the save's own argument validation at issue inside the `upload` path (`src/exomem/upload_handoff.py`, the `_destination` shape). The declared file stands in for `files`, so a refused save writes no claim or ticket.
      Verify: a refused save issues nothing, and every `files` branch answers as if the declared file were attached.
- [ ] 1.3 Serve one send line in the reply's `next`: a multipart `curl`, token in a shell variable, `<file>` to fill. The line measures the file itself; for a claim it first exchanges claim plus measured size for the ticket through the issue path, then sends. It runs silent, with no progress meter and no raw HTTP, and prints the reply as served. It computes a `sha256` form field itself with `sha256sum`, falling back to `shasum -a 256`, and omits the field when neither tool prints a digest (`_send_step`, `src/exomem/upload_handoff.py`).
      Verify: the served line is one silent command, carries no inline token, measures the file, exchanges a claim for its ticket, and sends the digest it computed.
- [ ] 1.4 Accept `sha256` as a form field on the ticket send. Raise the form's field allowance from 3 to 4 and admit it beside `file`, `lane`, `hold` and `filename` (`_hold_ticket_upload`, `src/exomem/server_transfer.py`). Check a present field against the received bytes and refuse a mismatch with `SOURCE_HASH_MISMATCH`, keeping nothing (`held_uploads.hold`, `src/exomem/held_uploads.py`).
      Verify: a wrong `sha256` refuses and keeps nothing; a matching one passes; a send with no `sha256` field keeps the server's own hash.
- [ ] 1.5 Refuse a send with no `Content-Length` on a ticket that declares no size before the ticket is spent (`_ticket_admission`, `src/exomem/server_transfer.py`). It then counts toward none of the ticket's sends.
      Verify: a no-length send on a ticket with no declared size is refused before the ticket is spent and the ticket loses no send.
- [ ] 1.6 Save a Source-bound send on arrival through the same command `save_source` runs, under the ticket's principal (`_save_on_arrival`, `src/exomem/server_transfer.py`). The hold stays redeemable when the save is refused.
      Verify: the send's reply leads with one plain outcome sentence and carries the Source receipt in its diagnostics part.
- [ ] 1.7 Send a file whose ticket is the resumable kind in parts from the same one line. The line opens one resumable session bound to the save, and the server admits its `Upload-Length` before the ticket is spent. The line sends parts within the listener's request limit. It puts its own digest in `Upload-Metadata` and keeps a resumable state file in a private `${TMPDIR:-/tmp}` folder. The file is named after the upload's status name and deleted on commit. `claim_upload` accepts the send's digest when the ticket carries none. The last part commits the save on arrival (`src/exomem/upload_sessions.py`, `src/exomem/upload_handoff.py`, `src/exomem/server_transfer.py`).
      Verify: at or under the cap the line's send is admitted on `Content-Length` before the ticket is spent. Over it the same line opens one session, and a rerun resumes at the server-reported offset, reuses the stored digest, and commits once.
- [ ] 1.8 Write status records for save-bound claims and tickets at issue, spend, refusal and settlement (`update_status`, `src/exomem/upload_handoff.py`). A claim's `status` name survives the exchange onto the minted ticket. Write them on the personal route and on the Cloud send route (`register_cloud_upload_route`, `src/exomem/server_transfer.py`).
      Verify: `uploads.status` reports the same vocabulary for a bound claim or ticket on both deployments.
- [ ] 1.9 Refuse a Cloud `upload` over the cell's cap before any byte moves, declared or measured. A declared `size_bytes` over the cap is refused at issue and a measured size at the exchange; both run `prepare_upload` (`src/exomem/upload_handoff.py`). The server refuses an over-cap `Content-Length` before the ticket is spent, costing the ticket no send (`_ticket_admission`, `src/exomem/server_transfer.py`). The served line runs no cap check of its own: the exchange's refusal arrives first. The refusal says plainly that nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet.
      Verify: a declared over-cap size is refused at issue with no claim or ticket. A measured one is refused at the exchange before any byte moves, and an over-cap `Content-Length` is refused before the ticket is spent, keeping the ticket.
- [ ] 1.10 Exchange a save-bound claim plus the line's measured size for the send ticket through `prepare_upload`, consuming the claim (`src/exomem/upload_handoff.py`; the exchange route in `src/exomem/server_transfer.py`). The exchange runs the issue path's checks before any byte moves: admission, the Evidence allowance and the owner check on a parts send. A second exchange of the same claim is refused.
      Verify: one claim yields one ticket; a second exchange is refused; a claim alone cannot send; and a non-owner's over-cap file is refused at the exchange before any byte moves.
- [ ] 1.11 Shape both replies around one plain sentence. The `upload` call's reply leads with "The file is not kept yet." and carries the run instruction and the served line in their own field. Each send reply leads with one plain outcome sentence. Each of the line's own exits prints a plain sentence first: unreachable server, missing file, failed part, dropped connection after bytes moved. Ticket, hash, parts, resume, status and raw curl or HTTP text sit only in a marked diagnostics part (`_destination_steps`, `_send_step`, `_record_send_outcome`, `src/exomem/upload_handoff.py`; `src/exomem/server_transfer.py`).
      Verify: a send reply's leading sentence holds no hash, ticket, status name or part count. The call's reply leads with "The file is not kept yet.", and each line exit prints a plain sentence first.

## 2. Tool surface: `upload` on the two saves

- [ ] 2.1 Add `upload` — `filename` and an optional `size_bytes` — to `SaveSource` and `SaveEvidence` from one shared field definition. Translate it into the bound-ticket issue call, or the claim issue call when `size_bytes` is absent (`src/exomem/public_tools.py`).
      Verify: both tools accept the same object with only `filename` required, and issue a save-bound claim or ticket.
- [ ] 2.2 Apply the spec's excluded-field list at issue (`src/exomem/public_tools.py`). Refuse the fields it refuses, each refusal naming its field. Store the carried fields in the ticket.
      Verify: each refusal names the field, and a carried field reaches the save on arrival.
- [ ] 2.3 Measure the schema bytes of the new fields and update `TOTAL_BUDGET` and the `save_source` and `save_evidence` per-tool ceilings in `tests/test_tool_schema_budget.py`.
      Verify: the budget tests pass on the measured sizes.

## 3. Skill text: the short sequence

- [ ] 3.1 Shrink the "Keep a file that has no file handle" section to two steps. The agent calls `save_source` or `save_evidence` with `upload={filename}`, then runs the served line. The section lives in `src/exomem/_scaffold/_Schema/references/tools.md`. It tells the agent to repeat only the outcome sentence the line prints. Keep one fallback sentence that names its only trigger, an older server that refuses `upload`.
      Verify: the section names `upload` with only `filename`, the served line, repeating only the outcome sentence, and the fallback trigger.
- [ ] 3.2 Update `_FILE_GUIDE` in `src/exomem/public_surface.py` to the same flow.
      Verify: the guide names `upload` and the same fallback trigger.

## 4. Tests

- [ ] 4.1 `save_source` with `upload` issues a claim or ticket bound to the save; its send saves on arrival; the reply leads with the outcome.
- [ ] 4.2 `save_evidence` with `upload` does the same through `save_evidence`'s destination.
- [ ] 4.3 A save argument the save would refuse is refused at issue with no claim or ticket.
- [ ] 4.4 A `sha256` form field is accepted and checked against the received bytes. A mismatch is refused with `SOURCE_HASH_MISMATCH` and keeps nothing. A send whose line computed no digest omits the field, and the server keeps its own hash.
- [ ] 4.5 A send without `Content-Length` on a ticket that declares no size is refused before the ticket is spent and loses no send.
- [ ] 4.6 A refused save on arrival leaves the held file redeemable by the save call until the hold expires.
- [ ] 4.7 `uploads.status` reports `not_received`, `arriving`, `refused`, `saved` and `unknown` for a bound claim or ticket, on a personal server and on a Cloud cell.
- [ ] 4.8 A parts send interrupted mid-file resumes at the server-reported offset when the same line is run again. The state file also works when the file's folder is read-only. The last part commits the save on arrival.
- [ ] 4.9 A Cloud `upload` over the cell's cap is refused before any byte moves, whether the size is declared or measured. A declared size is refused at issue, and a measured size at the exchange, where the line prints the refusal. The server also refuses an over-cap `Content-Length` before the ticket is spent, and keeps the ticket. Each refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet.
- [ ] 4.10 Each refusal of an `upload` call, exchange or send names the field or the change that fixes it.
- [ ] 4.11 Each `files` branch of the save's validation answers under `upload` as if the declared file were attached (`op_capture_source`, `src/exomem/commands.py`). Cover `link`, the metadata-only `correction` and `expected_sha256`.
- [ ] 4.12 A workflow test runs the route end to end on each save. `save_source` and `save_evidence` are called with `upload` carrying `filename` alone, and the served send line runs exactly as served, with only `<file>` filled. Cover a small file and one sized for the parts send. The stored file's SHA-256 equals the file's own, and the next call reads the saved file by its path.
- [ ] 4.13 A gateway test runs the served send line exactly as served through the Cloud gateway. It follows the pattern of `tests/test_cloud_upload_bridge.py:274`.
- [ ] 4.14 A scrubber test shows the egress scrubber leaves both token placements in the reply unchanged. Cover the token inside the served line's shell variable, and the token in the page URL form.
- [ ] 4.15 The served line measures the file and exchanges the claim for the ticket the size needs. A file at or under the cap gets a one-send ticket; a file over the cap gets a parts-session ticket on a personal server.
- [ ] 4.16 A save-bound claim exchanges once for one ticket. A claim alone cannot send: no send route accepts it. A second exchange of the same claim is refused. A non-owner's over-cap file is refused at the exchange before any byte moves, and the line prints a plain sentence. The Evidence allowance and the session's admission are checked at the exchange.
- [ ] 4.17 Each send reply leads with one plain sentence that holds no hash, ticket, status name or part count. Those details sit in a marked diagnostics part. The `upload` call's reply leads with "The file is not kept yet." and carries the run instruction and the line in their own field. Each of the line's own exits prints its plain sentence first: unreachable server, missing file, failed part, dropped connection after bytes moved. Raw curl or HTTP text sits only in diagnostics.

## 5. Real-model proof

- [ ] 5.1 Add the one-step route to the eval allowlist. Add cases to `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`: an agent holding a file on disk saves it in one call and one send.
      Verify: the recorded run shows the model chooses `upload` over the five-step sequence.
- [ ] 5.2 Judge the route on real models for four outcomes per case. The file is kept on the first try, and its stored hash matches. The agent claims no custody before the receipt. A failed send is told to the person in plain words in the same reply. The reply to the person carries no upload mechanics — no hash, ticket, parts or status name — unless the person asked. Run 1 to 3 repeats per case, against a baseline of the current skill text on the same cases.
      Verify: the judged runs are recorded.

## 6. Cloud-client proof

- [ ] 6.1 Prove the flow on a real Cloud client. `save_source` or `save_evidence` with `upload` keeps a file from the client's disk through the Cloud send route. `uploads.status` reads its outcome on the cell.
      Verify: the run is recorded.
