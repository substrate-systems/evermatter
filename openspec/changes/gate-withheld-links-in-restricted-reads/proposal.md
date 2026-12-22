## Why

A reader other than the owner can read a page that the policy releases to it in full. The body of that page can link a page that the policy withholds from the reader. `read_memory` and `get` return that body, its units and its outbound links as written, so the reader sees the name and path of the withheld page. A `find` result for the released page carries the same link in its excerpt and its matched text.

A released excerpt below full release already puts a fixed marker where such a link stands. Recall packets drop a unit that links a withheld page, and generated listings leave out an entry that names one. A full release and a search result are the reads that still name a withheld page.

## What Changes

- The dispatcher reads a restricted caller's whole answer, and the text of every error, through the reference gate that excerpts already use, whatever the command. The gate puts the fixed marker `[unavailable]` in place of each reference that no page the caller may see answers, whether a withheld page answers it or no page does. That covers the body, its units, frontmatter text, a hit's excerpt and matched text, the context pack, graph and context answers, the preview of an edit and the reply of a commit.
- The gate decides the references of each page that an answer prints a part of over the whole stored text of that page. A listing, which prints only paths and short titles, reads no page. Every part of the page that the answer prints takes that decision, so an excerpt that is cut inside a link, a value that lost its quotes to YAML and a unit's text show no part of the name.
- The marker was `[withheld]`. It changes everywhere the gate writes it, because "withheld" is false of a page that does not exist.
- The gate decides a wikilink in any form, an embed, a memory or vault reference, and a literal vault path the same way. An embed's `!` goes with the link, so the marker replaces both. A literal path is one written from the managed root, or one written from a top folder that the caller can see and that ends in a file name or lies at least two folders down. A leading `/`, `./`, `../`, `~/` or `file://`, a backslash and percent encoding change nothing. The destination of a Markdown link, image or reference definition, an HTML `href` or `src`, and an editor's `obsidian://` address are references whatever their suffix. Other prose of a page keeps its text, a bare file name included. Where a text names a hidden path by its folder, the same file name alone goes from that text too.
- An error and an adoption answer are texts that the operation wrote itself, so a bare file name in them is a reference: the gate marks one that neither the caller sent nor a visible file has. The names of the files that the product defines in every vault, such as `SKILL.md`, stay.
- A reference that never names a page keeps its text: an anchor of the same page, a web address, and an image or other file that the caller may see.
- An outbound link that no visible page answers is left out of `links.outbound`, because that list holds bare names that free text never reads as references. An entry of a frontmatter reference field, such as `sources`, reads as the marker, so that a caller that writes the list back does not erase the entry unseen. A list entry that is itself a vault path, and a graph edge to a page's node, are left out when no visible page answers them.
- A path that the operation itself made keeps its text, because it names no page of the vault: a listed folder beside its own name, the companion page of a file that the caller may see, and the place where a new page goes.
- A reference that the product's own contracts, examples and starter folders write keeps its text in every answer, whatever the vault holds. A restricted caller fills in those paths. A marker in their place would give it a call that cannot work. The set follows from the shipped text alone, so it tells nothing about a page.
- An error marks a reference in caller text, such as a guess in `mode` or `note_type`, whether a withheld page answers it or no page does. The paths that the caller sent as the command's path arguments are echoed as sent, in an error and in the answer's own fields.
- A write reply names in `unpaged_mentions` only the links that the request itself carried. The other links of the page are the owner's.
- A line that names a raw-protected original keeps its text when that original is released to the caller. The gate marks the whole line otherwise, as before.
- When the gate changes the raw `content`, the answer leaves `content` out, because text that is not the file's is not raw. `content_hash` stays.
- A restricted writer's write that puts the marker over such a reference is refused with `WRITE_REFUSED` and a message that tells it to leave that text as it is. Writing its gated read back would otherwise erase the owner's link. An edit of other text passes, and so does a plain deletion of the reference. A preview refuses what its commit refuses. A marker that the stored page itself holds does not pay for a reference that the write drops. The same check covers the collection writes that reach the store without a page write: a manifest revise, a record update and a bulk upsert.
- The owner and a caller that the policy releases every page to read every answer as before. An ungoverned vault reads as before. Internal readers, such as an exact unit read, still decide on the stored text.
- An episode of a restricted client takes a page as its input only when the client reads that page exactly. A page with a reference that no visible page answers is refused when the episode is created. Before, creation accepted some of those pages and recovery then refused them.
- A page of a collection store is named by what the store holds. Its file can be behind the store for a moment, and a visible collection keeps its name then.

