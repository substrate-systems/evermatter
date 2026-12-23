# Durable references

New governed pages and evidence sidecars carry an immutable `evermatter_id`, and
write responses name the page by its `title` and a short `id`, and search hits
carry the same `title` and `id` with a canonical `evermatter://memory/<uuid>` reference
(`detail="full"` adds the vault path). Older pages carry a legacy identity key, and older references
begin with a legacy scheme; both are read, so keep what a page already holds. Every tool that takes a
page path also takes a title or that `id`. In normal user-facing prose, show the
note title by default and do not expose the raw canonical ref by default. Add the
current vault-relative path (`read_page` returns it, and `detail="full"` shows
it under `diagnostics`) for clarity or disambiguation; if the title is missing or
unusable, use the path or file name as the visible fallback.

Keep the canonical ref for tool arguments, durable machine state, and
machine-readable automation so identity survives moves and renames. Show the
raw ref only when the user explicitly asks for it or the identifier itself is
being inspected or debugged. Do not embed the canonical ref as a Markdown link
target; use a plain title-first citation. Never invent, copy, or edit an
`evermatter_id` or a legacy identity key by hand.

Legacy pages are not rewritten automatically. To add IDs, first run
`inspect_memory(operation="maintenance.backfill_ids")` in its default dry-run mode, inspect the
proposed files, and write only after explicit confirmation with `dry_run=false`. A remote
write starts a maintenance job with the preview's `plan_id` and a `why` ([vault care](vault-care.md)).
Duplicate or malformed IDs are audit findings; do not guess which duplicate a
reference means.
