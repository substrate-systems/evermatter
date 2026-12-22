## Why

A reader other than the owner can read a page that the policy releases to it in full. The body of that page can link a page that the policy withholds from the reader. `read_memory` and `get` return that body, its units and its outbound links as written, so the reader sees the name and path of the withheld page. A `find` result for the released page carries the same link in its excerpt and its matched text.

A released excerpt below full release already puts a fixed marker where such a link stands. Recall packets drop a unit that links a withheld page, and generated listings leave out an entry that names one. A full release and a search result are the reads that still name a withheld page.

## What Changes

- The dispatcher reads a restricted caller's whole `read_memory`, `get`, `find` and `ask_memory` answer through the reference gate that excerpts already use. The gate puts the fixed marker `[unavailable]` in place of each reference that no page the caller may see answers, whether a withheld page answers it or no page does. That covers the body, its units, frontmatter text, a hit's excerpt and matched text, and the context pack.
- The marker was `[withheld]`. It changes everywhere the gate writes it, because "withheld" is false of a page that does not exist.
- The gate decides a wikilink in any form, an embed, a memory or vault reference, and a literal vault path the same way. An embed's `!` goes with the link, so the marker replaces both. A literal path is one written from the managed root, one written from a top folder that the caller can see and that ends in a file name or lies at least two folders down, or a Markdown link's `.md` destination. Other prose keeps its text, a bare file name included.
- A reference that never names a page keeps its text: an anchor of the same page, a web address, and an image or other file that the caller may see.
- An outbound link that no visible page answers is left out of `links.outbound`, because that list holds bare names that free text never reads as references. A path in a frontmatter reference field that no visible page answers is left out of that field.
- A line that names a raw-protected original keeps its text when that original is released to the caller. The gate marks the whole line otherwise, as before.
- When the gate changes the raw `content`, the answer leaves `content` out, because text that is not the file's is not raw. `content_hash` stays.
- A restricted writer's write that puts the marker over such a reference is refused with `WRITE_REFUSED` and a message that tells it to leave that text as it is. Writing its gated read back would otherwise erase the owner's link. An edit of other text passes, and so does a plain deletion of the reference. The same check covers the collection writes that reach the store without a page write: a manifest revise, a record update and a bulk upsert.
- The owner and a caller that the policy releases every page to read every answer as before. An ungoverned vault reads as before. Internal readers, such as an exact unit read or an episode's input, still decide on the stored text, so their own body checks are unchanged.

### Departures from the operator's choice

The chosen option read: "show a link to a withheld page as its visible text only, with no path or title, as listings already do".

- The marker replaces the whole link, alias label included, because a label can name its target. A visible label would be text the gate cannot decide.
- Listings leave a withheld entry out. Body text cannot drop a link without changing the sentence around it, so the body keeps the marker in its place.

### What the marker still tells

The marker tells a restricted reader that a link answers no page it can open. It does not tell whether such a page exists. The answer equals the answer from a vault without the withheld pages, so a writer that puts a guessed name in its own page and reads it back learns nothing from it. Three costs follow.

- A restricted reader no longer sees the text of a link to a page that nobody has written yet, in its own pages too.
- A restricted writer can delete a reference that it cannot open. Refusing that only for a withheld page would confirm a guess, and refusing it for both would stop a writer from removing its own unanswered link. The check therefore refuses the accident, the marker written over a link, and allows the deliberate deletion.
- A bare file name in prose, such as `plan.md`, keeps its text even when a withheld page has that name. Marking it only when a page answers would confirm a guess, and marking every file name would damage ordinary prose.

A restricted answer keeps `content_hash`, the hash of the stored file, which an edit needs. A caller can rebuild the file with a guessed name and compare hashes. A match tells it the text of the link, and still not whether the page exists.

The view rule covers the four read commands, excerpts, a saved view's carried rows and recall packets. Other text that passes the gate, such as a prompt or an error message, still marks a withheld page's reference only.

## Capabilities

### Modified Capabilities

- `release-gate`: a restricted caller's page and search answers mark every reference that no visible page answers, and a restricted writer cannot write the marker over one.

## Impact

`governance/egress.py` (the dispatcher's terminal gate and the reference gate) `governance/connector_boundary.py` (the write check), and the collection writes that ask it (`records.py`, `collection_store/`, `query_engine/sql_views.py`). Each restricted read or search answer now takes one reference-gate pass over its strings. The write check reads the stored text once per restricted write; a bulk upsert decides all its replaced rows in one gate. Neither cost has been measured; task 2.2 measures it. The owner's reads and writes do not pay either.
