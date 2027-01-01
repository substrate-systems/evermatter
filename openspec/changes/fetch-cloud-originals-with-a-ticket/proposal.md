## Why

An assistant on Evermatter Cloud cannot fetch a saved original on its own. `download_files` returns a `link` that needs the person's signed-in browser. The skill's `cloud download` command needs a browser on the same computer as the shell. An assistant in a remote sandbox has neither, so it cannot read, check or attach a file that the person already saved.

Uploads do not have this gap: the reply returns an address and a short-lived ticket, and the skill's own block sends the file. This change gives downloads the same shape.

## What Changes

- **The reply.** On a Cloud cell, `download_files` returns `fetch: {url, ticket, valid_for_seconds}` for each file, beside the existing `link`.
- **The ticket.** It opens one file of one login for up to 15 minutes. The cell makes it from a key that the gateway sends with each MCP request. The gateway checks it without any stored state.
- **The block.** The packaged block gains one download branch. It fetches the file and keeps it only when its SHA-256 equals the reply's.
- **The skill.** The block replaces the pinned `cloud download` command in the skill's text. The `cloud download` command itself stays and does not change.
- **Clients without a shell** give the person the `link`, as today. The listed Claude edition ships no block, so it uses only the `link`.
- **One shared fixture**, `cloud-download-ticket-v1.json`, pins the wire contract. Both repositories test it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cloud-media-store`: "Owners retrieve originals only with their own authority" admits the agent ticket. It forbade "another bearer link" in a tool result.
- `client-artifact-preservation`: the reply carries `fetch`; the block downloads; the skill's download text uses the block; six requirements that spoke of uploads or of a missing link are brought into line.
- `cloud-plugin-distribution`: the listed Claude edition ignores `fetch`.

## Impact

- **Evermatter:** `cloud_origin.py`, the Cloud branch of `transfer_artifact` in `commands.py`, the description of `download_files` in `public_tools.py`, `upload_block.py`, the `upload-block.md` and `tools.md` references, `directory_edition.py`, `infra/contracts/`.
- **Substrate:** the change of the same name specifies the gateway. It points to this change's `design.md` for the wire contract.
- **Order.** The gateway ships first, then the cells, then the plugin. Each half-deployed state falls back to the `link` (design, "Half-deployed states").
- **Archive order.** This change archives after `route-attachments-on-upload`, `add-cloud-media-store` and `return-upload-values-not-commands`, because it modifies requirements that those changes add.
- **No migration.** The change stores nothing.

## Non-goals

- Files inside a chat client's own attachment system, and MCP resources from a Cloud cell.
- Resuming a cut download. A rerun starts again.
- Any change to the personal server's downloads, to the browser link or to `evermatter cloud download`.
