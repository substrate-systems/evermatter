# Proposal

## Why

An agent on the person's own device can fetch a video with the person's own downloader. Evermatter then has no single command that files that copy.

`evermatter save <link>` files only media that Evermatter downloads itself. The shipped `link-providers` pack lets it download only for providers whose terms allow that. For every other link, the command keeps the link and a note.

The agent's other route is a sequence of MCP calls: `upload_files`, an attach, then `save_source` with a hand-built `options.link`. The tool text does not describe it, and a wrong step fails late.

The pack governs what Evermatter downloads. It does not govern what a person files from their own device.

## What Changes

- Add `evermatter save <link> --file <path> [--info <metadata file>]`. The command makes no request to the link's site. It files the given file through the held resumable upload, the pre-check and the link record of `add-link-capture`.
- Build the link record from the metadata file that the person's own downloader wrote. The command uses the mapping that the download path already uses, and refuses metadata that belongs to another item.
- Keep the post's comments. The command reduces them on the device, files them once as an Evidence file, and the Source records that file in a new pointer field `discussion`.
- Send `raw_protection` unless the metadata states that the item is public or unlisted.
- Add one setting on the service for the largest number of comments kept. `sources.by_url` reports it, as it reports the upload limit.
- Add skill text for agents that have a shell on the person's own device.

## Capabilities

### Modified Capabilities

- `link-capture`: this change adds requirements and changes none. The capability reaches the canonical specs when `add-link-capture` archives. This change archives after it.

The change references these requirements of `add-link-capture` by name: "A link record sets the Source fields", "A read-only operation finds a link that is already saved", "The command checks the container of the file", "Every step is bounded and a rerun resumes", "Device-side data stays private", "The first output line states the outcome", "The provider pack holds the policy and the command applies it" and "The post description is inert body text".

## Impact

- **Code:**
  - `link_save.py` and `__main__.py` (the two options and the new path);
  - `sources_by_url.py` (the comment limit in the reply);
  - `commands.py` (one `discussion` option of the Source capture);
  - one entry in `vocabulary/packs/core/page-fields.yaml`;
  - the scaffold skill text, its generated copies and one user note.
- **Load:** one extra Evidence write for each saved link that has comments. The write is bounded by the comment limit and the upload limit. Nothing polls, and no query runs for each item.
- **No new dependency, credential type or tool.**

## Non-goals

- Evermatter downloading from a provider whose row keeps only the link.
- Evermatter Cloud.
- Refreshing a saved discussion. Sources are append-only, and a saved link stops with "already saved".
- An MCP `save_link` tool.
- A change to the seven keys of the link record, or to a `link-providers` row.
- A cookie export or a sign-in to a membership platform.
