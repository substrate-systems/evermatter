# Give Markdown originals captured as `.md.bin` their searchable text

## Why

For a few days before captured Markdown originals were stored as `.md.txt`, the capture path stored them under the suffix `.md.bin`. Their Source pages declare no media type and carry no extracted text. Search and recall therefore see only their titles, never their content. The media worker skips them at startup, and `reprocess` refuses them, so nothing in the product repairs them. New captures are correct; only these older pages need a repair.

## What changes

- **A new owner maintenance job, `markdown-originals`.** It runs like `capture-metadata`: a dry run by default that returns a `plan_id`, then a write that names that `plan_id` and a reason. It touches only these pages, never the rest of the vault.
- **What it repairs.** A Source page whose original was stored as `.md.bin` from a `.md` original, and that still needs text: it declares no media type, or it declares `text` but its extraction is pending or failed with no live job. Its original must still be available. A page that the job may not write is counted as skipped, with its reason, never left out of the counts.
- **How it repairs.** It adds `media_type: text` and `extracted_by: pending` to the page and queues one text extraction job. It keeps the stored bytes, the stored name and the page path, so links, the Sources index and every path-keyed row stay valid. It commits through the writer that the media pipeline uses, so search and the worker read the change.
- **What it reports.** Each run reports the pages to repair, the pages skipped with reasons, and, for pages repaired earlier, how many have text, are still pending or failed. A rerun after a crash or a failed extraction repairs what is left, and resets a failed extraction job so that the worker runs it again.
- **What it records.** Before it writes a page, the job adds one line to `markdown-original-repair.jsonl` in the vault's state folder: the page, its identity, the original's hash, the page's hash and its earlier `media_type` and `extracted_by`, or that they were absent. It holds no page text, but it keeps each page's path and the hashes, so a Source erased later still leaves its path and hashes in this file. The originals are never changed.

## Decisions the owner can contest

- **The stored name stays `.md.bin`.** The owner approved storing "each old file under the new name". A Source page's name derives from its stored file name, so a rename moves the append-only page and breaks its links, its references, the Sources index and every path-keyed row. Declaring the media type gives the same result, searchable text, without a move.
- **No undo command.** The approval asked that the old extraction state be recorded per page. The record holds each page's earlier extraction state, which is what a later change would need to undo the two added fields. Nothing undoes them today: Sources are append-only to the general write tools, and a store-mode page cannot be edited by hand. Such an undo would also not remove notes that later work built from the extracted text.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: a Markdown original stored as `.md.bin` receives its searchable text through an owner maintenance job.

## Impact

- **Code:** a new `markdown_original_repair.py`, registered as a maintenance job mode beside `capture-metadata` (dispatcher, operation rows, job flags and the dry-run default in egress).
- **Docs:** one sentence in the shipped skill's `vault-care.md`, and a user note.
- **Operator run:** once, outside an install window. Preview, read the count and sample pages, ask the owner's go with them, write, then rerun the preview to read each repaired page's extraction state.
- **Not included:** `reprocess` still refuses these originals; a rerun of this job is their retry. A user file whose own name ends in `.md.bin` is never matched, because the job needs a page that records a `.md` original.
