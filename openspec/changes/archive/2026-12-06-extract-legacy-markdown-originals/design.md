# Design: extract legacy `.md.bin` Markdown originals

## Context

Between two capture changes, a captured `.md` original was stored as `<name>.md.bin`, with a Source page named `<name>.md.bin.md`. The page records `original_filename` ending `.md`, `evidence_file` naming the `.md.bin` file, and no `media_type` or `extracted_by`. The worker classifies a page by its declared media type first and only then by its name. A `.bin` name classifies as nothing, so the startup scan skips these pages, and reconcile and reprocess refuse them as unsupported media. New captures store `.md.txt` and declare text with extraction pending.

The affected set is closed: the capture path no longer writes `.md.bin`.

## Decision 1: declare the media type in place and queue a text job

The job adds `media_type: text` and `extracted_by: pending` to each page and queues one text extraction job. The worker trusts the page's media type and decodes the stored bytes whatever their name, so it extracts these files the way it extracts a new capture.

Rejected:

- **Rename `.md.bin` to `.md.txt`.** A Source page's name derives from its stored file name. A rename moves an append-only Source page and breaks its links, its `ingested_into` references, the Sources index and log lines, every path-keyed row, raw protection and adoption receipts.
- **Teach the registry that `.md.bin` is text.** Reconciliation would pick these pages up by itself at every startup, and it would extract real user files whose own name ends in `.md.bin`. The repair must be previewed and run once.

## Decision 2: a dedicated job mode, not the audit `fix`

The audit `fix` applies every safe rewrite in the vault under one `plan_id`, and it cannot be limited to one category. On the owner's vault it would apply whatever else is pending, beyond the approved single run. A dedicated mode, modelled on `capture-metadata`, previews and writes only these pages and commits them through the media pipeline's writer. It adds no check to the default audit, so other vaults pay nothing for a closed set.

## How the pages are found

In store mode, the job selects candidate paths from the store by the `.md.bin.md` suffix, then reads only those pages. In file mode, it walks Source pages and filters on the name before it parses. A candidate is repairable when all of these hold:

- it owns its `evidence_file`, which names a `.md.bin` file;
- its `original_filename` ends in `.md`;
- it declares no `media_type`; or it declares `text` with extraction pending or failed and no live job, which covers a crash between commit and queue and a failed extraction. A live job is one whose row is pending, running or blocked; a failed row is not live;
- its original is available, by the same test that the worker's startup scan uses.

A candidate that the job may not write, because its tier is read-only or excluded, is counted as `skipped` with its reason. The `.md.bin` suffix is a closed historical naming rule, kept in code with a one-line reason, not vocabulary.

## Commit, queue and record

For each chunk, the job first appends one record line per page with the page's identity, its hash and its earlier `media_type` and `extracted_by` (or that they were absent), then commits the chunk in a short hold through the media pipeline's writer, as `capture-metadata` does, then marks those record lines committed and queues one text job per page. For a page whose job row failed, it resets that row for the page's binary, as the media job store's retry of failed rows does, instead of adding a row the store would merge into the failed one. A crash after the commit leaves a record line that is not marked committed; the next run reads the page's current state, marks the line, and queues or resets the job. A page whose queue step did not run stays repairable by the second clause above, so a rerun finishes it.

## What a run reports

`to_repair`, `skipped` by reason, and, for pages that carry a record line, committed or not, the counts of `extracted`, `pending` and `failed` by their current `extracted_by`. The preview after the write is the proof that every repaired page reached text.

## Scale

Store mode reads only the candidate pages. File mode filters names before parsing. The job adds one job row per repaired page, bounded by the closed legacy set, and it runs only when the owner starts it.
