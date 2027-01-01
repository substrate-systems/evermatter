<!-- authority:non-specification -->

# Capture an original file

Use original bytes for documents, transcripts and other material that an agent did not author.
Retyping an original can change it silently. A SHA-256 assertion makes an altered copy fail before capture.

## ChatGPT attachments

ChatGPT supplies file handles to `save_source` and `save_evidence` through the top-level `files` argument.
Each handle requires `download_url` and `file_id`; `mime_type` and `file_name` are optional.
The `file_id` correlates the attachment with its receipt. The ID alone cannot fetch bytes; an HTTPS `download_url` provides them.

Evermatter preserves the bytes that the client supplies. A rendered preview or screenshot does not prove custody of the camera original.
Use the original file through a supported handle or the CLI and HTTP upload steps below.
Issuing an upload handoff only permits a transfer; it does not transfer or preserve the file.
Verify the capture receipt and stored SHA-256 before treating the original as preserved.

## HTTP MCP clients

1. Compute the file's SHA-256 in the client process; retain the digest.
2. Call `upload_files` with `lane="source"` and `expected_sha256`; the digest holds the upload. Receive a handoff.
3. Save the returned handoff JSON to a local file; keep its short-lived token private.
4. Run `evermatter attach original.txt --handoff-file handoff.json --root .`; receive a held file handle.
5. Call `save_source` with the returned `file` in `files`, a title, source kind and digest; receive the custody receipt.

The upload handoff uses the current MCP authorization. It needs no separate local client token.
The CLI reads the original under the selected root. The service receives bytes and cannot select a client filesystem path.
An upload only holds bytes temporarily. The later capture receipt proves that the Source was stored.

Handoffs expire within fifteen minutes and permit one upload. One request carries at most the smaller of `EVERMATTER_UPLOAD_MAX_BYTES` and `EVERMATTER_UPLOAD_EDGE_MAX_BYTES` (both default 100 MB).
A larger file, declared with `size_bytes`, is sent in parts up to `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` (default 10 GiB) on a personal server.
The reply's `open`, `send` and `check` lines need a POSIX shell. A client with only a native Windows shell runs `evermatter attach` with the reply as its handoff file.
The issuing authorization must remain active. Another session cannot redeem its held file.
After an upload loses its reply, obtain a fresh handoff; the unused hold expires.

## Sandbox clients

A chat client with a code sandbox and no local `evermatter` install can use the same handoff on a personal server or on Evermatter Cloud.
This covers claude.ai, Claude desktop chat and Cowork. It needs the user's opt-in: code execution on, and the Evermatter host allowed for network access.
It needs no user token.

1. Compute the file's SHA-256 in the sandbox, for example with `sha256sum original.txt`; retain the digest.
2. Call `upload_files` with `lane="source"` and `expected_sha256`; the digest holds the upload. Receive a handoff.
3. Save the returned handoff JSON to `handoff.json` in the sandbox; keep its token private.
4. Run `pip install evermatter`, then `evermatter attach original.txt --handoff-file handoff.json --root .`; receive a held file handle.
5. If the sandbox cannot run that command, send the fallback request below instead; receive the same reply.
6. Call `save_source` with the returned `file` in `files`, a title, source kind and digest; receive the custody receipt.

