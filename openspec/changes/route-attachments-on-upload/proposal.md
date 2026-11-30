## Why

Agents that hold an attachment as a file handle call `upload_files`, because its name says upload. `upload_files` then returns only a send step that runs `curl` from the client. A client whose sandbox has a shell but no network cannot run that step. The send fails before any HTTP status, and agents report this as an Evermatter outage. The server can already fetch file handles itself, but only `save_source` and `save_evidence` accept them. The `download_files` reply has the same gap in the other direction: it returns a link with no outcome, so an agent in such a sandbox may try to fetch the link itself and report an outage.

## What Changes

- `upload_files` accepts `files`, declared as OpenAI file parameters, so a client that holds attachments reaches the server-side fetch from the tool agents pick.
  - Evidence with `scope` and `category` saves the files through the same route as `save_evidence`, with the same receipt.
  - Any other call with `files` is refused before any fetch. The outcome names `save_source` with a title or `save_evidence` with `scope` and `category`, with the same `files`.
- The handoff reply and the tool text lead with that routing. They say that the call reached Evermatter, so a failed name lookup from the client's sandbox does not show an outage.
- Each `INVALID_MODE` refusal of `upload_files` names the field that was passed and the change that fixes it.
- A file capture refused with `COLLECTION_STORE_BUSY` and `committed: false` says that nothing was saved and that the same files can be sent again.
- The `download_files` reply leads with an outcome for its delivery: the person opens an HTTPS link, a Cloud cell's command runs on a computer with network, or the agent reads an MCP resource. It gives each original's size and SHA-256, counts and names refused pages, and says that a failed lookup from the client's sandbox does not show an outage.
- `inspect_memory` gains `uploads.status`. It reports whether a page ticket's file has been received, is arriving, was refused, is held or was saved, by a public status name that the ticket reply returns.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation`: `upload_files` takes file handles and routes them, reports page-ticket status, and its refusals and handoff text name the client's network instead of the server. The `download_files` reply says who opens each delivery and shows refused pages.

## Impact

The change touches `public_tools.py`, `commands.py` (`op_transfer_artifact`), `upload_handoff.py`, `server_transfer.py`, `artifact_recovery.py`, the tool guide and the scaffold skill. It adds no tool, fetcher or endpoint. `upload_files` stays the transport helper for clients without file handles. ChatGPT needs an action-schema refresh after release. Durable receipts for a pending or partial file batch stay with `unify-durable-write-receipts`.
