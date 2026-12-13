## 1. Contract

- [x] 1.1 Add `infra/contracts/cloud-upload-sessions-v1.json` with paths, headers and their spellings, the relative `Location`, envelopes, ticket mapping, proof purposes and fields, capsule fields and life, and the composite secret grammar. Verify: the cell's tests and the gateway's tests both load it.

## 2. Cell

- [x] 2.1 Register the session routes on a Cloud upload cell when `EVERMATTER_CLOUD_UPLOAD_SESSIONS` is on; offer a session in the handoff only then. Verify: switch absent, false and on.
- [x] 2.2 Verify the gateway proof on create (`upload`, bound to the resumable ticket) and on each session request (`upload-session`, bound to the id), before any body read. Verify: a request without the proof, or with one for another id, is refused.
- [x] 2.3 Take Cloud authority from the verified proof inside a request and from the stored binding and governance outside one. Verify: a commit that runs after its last request has ended completes.
- [x] 2.4 Redeem a held file up to the session cap; keep the broker's pull cap. Verify: `tests/test_cloud_upload_sessions.py` shows that the budget a held redemption consults is the session cap, which admits a size above 100 MiB, while a broker pull on the same call is staged against the broker's cap and refused.
- [x] 2.5 Require room for the commit peak before the ticket is spent, from the volume's free bytes less other open sessions' unsent bytes on a cell without an upload floor; a held session counts at least its save's two copies, and a Source that commits itself counts its commit's copies. Verify: with no floor set, the refusal names the largest file the cell can take and the ticket stays unspent; a held Evidence session whose parts fit but whose save copies do not is refused; an unpooled dataset saved on arrival whose parts and one copy fit but whose save's two copies do not is refused; a self-committing unpooled Source whose parts and one copy fit is admitted; a pooled Source whose parts and one copy fit but whose two copies do not is refused; a Source ticket that names no file is issued; a session that fits alone but not beside an open session's unsent bytes is refused.
- [x] 2.6 Accept the composite secret in `evermatter attach`. Verify: attach creates, resumes and commits through a gateway double that splits the secret.

## 3. Gateway (Substrate)

- [ ] 3.1 Serve the session routes, with the session capsule, the composite secret, the proofs, the relative `Location`, both header spellings, the re-key reply, streaming parts, a 65 MiB declared-body refusal and a 60-second part idle bound. Verify: Substrate tests refuse another session's id, another cell and a revoked login before contacting the cell.
- [ ] 3.2 Give session traffic its own in-flight pool, counted per tenant, and rate bucket, with `Retry-After` on a busy answer. Verify: a full upload pool leaves MCP calls admitted.

## 4. Platform

- [x] 4.1 Add `cloudGateway.uploadSessions` to the chart, render the cell and gateway settings, and add the ingress rule for `/upload/sessions`. Verify: chart tests render the listed cells only, nothing by default, and cellctl refuses a listed cell that is not an upload cell.
- [x] 4.2 Update `docs/runbooks/cloud-upload-handoff.md`: the cell list, the canary-first rollout, the undo order and key rotation. Verify: the runbook check passes.
- [x] 4.3 Under closed pod templates, admit the session switch and cap in the cell admission policy on a listed session cell only, at the chart's values. Verify: the closed-template k3s case admits a session cell and refuses a raised cap and the switch on an unlisted cell.

## 5. Proof

- [ ] 5.1 After release, have a real model run the served shell lines (not `evermatter attach`) to send a file of at least 1 GiB to the owner's canary cell, interrupt it once, and compare the receipt's SHA-256 and a download with the local file. Verify: the recorded run.
- [ ] 5.2 Tick `add-cloud-media-store` 5.3 with this proof.
- [ ] 5.3 Add the Cloud user note in the change that lists the cells past the canary. Verify: the note file exists in that PR.
