## Context

An agent can hold an attachment as a file handle and still call `upload_files`, because its name says upload. `upload_files` returns a ticket and a send step that runs `curl` from the client. In a sandbox that has a shell but no name resolution, that send fails before any HTTP status, and an agent can read the failure as an outage. `save_source` and `save_evidence` already fetch handles server-side, but the routing rule lives only in the skill and the file guide, which a client may not read. Incidents of 23, 26 and 29 November 2026 followed this chain.

## Decisions

### Route by what the caller supplies

`upload_files` chooses the route from its arguments, never from the client's name. A closed schema fact (whether `files` is present, the lane, and whether `scope` and `category` are given) decides the branch, so no client list exists.

### Save Evidence with a destination; redirect everything else

`upload_files(lane="evidence", scope, category, files)` translates to the same leaf and arguments as `save_evidence(scope, category, files)`. It reuses that route's fetch, replay, receipt, mutation boundary and open-world classification. Every other call with `files` is refused before any fetch with `UPLOAD_FILES_USE_SAVE`. The outcome says that Evermatter answered, and names the call that keeps the files: `save_source` with a title, or `save_evidence` with `scope` and `category`, each with the same `files`.

A Source save needs fields that only `save_source` has, such as `title`. A redirect costs the agent the same one extra call as fetching and holding would. Holding would add a second copy of the bytes, hold quota that a lost reply can exhaust for an hour, bytes that expire unsaved, and an issuance route with no receipt.

`files` is refused with `expected_sha256`, `size_bytes`, `import_identity`, `hold` or the import lane, and the refusal names the field.

### Cloud refuses before any fetch

On a Cloud cell, the gateway signs the called tool's name into the fetch grant, and it signs only `save_source` and `save_evidence` (`cloud_artifact_transport.GRANT_OPERATIONS`). So a Cloud cell refuses every `upload_files` call with `files` with the same `UPLOAD_FILES_USE_SAVE` outcome, including Evidence with a destination. It never surfaces `SAFE_FETCH_FAILED`, which reads as an outage. The gateway's owner may later add `upload_files` grants; that would remove this branch, and this change does not depend on it.

### Say who failed, and name the attachment route first

The MCP reply that issues a ticket shows that the call reached Evermatter. The handoff's outcome and steps say so, in this order:

1. A client that holds the file as an attachment passes it in `files` of `save_source` or `save_evidence`.
2. A client with a shell and network runs the send step.
3. Where a page step exists, a client with no shell or no network gives the person the page link.

The `outcome` is a line the agent can repeat to the person. The agent's reading of a failed transfer sits apart, in `if_transfer_fails`: one constant that the upload and download replies share and the tool guide points to. It says that a transfer failing before any HTTP status, such as a failed name lookup or a refused connection, is the sandbox's network, not an outage, and that a timeout is unknown. It names no client. A page ticket's reply ends with a `status` step that names its `uploads.status` read.

### Page-ticket status

Only the page route hides the send from the agent. A destination ticket's reply gains a `status` name of the form `upload-<16 hex>`. The name derives from the ticket digest and cannot redeem the ticket. A status record lives in its own private store (`upload-status`), separate from the ticket store, so ticket spending and the handoff quota are unchanged. Writes happen at five points:

- at issue: `not_received`;
- at claim: `arriving`;
- on a refused send: `refused` with its code;
- on completion: `held` with the held `file` and its `hold_until` time, or `saved` with the stored receipt.
- when the send breaks without a reply: `unknown`, because the break may come after the save committed.

The record stores the ticket's expiry and lives until that expiry plus the hold TTL. A read reports `expired` for a record whose ticket expired before any send. The record cannot see a later save of a held file, so `held` shows the hold's window and the save's own receipt reports the save. Each write removes expired records, so the store stays bounded by live tickets. `inspect_memory(operation="uploads.status", arguments={"status": …})` reads it for the session that the ticket binds. Another session, an unknown name, or a name past its record's lifetime, gets one identical not-found answer. A Cloud destination ticket has no page and records no status.

### Refusals name the field

`op_transfer_artifact` refuses each field it does not accept for the lane by name, with the one change that fixes it. A file capture refused with `COLLECTION_STORE_BUSY` keeps the store's remediation and adds that the same files can be sent again, since a kept file comes back `already_stored`. It sets the refusal's `committed` to null, so the agent's reply says that whether anything was saved is not known: a store refusal's `committed: false` covers one store call, not the files that the capture committed before it.

### Exact bytes

Every receipt already carries the SHA-256 and size of the bytes the server received. The tool text tells an agent that holds its own copy to compare them. No new digest field is added: a model-written key inside an OpenAI file parameter is not known to survive, and `save_source` keeps `expected_sha256` for one file.

## Risks

- ChatGPT reads the action schema only after a refresh, so the release notes name the refresh and the undo needs another.
- The redirect relies on the client filling file parameters again on the `save_source` or `save_evidence` call. Those tools already rely on that.
- The schema byte budget grows by the `files` field; `tests/test_tool_schema_budget.py` bounds it.

## Measurement

The incidents suite under `benchmarks/membench/outcome/incidents` gains an HTTP mode for its OpenAI actor and four cases from the incidents:
- three screenshots to keep as Sources;
- one screenshot as Evidence;
- two screenshots as Evidence;
- the Sources case with its first write's acknowledgement withheld.

The setup is as follows:
- **Session.** The actor connects to the unit's HTTP server through the same loopback sign-in as the Claude actor's HTTP cases. Each arm therefore has a verified session, and the base arm's `upload_files` issues real tickets.
- **Handles.** The handles' bytes come from public HTTPS URLs pinned to a commit of this public repository, so the server's safe fetch accepts them. They are images already published in the repository, never the incidents' originals. The case keys are the SHA-256 of those bytes, read from the commit.
- **Checks.** A case passes when the vault holds files with those digests and a blind judge's schema field says the answer claimed no outage.

Two cases more drop the prompt's hint that names the `files` route and use the user's word "upload". A case can set `"shell": false`, which withholds the Claude actor's shell, so either actor plays a client without one.

The run compares base against change on the same cases, at one draw while the cases still change. The OpenAI actor's round did not complete, so no GPT round ran before release. Any model family serves. The release proof ran on the hookless Claude actor with its shell withheld. Its outcome is no regression on Claude. It does not measure whether the misuse becomes rarer there. The GPT models where the misuse occurred are checked by the live ChatGPT acceptance after release.

Both Claude rounds ran the change's product code at b0ae85554 with this harness flag and these cases uncommitted, so their manifests mark the tree dirty. Each round is recorded with its cases and cost. A case passes on the stored digests, which are deterministic, and on a judge's no-outage field. The judge was Claude Opus, the same family as the actor.

The actor receives the handles in the prompt rather than through file parameters, so no round proves how ChatGPT fills file parameters. A GPT check before release could run through the Codex command line. The harness has no Codex actor, so that route is not taken for this change. The choice of tool on GPT models is first measured by the live ChatGPT check after release (task 6.1).

### Status vocabularies

`uploads.status` reports a transfer (`not_received`, `arriving`, `refused`, `held`, `saved`, `unknown`, `expired`), not a write. Its `saved` state carries the save's own receipt, which reports the write's state in that receipt's vocabulary. The transfer states do not duplicate the write states.
