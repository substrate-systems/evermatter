## 1. Server: the bound ticket, the send, save on arrival and status

- [ ] 1.1 Extend the ticket record so `prepare_upload` writes one ticket bound to a save: the call's full validated save arguments for its lane, for a Source the fields `save_source` takes and for Evidence the `scope`, `category` and `description` it takes (`src/exomem/upload_handoff.py`).
      Verify: the ticket record carries the validated save arguments for both lanes.
- [ ] 1.2 Run the save's own argument validation at issue inside the `upload` path, so a refused save writes no ticket (`src/exomem/upload_handoff.py`, the `_destination` shape).
      Verify: a refused save issues nothing.
- [ ] 1.3 Serve one send line in the ticket reply's `next`: a multipart `curl` with the token in a shell variable, `<file>` to fill, and a `sha256` form field the line computes itself with `sha256sum`, falling back to `shasum -a 256`, and omits when neither tool prints a digest (`_send_step`, `src/exomem/upload_handoff.py`).
      Verify: the served line is one command, carries no inline token, and sends the digest it computed.
- [ ] 1.4 Accept `sha256` as a form field on the ticket send: raise the form's field allowance from 3 to 4, admit it beside `file`, `lane`, `hold` and `filename`, check a present field against the received bytes and refuse a mismatch with `SOURCE_HASH_MISMATCH`, keeping nothing (`_hold_ticket_upload`, `src/exomem/server_transfer.py`; `held_uploads.hold`, `src/exomem/held_uploads.py`).
      Verify: a wrong `sha256` refuses and keeps nothing; a matching one passes; a send with no `sha256` field keeps the server's own hash.
- [ ] 1.5 Refuse a send with no `Content-Length` on a ticket that declares no size before the claim spends the ticket, keeping the separate refusal of a declared length over the ticket's bound (`_receive_ticket_upload`/`_ticket_admission`, `src/exomem/server_transfer.py`).
      Verify: a no-length send on a ticket with no declared size leaves the ticket unspent.
- [ ] 1.6 Save a Source-bound send on arrival through the same command `save_source` runs, under the ticket's principal, keeping the hold redeemable when the save is refused (`_save_on_arrival`, `src/exomem/server_transfer.py`).
      Verify: the send's reply leads with the outcome and carries the Source receipt.
- [ ] 1.7 Serve a parts send for an `upload` over the one-request cap: steps that open a resumable session bound to the save, send parts within the listener's request limit, put the line's own digest in `Upload-Metadata`, and keep a resumable state file — named after the upload's status name and deleted on commit — in a private temporary folder (`${TMPDIR:-/tmp}`, readable only by the user); `claim_upload` accepts the send's digest when the ticket carries none, and the last part commits the save on arrival (`src/exomem/upload_sessions.py`, `src/exomem/upload_handoff.py`, `src/exomem/server_transfer.py`).
      Verify: an interrupted send resumes at the server-reported offset, reuses the stored digest, and the save commits once.
- [ ] 1.8 Write status records for save-bound tickets at issue, claim, refusal and settlement, on the personal route and on the Cloud send route (`update_status`, `src/exomem/upload_handoff.py`; `register_cloud_upload_route`, `src/exomem/server_transfer.py`).
      Verify: `uploads.status` reports the same vocabulary for a bound ticket on both deployments.
- [ ] 1.9 Refuse a Cloud `upload` whose declared `size_bytes` exceeds the cell's cap at issue, before any byte moves: the refusal says plainly that nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet (`prepare_upload`, `src/exomem/upload_handoff.py`).
      Verify: no ticket is written and the refusal says nothing was kept, names the cap and the file's size.

## 2. Tool surface: `upload` on the two saves

- [ ] 2.1 Add `upload` — `filename`, `size_bytes` — to `SaveSource` and `SaveEvidence` from one shared field definition, and translate it into the bound-ticket issue call (`src/exomem/public_tools.py`).
      Verify: both tools accept the same object and issue a save-bound ticket.
- [ ] 2.2 Refuse `upload` combined with `files`, `content`, `adoption`, `archive` or `transcriptions`, naming the field (`src/exomem/public_tools.py`).
      Verify: each refusal names the field that must go.
- [ ] 2.3 Measure the schema bytes of the new fields and update `TOTAL_BUDGET` in `tests/test_tool_schema_budget.py`.
      Verify: the budget test passes on the measured size.

## 3. Skill text: the short sequence

- [ ] 3.1 Shrink the "Keep a file that has no file handle" section of `src/exomem/_scaffold/_Schema/references/tools.md` to the one-call-plus-send flow — the agent reads the size with `wc -c <file` before the call, because admission and the choice between one request and parts happen at issue — keeping one fallback sentence for the held-upload sequence.
      Verify: the section names the `wc -c` size read, `upload`, the served line and the fallback.
- [ ] 3.2 Update `_FILE_GUIDE` in `src/exomem/public_surface.py` to the same flow.
      Verify: the guide names `upload` and keeps the fallback line.

## 4. Tests

- [ ] 4.1 `save_source` with `upload` issues a ticket bound to the save; its send saves on arrival; the reply leads with the outcome.
- [ ] 4.2 `save_evidence` with `upload` does the same through `save_evidence`'s destination.
- [ ] 4.3 A save argument the save would refuse is refused at issue with no ticket.
- [ ] 4.4 A `sha256` form field is accepted and checked against the received bytes; a mismatch is refused with `SOURCE_HASH_MISMATCH` and keeps nothing; a send whose line computed no digest omits the field and the server keeps its own hash.
- [ ] 4.5 A send without `Content-Length` on a ticket that declares no size is refused before the ticket is spent; an over-bound `Content-Length` is refused the same way.
- [ ] 4.6 A refused save on arrival leaves the held file redeemable by the save call until the hold expires.
- [ ] 4.7 `uploads.status` reports `not_received`, `arriving`, `refused`, `saved` and `unknown` for a bound ticket, on a personal server and on a Cloud cell.
- [ ] 4.8 A parts send interrupted mid-file resumes at the server-reported offset from its state file — also when the file's folder is read-only — and the last part commits the save on arrival.
- [ ] 4.9 A Cloud `upload` over the cell's cap is refused at issue before any byte moves: the refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet.
- [ ] 4.10 Each refusal of an `upload` call or send names the field or the change that fixes it.

## 5. Real-model proof

- [ ] 5.1 Add the one-step route to the eval allowlist and add cases for it to `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`: an agent holding a file on disk saves it in one call and one send.
      Verify: the recorded run shows the model chooses `upload` over the four-step sequence.

## 6. Cloud-client proof

- [ ] 6.1 Prove the flow on a real Cloud client: `save_source` or `save_evidence` with `upload` keeps a file from the client's disk through the Cloud send route, and `uploads.status` reads its outcome on the cell.
      Verify: the run is recorded.