### Where a reference is decided

The readers, the indexes and the parsed-page caches under a command are shared by every caller. Text that one caller's view changed must not enter them, so the first place that holds both a page's text and who reads it is the dispatcher's release boundary. All commands leave through it, results and errors alike. The gate therefore reads the stored text of each page there and decides its references once, before it looks at the parts that the answer printed. The second layer is the same gate over every string of the answer. It decides the text that no such page holds. Writes keep comparing against the stored text.

### Departures from the operator's choice

The chosen option read: "show a link to a withheld page as its visible text only, with no path or title, as listings already do".

- The marker replaces the whole link, alias label included, because a label can name its target. A visible label would be text the gate cannot decide.
- Listings leave a withheld entry out. Body text cannot drop a link without changing the sentence around it, so the body keeps the marker in its place.

### What the marker still tells

The marker tells a restricted reader that a link answers no page it can open. It does not tell whether such a page exists. The answer equals the answer from a vault without the withheld pages, so a writer that puts a guessed name in its own page and reads it back learns nothing from it. Four costs follow.

- A restricted reader no longer sees the text of a link to a page that nobody has written yet, in its own pages too.
- A restricted writer can delete a reference that it cannot open. Refusing that only for a withheld page would confirm a guess, and refusing it for both would stop a writer from removing its own unanswered link. The check therefore refuses the accident, the marker written over a link, and allows the deliberate deletion.
- A bare file name in the prose of a page, such as `plan.md`, keeps its text even when a withheld page has that name. Marking it only when a page answers would confirm a guess, and marking every file name would damage ordinary prose.
- A path without a suffix whose file name holds spaces is marked to the next punctuation mark or the end of the line, because nothing shows where the name ends. The words after it on that line can go with it.

A restricted answer keeps `content_hash`, the hash of the stored file, which an edit needs. A caller can rebuild the file with a guessed name and compare hashes. A match tells it the text of the link, and still not whether the page exists.

### A server without its file census

The gate needs the census of the vault's files for an answer that holds a reference. A running service publishes it. Before that, a restricted answer that has spent its whole deadline is refused with the fixed budget refusal, where a recall packet was served in part before. A walk past the deadline would hold the request without a bound.

### What stays open

- A search matches the stored text on the index that every caller shares, so a query for words of a hidden link finds the page that holds the link. The twin vault answers the same. The corpus statistics that rank a search also count withheld pages, which can move the order of results in a very small vault.
- `browse_memory` on a withheld file path answers another error than on an absent path, and `process_media` with `status` returns no row for a withheld path and one row for an absent path. Both are older than the change.

## Capabilities

### Modified Capabilities

- `release-gate`: a restricted caller's answers and errors mark every reference that no visible page answers, and a restricted writer cannot write the marker over one.

## Impact

`governance/egress.py` (the dispatcher's terminal gate and the reference gate), `governance/shipped_references.py` (the product's own references), `governance/connector_boundary.py` (the write check), `edit.py` and `semantic_writes.py` (the preview), and the collection writes that ask it (`records.py`, `collection_store/`, `query_engine/sql_views.py`). Each restricted answer now takes one reference-gate pass over its strings and over the stored text of the pages it prints. The write check reads the stored text once per restricted write and takes a gate pass only when the write adds a line with the marker; a bulk upsert decides all its replaced rows in one gate. Neither cost has been measured; task 2.2 measures it. The owner's reads and writes do not pay either.
