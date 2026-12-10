# Proposal

## Why

A person who finds a video behind a login has no way to keep it. Evermatter saves files, text and pages that the person hands over. It cannot take a link, fetch the media, and keep the original, its provider link, its publish date and a transcript.

The first case is a paid video post on a membership platform. The video needs the person's login, so the fetch must run where that login lives. The service must not receive the person's cookies.

## What Changes

- Add `evermatter save <link>`, an optional command from the `evermatter[link]` extra. It resolves and downloads the media with yt-dlp on the person's own device, using the person's browser login. No cookie leaves the device.
- The command applies the provider policy. It sends the downloaded file through the existing upload tickets, then calls `save_source`. It signs in to a personal service as an ordinary OAuth MCP client and keeps a revocable 0600 token file.
- `save_source` accepts a `link` record with seven fixed keys. The service validates it and writes the Source fields and the post description.
- Add a vocabulary pack `link-providers`. A closed attribute of each row says whether the command keeps the original or the link only. One row is the fallback. No provider list lives in code.
- Add four provenance fields to the page-field registry: `link_provider`, `provider_id`, `published` and `uploader`.
- Let `save_source` take supplied transcriptions for file Sources. The publisher's caption track becomes the transcript. Without one, the media worker transcribes the Source.
- Add one read-only `inspect_memory` operation, `sources.by_url`. The command uses it to stop on a link that is already saved.
- Let a resumable Source ticket hold the file on arrival, so `save_source` can redeem it with every field.

## Capabilities

### New Capabilities

- `link-capture`: the command, the link record, the provider pack, supplied transcripts, the pre-check and the device-side privacy boundary.

### Modified Capabilities

- `client-artifact-preservation`: a held Source request may use a resumable upload, and that upload ends as a held handle.
- `page-field-registry`: an added requirement for the closed provenance `source: link`. It adds a requirement and leaves the existing one unchanged, because the active change `import-app-exports` also modifies that one.

## Impact

- **Code:**
  - a new CLI module and its token file;
  - `__main__.py` (command and sign-out);
  - `upload_handoff.py` and `server_transfer.py` (held resumable tickets);
  - `public_tools.py` and the capture leaf (`link` record, transcriptions);
  - `duplicates.py`, `public_surface.py` and `page_fields.py`;
  - a new pack under `vocabulary/packs/core/`;
  - the scaffold skill text and one user note.
- **Dependencies:** `yt-dlp` and `av` in the `link` extra only. yt-dlp has a minimum version.
- **Load:** one indexed lookup and one ordinary upload for each save.
- **No model, no new service and no new credential type.**

## Non-goals

These stay out of this change and follow as later changes:

- Evermatter Cloud. Cloud has no speech engine yet and its tickets are not resumable, so it stops at 100 MiB for each file. Storing paid content that the platform serves to many tenants is a product decision.
- Saving a link again with `--again`. A saved link stops with "already saved".
- A `save_link` tool for agents that have no shell.
- A paste box in Home.
- A browser extension for articles.
- The video-platform metadata cache, and that platform's link-only row. That row never downloads video, audio or third-party captions.
- Podcasts and direct file links fetched by the service through the hardened fetcher.
- Post attachments, through gallery-dl as a separate process (GPL-2.0).
- Provider rows from a vault overlay. This slice reads the shipped pack only.