The fallback request is one multipart `POST` to the handoff's `upload_url`.
It carries the header `Authorization: Bearer <token>` and the form fields `file`, `hold=1` and `lane` (the handoff's lane).
Do not add other fields such as `scope` or `category`; the service refuses them. An installed CLI that predates `--handoff-file` needs the fallback request.
Check the reply before step 6: `state` is `held`, and `hash` and `size` match the file.

The client sets its own attachment limit; use that limit. The handoff's `max_bytes` is the service limit.
A pasted inline image never reaches the sandbox.

## Other clients

Existing client file handles work with `capture_source(files=[...], expected_sha256=...)`, including Cloud handles.
An assertion binds exactly one file. Without files, it describes the exact supplied UTF-8 `content`, including whitespace and line endings.
It never describes the rendered Source page.

A client without a verified login, other than the two under "Local installs", cannot issue upload handoffs.
The refusal tells the agent to send a text file's whole text inline, and that a binary file cannot be kept there.
These clients can still capture an original through a supported client file handle.

## Local installs

Two servers on your own computer take a file without a sign-in: a stdio server that your client starts, and an HTTP server on a loopback address that asks for the service key.

1. Call `save_source` or `save_evidence` with `upload={path}` and the other arguments of the save; receive `send` with an address on this computer.
2. Send the file with the upload block. The file is saved as it arrives, with the arguments of that call.

Only a save call takes a file here. `upload_files`, a REST call and a folder import do not.
One file goes in one request, up to the reply's `max_bytes`. These servers take no larger file in parts.
A client that signs in to the same HTTP server with its own local token sends to the same address. Its login also allows `upload_files` and files in parts.

A stdio server opens a port on `127.0.0.1` with the first upload and closes it after the last one. Without an open upload it listens on no port.
A busy memory answers differently on the two servers. The HTTP server holds the file for one hour, and the same save with the returned handle stores it. The stdio server keeps nothing and says so; the same upload can then be sent again. When a stdio server cannot tell whether the save was written, it says that, and `uploads.status` settles it.
A stdio server cannot save when another process runs the store of the vault. It then refuses the save and issues no upload.
A new service key ends the uploads that the key before it opened.

What stays exposed on your computer:

- Any program on the computer can connect to the address while it is open. Without the upload's ticket it gets a refusal.
- On a shared computer, another user may be able to read the ticket in the list of running commands while the send runs. With it, they can add one file in place of yours and read the title and place of the page it is stored on. Your own send then finds the upload used, or the port of a stdio server closed, while the upload's status says "saved". Your file is kept only when the hash in that status is your file's.
- Any program on the computer can also keep all connections of a stdio server's port busy, so that no file gets through until it stops.
- After the port is closed, another program can open the same port. A send that starts later would then give that program the file.

When a stdio server ends with an upload open, the upload's status says so, and the save is called again.
If a sandbox blocks addresses on this computer, allow the send command outside the sandbox. Otherwise the file is not kept.

## Evermatter Cloud

A Cloud cell configured for gateway upload handoffs uses the same steps and descriptor fields.
Its token starts with `exomem-cloud-upload:v1:`, and its `upload_url` is the Cloud gateway's `/upload` endpoint.
The gateway checks that the issuing login is still current before it reads any bytes.
Only that login can capture the held file. Treat the token as private, as on a personal server.

On a cell without this configuration, `upload_files` is not offered. Use a supported client file handle instead.
On Cloud, `upload_files` prepares held uploads only. It does not issue download links.

## Signed document containers

Capture an ASiC-E `.asice` file through the same original-file interfaces.
Evermatter preserves the container unchanged and gives each supported DOCX or PDF payload its own unchanged original and searchable companion.
The initial container and payloads publish together. Each payload records the container's path and SHA-256, its member path, and its own SHA-256 and size.
Use `download_files(pages=[path])` to retrieve each exact original through the existing download interface.

Structural inspection does not verify signatures, certificates, signer identity or trust.
The companion and capture receipt report `signature_verification: not_verified`, including when signature material is malformed.
Document extraction uses the existing media jobs and complete text parts. Missing extraction software leaves the originals intact with an actionable processing state.

Unsafe archives, corrupt members, unsupported payload types or exceeded limits retain the unchanged container without publishing partial payloads.
The `document_container` result reports `inspection_state`, a reason and `next_action`.
A failed inspection reports an unknown supported-payload count, never a claim that the archive contains zero documents.
Inspection permits at most 1,024 ZIP entries, 64 document payloads and 256 MiB of expanded bytes, within the shared ZIP limits.

A payload and its text parts inherit the container's current access restrictions.
Changing the container's restrictions also changes payload search, reads and original downloads.
Explicit raw protection covers the entire payload subtree.

1. For an older opaque container, call `manage_memory(operation="media.process", arguments={"path": container_path})`; receive payload custody and processing states.
2. After fixing a processing failure, call `manage_memory(operation="media.retry", arguments={"path": container_path})`; reuse the preserved originals.
3. For completed payloads needing new extraction, call `manage_memory(operation="media.reprocess", arguments={"path": payload_path})`; retain previous text until replacement succeeds.

Repeated preservation returns `already_stored` without changing companions or repairing missing payloads.
Explicit processing creates missing payload pairs and can restore missing provenance only when existing bytes match exactly.
Conflicting bytes or provenance require restoration of the exact original or custody companion before processing can continue.
No automatic migration inspects older opaque containers.

## Correct an earlier Source

1. Read the predecessor with `follow_corrections=false`; retain its canonical reference and `content_hash`.
2. Capture the corrected original with `correction={"supersedes": reference, "expected_hash": hash, "reason": reason}`; receive its new identity.
3. Read the earlier reference normally; receive the current Source and its resolution envelope.

The earlier Source and original remain unchanged. A correction adds a new Source and an immutable receipt.
Compiled citations retain their authored identities; current reads and compilation resolve the correction chain.
Use `follow_corrections=false` to inspect a historical page. Exact unit reads and explicit artifact downloads remain exact.
Correct the current successor to reverse a correction. Never overwrite or delete the earlier original or its correction receipt.
