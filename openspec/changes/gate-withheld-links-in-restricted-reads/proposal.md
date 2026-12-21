## Why

A reader other than the owner can read a page that the policy releases to it in full. The body of that page can link a page that the policy withholds from the reader. `read_memory` and `get` return that body, its units and its outbound links as written, so the reader sees the name and path of the withheld page. A `find` result for the released page carries the same link in its excerpt and its matched text.

A released excerpt below full release already puts a fixed marker where such a link stands. Recall packets drop a unit that links a withheld page, and generated listings leave out an entry that names one. A full release and a search result are the reads that still name a withheld page.

## What Changes

- The dispatcher reads a restricted caller's whole `read_memory`, `get`, `find` and `ask_memory` answer through the reference gate that excerpts already use. The gate puts the fixed marker `[withheld]` in place of each reference to a page withheld from that caller. That covers the body, its units, frontmatter text, a hit's excerpt and matched text, and the context pack.
- The gate decides a wikilink in any form, an embed, and a literal vault path the same way. An embed's `!` goes with the link, so the marker replaces both.
- An outbound link that names a withheld page is left out of `links.outbound`, because that list holds bare names that free text never reads as references.
- When the gate changes the raw `content`, the answer leaves `content` out, because text that is not the file's is not raw. `content_hash` stays.
- A restricted writer's page write that drops or rewrites a reference withheld from it is refused with `WRITE_REFUSED` and a message that tells it to keep those links. Writing its gated read back would otherwise put the marker over the owner's link. An edit applied to the stored text, such as an append or a replacement of other text, keeps the links and passes. A restricted writer therefore cannot delete text that holds such a link; the owner can. The same check covers the collection writes that reach the store without a page write: a manifest revise, a record update and a bulk upsert.
- The owner and a caller that the policy releases every page to read every answer as before. An ungoverned vault reads as before. Internal readers, such as an exact unit read or an episode's input, still decide on the stored text, so their own body checks are unchanged.

### Departures from the operator's choice

The chosen option read: "show a link to a withheld page as its visible text only, with no path or title, as listings already do".

- The marker replaces the whole link, alias label included, because a label can name its target. A visible label would be text the gate cannot decide.
- Listings leave a withheld entry out. Body text cannot drop a link without changing the sentence around it, so the body keeps the marker in its place.

### What the marker still tells

The marker tells a restricted reader that a link points at a page it cannot read, but not which page. The requirement "Link resolution for restricted readers follows their view" answers such a link as unresolved, exactly as in a vault without the withheld page. The marker differs from that twin: a link that no page answers keeps its text. A restricted writer can therefore write a guessed name as a link into its own page and read the page back, and the marker confirms that a withheld page answers the name. Released excerpts below full release give the same signal today. This change does not close it. Marking every link that answers no visible page would close it, at the cost of hiding the dangling links of every restricted read, and stays deferred.

Two further guess checks stay open the same way. A restricted answer keeps `content_hash`, the hash of the stored file, which an edit needs; a caller can rebuild the file with a guessed name and compare hashes. The write check counts each withheld reference, so a writer that guesses a name can add it elsewhere and drop the owner's link at its place. Both need a correct guess and are deferred with the marker's signal.

## Capabilities

### Modified Capabilities

- `release-gate`: a restricted caller's page and search answers name no withheld page, and a restricted writer cannot write the marker over a withheld reference.

## Impact

`governance/egress.py` (the dispatcher's terminal gate and the reference gate) `governance/connector_boundary.py` (the write check), and the collection writes that ask it (`records.py`, `collection_store/`, `query_engine/sql_views.py`). Each restricted read or search answer now takes one reference-gate pass over its strings. The write check reads the stored text once per restricted write; a bulk upsert decides all its replaced rows in one gate. Neither cost has been measured; task 2.2 measures it. The owner's reads and writes do not pay either.
