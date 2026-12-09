## 1. Contract

- [ ] 1.1 Add `infra/contracts/cloud-upload-sessions-v1.json` with paths, headers, envelopes, ticket mapping, proof purposes and fields, capsule fields and life, and the composite secret grammar. Verify: the cell's tests and the gateway's tests both load it.

## 2. Cell

- [ ] 2.1 Register the session routes on a Cloud upload cell when `EVERMATTER_CLOUD_UPLOAD_SESSIONS` is on; offer a session in the handoff only then. Verify: switch absent, false and on.
- [ ] 2.2 Verify the gateway proof on create (`upload`, bound to the resumable ticket) and on each session request (`upload-session`, bound to the id), before any body read. Verify: a request without the proof, or with one for another id, is refused.
- [ ] 2.3 Take Cloud authority from the verified proof inside a request and from the stored binding and governance outside one. Verify: a commit that runs after its last request has ended completes.
- [ ] 2.4 Redeem a held file up to the session cap; keep the broker's pull cap. Verify: held Evidence above 100 MiB saves; a broker pull above 100 MiB is refused.
- [ ] 2.5 Require room for the commit peak before the ticket is spent. Verify: the refusal names the room and the ticket stays unspent.
- [ ] 2.6 Accept the composite secret in `evermatter attach`. Verify: attach creates, resumes and commits through a gateway double that splits the secret.
- [ ] 2.7 Register the Cloud claim exchange if `keep-a-sandbox-file-in-one-step` is on `main`. Verify: an exchange without its proof is refused.

## 3. Gateway (Substrate)

- [ ] 3.1 Serve the session routes and the exchange relay, with the session capsule, the composite secret, the proofs, streaming parts and a 65 MiB declared-body refusal. Verify: Substrate tests refuse another session's id, another cell and a revoked login before contacting the cell.
- [ ] 3.2 Give session and exchange traffic its own in-flight pool and rate bucket. Verify: a full upload pool leaves MCP calls admitted.

## 4. Platform

- [ ] 4.1 Add `cloudGateway.uploadSessions` to the chart, render the cell and gateway settings, and add the ingress rule for `/upload/sessions` and `/upload/exchange`. Verify: chart tests render both, and render nothing when disabled.
- [ ] 4.2 Update `docs/runbooks/cloud-upload-handoff.md`: the switch, the undo order, the gateway release order and key rotation. Verify: the runbook check passes.

## 5. Proof

- [ ] 5.1 After release, send a file of at least 1 GiB to the owner's canary cell through the agent flow, interrupt it once, and compare the receipt's SHA-256 and a download with the local file. Verify: the recorded run.
- [ ] 5.2 Tick `add-cloud-media-store` 5.3 with this proof.
