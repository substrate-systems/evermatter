## Why

A person talks about somebody or some work that Evermatter knows, and shows a file. The assistant keeps the file, but nothing links the file to the page of that person or work. Whoever opens that page later does not find the file, and the file does not say what it is about.

An assistant can write such a link today, but only with a second call that changes another page. Nothing in the save asks for it.

## What Changes

- Give `save_source` and `save_evidence` one optional field, `belongs_to`: the pages that the saved files are about.
- Write the links on the file's own page, in the same write that creates it. The other pages stay as they are, and their link lists show the file.
- Accept only an exact name. A name that fits no page, or several pages, links nothing.
- Keep the file in every such case. The reply names what was linked and what was not, and how to link it later.
- Check the names of an upload before the file is sent, and once more when it arrives.
- Keep the links when the file's page is drawn again, moved or corrected, and when a named page moves.
- Say on a page read what an empty `cited_by` counted, so that a page with a linked file does not read as unused.
- Show a link only as far as the caller may see both pages.

A file that is stored already gains no link, and files from before this change are not touched.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attachment-source-ingestion`: owns the field, the name rule, the replies, the upload rule, the life of a link and what a restricted caller learns.
- `page-field-registry`: lists the shipped pointer fields, now with `belongs_to`.
- `durable-source-capture`: says what a correction does with `belongs_to`.
- `get-payload-shape`: owns the sentence beside an empty `cited_by`.

## Impact

- **Code, writing:** both save tools, the page writers for Sources and Evidence, and the upload ticket with its arrival.
- **Code, reading:** the shortened outcome of a waiting save, the page read and the read engine.
- **Store:** no new table, no store version, and nothing is derived again.
- **Replies:** a save without `belongs_to` answers as before. A page read changes only where `cited_by` is empty.
- **Tool texts:** both save tools grow, so the shared size limit of the tool texts rises once.
- **Order:** the engine and the Python page read change in one pull request (see `design.md`, "Order").
- **Not in this change:** `upload_files`, links of earlier files, and relations in the graph.
