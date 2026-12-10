# Tasks

## 1. Sign-in from the command line

- [x] 1.1 Verify that a personal service accepts the CLI registering with a loopback redirect. The proxy sets no redirect allow-list (`src/exomem/server_auth.py:426`). Add one only if the check fails. Verify: the CLI signs in once against a personal service started in a test home.
- [x] 1.2 Add a 0600 CLI token file and `evermatter auth sign-out`, which revokes the token at the service's `/revoke` endpoint and deletes the file. Verify: after sign-out, the file is gone and the service refuses the token.

## 2. Registries

- [x] 2.1 Add the `link-providers` pack with the membership-platform row and the fallback row, and one function that reads it. Verify: the registry loads and refuses a second fallback.
- [x] 2.2 Add `link_provider`, `provider_id`, `published` and `uploader` to `page-fields.yaml`, with the closed `source: link` and its `link:` attribute in `page_fields.py`. Verify: the registry loads them and an overlay cannot add a provenance entry.

## 3. Service

- [x] 3.1 Add the `link` record to `save_source`: validate its seven keys and write the provenance fields. Verify: a record with an unknown key is refused and a valid one writes the fields.
- [x] 3.2 Write the record's `description` into the Source body as inert text, up to the service's text-content limit. Verify: a description that holds an instruction is stored unchanged, and an over-limit one is refused.
- [x] 3.3 Let a resumable Source ticket hold the file on arrival. `save_source` redeems the held handle with the title, url, kind, link record, transcript, description and raw protection. Verify: a resumed upload ends as a held handle, and one `save_source` call stores the Source with every field.
- [x] 3.4 Accept supplied transcriptions for file Sources, through the Evidence validator. Verify: a supplied caption text is stored with `extracted_by: client-transcription`, and a Source without one stays `pending`.
- [x] 3.5 Add the read-only `inspect_memory` operation `sources.by_url`, with the owner-only match and the upload cap. Verify: a raw-protected Source is found for the owner and not for another caller.

## 4. Command

- [x] 4.1 Add `evermatter save` behind the `link` extra: policy, pre-check, resolve, download, remux, send, save, resume and clean up. It sends `raw_protection` when a browser login was used. Verify: a local test service and a stub resolver run the whole path, including a rerun that says "already saved".
- [x] 4.2 Add one test on the privacy boundary. Verify: no signed URL, cookie or resolver log reaches output, logs or the service.

## 5. Guidance

- [x] 5.1 Add skill text to the scaffold `_Schema/references/tools.md` and to the ingest workflow skill, with install lines pinned by `<exomem-release>`. Add one file under `user-notes/`. Verify: the scaffold no-leak test passes.

## 6. Acceptance and closure

- [ ] 6.1 Run the acceptance on a real video post behind a browser login. Verify: the Source holds the original, the provider link, the publish date and a transcript. A rerun says "already saved". An interrupted upload resumes. Deferred by the owner and tracked outside this change, so the shipped code could archive.
- [x] 6.2 Archive this change with `openspec archive` when it ships. Verify: the strict gate passes before and after.
