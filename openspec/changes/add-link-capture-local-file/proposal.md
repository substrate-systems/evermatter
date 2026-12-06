# Proposal

## Why

A person, or an agent on the person's own device, can hold a video that the person's own downloader fetched. Evermatter then has no single command that files that copy with its link.

`evermatter save <link>` files only media that Evermatter downloads itself. The shipped `link-providers` pack decides by each row's `keeps` value: `original` downloads the media, and `link` saves the link and the person's note only. A link with no row of its own takes the fallback row, which keeps `link`.

The agent's other route is a sequence of MCP calls: `upload_files`, an attach, then `save_source` with a hand-built `options.link`. The tool text does not describe it, and a wrong step fails late.

The pack governs what Evermatter downloads. It does not govern what a person files from their own device. This change is the filing path for a file that the person or their agent already holds. Downloading inside Evermatter for a provider whose row keeps only the link belongs to a separate, later change.

## What Changes

- Add `evermatter save <link> --file <path> [--info <metadata file>] [--kind <slug>]`. The command makes no request to the link's site. It files the given file through the held resumable upload, the pre-check and the link record of `add-link-capture`. It needs the `[link]` extra.
- Build the link record from the metadata file that the person's own downloader wrote. The command uses the mapping that the download path uses, and refuses metadata that belongs to another item. The address comes from the matched row, else from the checked `webpage_url`. The metadata ties to the link when its id and page address agree with the link's. A short share link whose id names no item is refused, and the message names the post's full address. When no id group exists and nothing ties the file, the command ignores the whole file.
- Stop `--file` only for an earlier Source that keeps an original, or that already keeps the same bytes. A link-only note does not stop it, and the earlier note stays.
- Ask the pre-check again without `sha256` when a service older than the command refuses that argument, and say that the byte check was lost. Any other refusal stops the command.
- Keep the post's comments, when the metadata file holds them. The command reduces them on the device and files them once as an Evidence file. The Source records that file in a new pointer field `discussion`. A reader reaches the comments through the dataset card and `dataset.query`; recall does not search them.
- Send `raw_protection` unless the metadata states the availability `public`.
- Add three service settings: the largest number of comments kept, and the Evidence scope and category of a discussion. `sources.by_url` reports them, as it reports the upload limit, and one boolean for each Source that says whether it keeps an original.
- Document `options.link` in the tool text of `save_source`. `options.discussion` stays out of the tool text: only `evermatter save` builds its page.
- Add skill text for agents that have a shell on the person's own device. It covers filing a file that the person already holds, with its metadata file when they have one. It tells the agent to run no downloader.

## Capabilities

### Modified Capabilities

- `link-capture`: `add-link-capture` is archived (63dc73d27e), so the canonical spec holds its requirements. This change adds requirements to it and modifies five of them.

### Interaction with the canonical link-capture spec

Five canonical requirements say things that are wrong for a file that the person gives. This change modifies each, so that its text scopes to the download path and names `--file` as the exception:

- "Links are fetched on the person's device": with `--file`, the command resolves and downloads nothing and makes no request to the link's site.
- "A link that keeps only the link saves a note": a file the person gives is filed whatever the row keeps.
- "Device-side data stays private": the reduced discussion also leaves the device with `--file`.
- "The command checks the container of the file": with `--file`, the command detects a transport stream and remuxes nothing.
- "A read-only operation finds a link that is already saved": a match stops a download. For `--file`, only a match that keeps an original stops it. Bytes dedupe by hash, except a raw-protected capture.

The modified blocks hold the full text of each requirement in the canonical spec plus only the scoping above, and the delta is already refreshed against it. The 500-character limit on a requirement leaves no room for the raw-protected exception in the last block, so its scenario and the added requirement on identical bytes carry it. This change archives with `openspec archive` once its own remaining tasks are done.

This change also references five canonical requirements and changes none of them:

- "A link record sets the Source fields"
- "Every step is bounded and a rerun resumes"
- "The first output line states the outcome"
- "The provider pack holds the policy and the command applies it"
- "The post description is inert body text"

## Impact

- **Code:**
  - `link_save.py` and `__main__.py` (the new options and the new path);
  - `link_discussion.py` (new: the comment reducer);
  - `link_providers.py` (the kind of a matched row), `link_record.py` (the check of a `discussion` path) and `add.py` with `commands.py` (one `discussion` option of the Source capture);
  - `sources_by_url.py` (the original flag, the hash lookup and the three settings in the reply);
  - one entry in `vocabulary/packs/core/page-fields.yaml`;
  - the tool text of `save_source` in `public_tools.py`, the scaffold skill text, its generated copies and one user note.
- **Load:** one extra Evidence write for each saved link that has comments. The write is bounded by the comment limit. The pre-check gains one indexed lookup by hash and a read of each candidate page; it reads no stored original. Nothing polls, and no query runs for each item.
- **No new dependency, credential type or tool.**

## Non-goals

- Evermatter downloading from a provider whose row keeps only the link. A separate, later change owns it.
- Comments on the download path. For now only a `--file` save files comments, from a metadata file that the person holds. The download path gains them with the later change that owns downloading for providers whose row keeps only the link.
- Evermatter Cloud.
- Refreshing a saved discussion. Sources are append-only, and a saved link stops with "already saved".
- Adding a pointer to an existing Source. A pointer on an append-only page needs a curation step that the person confirms.
- An MCP `save_link` tool.
- A change to the seven keys of the link record, or to a `link-providers` row.
- A cookie export or a sign-in to a membership platform.
