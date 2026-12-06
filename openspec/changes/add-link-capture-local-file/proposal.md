# Proposal

## Why

An agent on the person's own device can fetch a video with the person's own downloader. Evermatter then has no single command that files that copy.

`evermatter save <link>` files only media that Evermatter downloads itself. The shipped `link-providers` pack lets it download only for providers whose terms allow that. For every other link, the command keeps the link and a note.

The agent's other route is a sequence of MCP calls: `upload_files`, an attach, then `save_source` with a hand-built `options.link`. The tool text does not describe it, and a wrong step fails late.

The pack governs what Evermatter downloads. It does not govern what a person files from their own device.

## What Changes

- Add `evermatter save <link> --file <path> [--info <metadata file>] [--kind <slug>]`. The command makes no request to the link's site. It files the given file through the held resumable upload, the pre-check and the link record of `add-link-capture`. It needs the `[link]` extra.
- Build the link record from the metadata file that the person's own downloader wrote. The command uses the mapping that the download path uses, and refuses metadata that belongs to another item. The address comes from the matched row, else from the checked `webpage_url`, so every spelling of one item files under one address.
- Stop `--file` only for an earlier Source that keeps an original, or that already keeps the same bytes. A link-only note does not stop it, and the earlier note stays.
- Keep the post's comments, when the metadata file holds them. The command reduces them on the device and files them once as an Evidence file. The Source records that file in a new pointer field `discussion`. A reader reaches the comments through the dataset card and `query_dataset`; recall does not search them.
- Send `raw_protection` unless the metadata states the availability `public`.
- Add three service settings: the largest number of comments kept, and the Evidence scope and category of a discussion. `sources.by_url` reports them, as it reports the upload limit, and one boolean for each Source that says whether it keeps an original.
- Document `options.link` and `options.discussion` in the tool text of `save_source`.
- Add skill text for agents that have a shell on the person's own device.

## Capabilities

### Modified Capabilities

- `link-capture`: this change adds requirements and modifies four of `add-link-capture`. The capability reaches the canonical specs when `add-link-capture` archives. This change archives after it.

### Interaction with add-link-capture

Four requirements of `add-link-capture` say things that are wrong for a file that the person gives. This change modifies each, so that its text scopes to the download path and names `--file` as the exception:

- "A link that keeps only the link saves a note": a file the person gives is filed whatever the row keeps.
- "Device-side data stays private": the reduced discussion also leaves the device with `--file`.
- "The command checks the container of the file": with `--file`, the command detects a transport stream and remuxes nothing.
- "A read-only operation finds a link that is already saved": a match stops a download. For `--file`, only a match that keeps an original stops it. Bytes dedupe by hash, except a raw-protected capture.

The modified blocks hold the full text of each requirement as `add-link-capture` writes it today. The strict gate accepts them while `add-link-capture` is unarchived, and notes that `openspec archive` would refuse them until the canonical `link-capture` spec exists. So `add-link-capture` archives first, and this change archives after it, with its delta refreshed against the canonical text. The open task 6.1 of `add-link-capture`, a real-video acceptance, blocks that archive today (see task 4.2). With that order, the canonical text is consistent: the four requirements read as scoped, and the added requirements follow them.

This change also references five requirements of `add-link-capture` and changes none of them:

- "A link record sets the Source fields"
- "Every step is bounded and a rerun resumes"
- "The first output line states the outcome"
- "The provider pack holds the policy and the command applies it"
- "The post description is inert body text"

## Impact

- **Code:**
  - `link_save.py` and `__main__.py` (the new options and the new path);
  - `sources_by_url.py` and `duplicates.py` (the original flag, the hash lookup and the three settings in the reply);
  - `commands.py` (one `discussion` option of the Source capture);
  - one entry in `vocabulary/packs/core/page-fields.yaml`;
  - the tool text of `save_source`, the scaffold skill text, its generated copies and one user note.
- **Load:** one extra Evidence write for each saved link that has comments. The write is bounded by the comment limit. The pre-check gains one indexed lookup by hash. Nothing polls, and no query runs for each item.
- **No new dependency, credential type or tool.**

## Non-goals

- Evermatter downloading from a provider whose row keeps only the link.
- Evermatter Cloud.
- Refreshing a saved discussion. Sources are append-only, and a saved link stops with "already saved".
- Adding a pointer to an existing Source. A pointer on an append-only page needs a curation step that the person confirms.
- An MCP `save_link` tool.
- A change to the seven keys of the link record, or to a `link-providers` row.
- A cookie export or a sign-in to a membership platform.
