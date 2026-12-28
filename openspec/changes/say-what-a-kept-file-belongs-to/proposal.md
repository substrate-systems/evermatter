## Why

A person talks about somebody or some work that Evermatter knows, and shows a file. The assistant keeps the file, but nothing links the file to the page of that person or work. Whoever opens that page later does not find the file, and the file does not say what it is about.

An assistant can write such a link today, but only with a second call that changes another page. The replies to some saves ask for that call: the answer to an uploaded picture, and the reply to a Source that may be the current state of something. No save writes the link itself.

## What Changes

- Give `save_source` and `save_evidence` one optional field, `belongs_to`: the pages that the saved files are about.
- Write the links on the file's own page, in the same write that creates it. The other pages stay as they are, and their link lists show the file.
- Accept only an exact name. A name that fits no page, or several pages, links nothing.
- Keep the file in every such case. The reply names what was linked and what was not, and how to link it later.
- Check the names of an upload before the file is sent, and once more when it arrives.
- Keep the links when the file's page is drawn again, moved or corrected, and when a named page moves.
- Show a link only as far as the caller may see both pages.
- Ask for the meaning of every uploaded picture. Until now the answer to an upload asked for it only when the picture was kept as a Source. It now asks for a picture kept as Evidence too, whether the call names pages or not.

A file that is stored already gains no link, and files from before this change are not touched.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attachment-source-ingestion`: owns the field, the name rule, the replies, the upload rule, the life of a link and what a restricted caller learns.
- `page-field-registry`: lists the shipped pointer fields, now with `belongs_to`.
- `durable-source-capture`: says what a correction does with `belongs_to`.

## Impact

- **Code, writing:** both save tools, the page writers for Sources and Evidence, and the upload ticket with its arrival.
- **Code, reading:** the shortened outcome of a waiting save.
- **Store:** no new table, no store version, and nothing is derived again.
- **Replies:** a save without `belongs_to` answers as before, with one exception: the answer to a picture that is uploaded as Evidence now holds the step that asks for its meaning. A page read does not change.
- **Tool texts:** both save tools grow, so the shared size limit of the tool texts rises once.
- **Not in this change:** `upload_files`, links of earlier files, and relations in the graph.
