## ADDED Requirements

### Requirement: A Markdown original stored as `.md.bin` can receive its text

An owner maintenance job SHALL give a Source page whose original an earlier release stored as `.md.bin` from a `.md` original the `text` media type with extraction pending. It SHALL preview before it writes, keep the stored bytes, name and page path, record each page's earlier extraction state, and count pages it may not write as skipped with a reason.

#### Scenario: A Markdown original captured under the old `.md.bin` suffix

- **WHEN** the owner previews the `markdown-originals` job on a vault that holds a Source page whose original was stored as `.md.bin` from a `.md` original, with no media type
- **THEN** the preview lists the page to repair and changes nothing
- **AND** the write with that preview's `plan_id` declares the `text` media type with extraction pending, keeps the stored bytes, name and page path, queues its text extraction and records the page's earlier extraction state
- **AND** a preview after the worker drains reports the page as extracted
