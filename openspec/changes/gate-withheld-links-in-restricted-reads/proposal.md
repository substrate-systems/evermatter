## Why

A reader other than the owner can read a page that the policy releases to it in full. The body of that page can link a page that the policy withholds from the reader. `read_memory` and `get` return that body, its units and its outbound links as written, so the reader sees the name and path of the withheld page. A `find` result for the released page carries the same link in its excerpt and its matched text.

A released excerpt below full release already puts a fixed marker where such a link stands. Recall packets drop a unit that links a withheld page, and generated listings leave out an entry that names one. A full release and a search result are the reads that still name a withheld page.

## What Changes

- The dispatcher reads a restricted caller's whole answer, and the text of every error, through the reference gate that excerpts already use, whatever the command. The gate puts the fixed marker `[unavailable]` in place of each reference that no page the caller may see answers, whether a withheld page answers it or no page does. That covers the body, its units, frontmatter text, a hit's excerpt and matched text, the context pack, graph and context answers, the preview of an edit and the reply of a commit.
- The gate decides the references of each page that an answer prints a part of over the whole stored text of that page. A listing, which prints only paths and short titles, reads no page. Every part of the page that the answer prints takes that decision, so an excerpt that is cut inside a link, a value that lost its quotes to YAML and a unit's text show no part of the name.
- The marker was `[withheld]`. It changes everywhere the gate writes it, because "withheld" is false of a page that does not exist.
- The gate decides a wikilink in any form, an embed, a memory or vault reference, and a literal vault path the same way. An embed's `!` goes with the link, so the marker replaces both. A literal path is one written from the managed root, or one written from a top folder that the caller can see and that ends in a file name or lies at least two folders down. Such a path goes on to the next file ending in its line, whatever characters stand between, because a folder or a file name can hold spaces, commas and apostrophes. It stays where a visible file answers it, and it ends before a later path that ends at the same file ending and that a visible file answers. When a visible page or folder answers only a start of it that ends at the end of a word, the longest such start stays and the marker covers the rest, because a hidden page can have the longer name: `Notes/plan and list.md` reads `Notes/plan [unavailable]`. A folder before a slash and a further name is no such start: `Notes/gone.md` goes whole, although the caller can see `Notes`. A visible folder's own slash before a space ends the path, and the words after it stay. A link, a bracket, a quote, a code span or emphasis around the path ends it. In an excerpt that no page of the answer holds, the cut ends it. A leading `/`, `./`, `../`, `~/` or `file://` and a backslash change nothing. Neither does one layer of percent encoding, HTML entities or Markdown backslash escapes, in a path or in a link's brackets. The destination of a Markdown link, image or reference definition, an HTML `href` or `src`, and an editor's `obsidian://` address are references whatever their suffix. Other prose of a page keeps its text, a bare file name included. Where a text names a hidden path by its folder, the same file name alone goes from that text too.
- An error and an adoption answer are texts that the operation wrote itself, so a bare file name in them is a reference: the gate marks one that neither the caller sent nor a visible file has. The names of the files that the product defines in every vault, such as `SKILL.md`, stay.
- A reference that never names a page keeps its text: an anchor of the same page, a web address, and an image or other file that the caller may see.
- An outbound link that no visible page answers is left out of `links.outbound`, because that list holds bare names that free text never reads as references. An entry of a frontmatter reference field, such as `sources`, `transcripts` or `superseded_by`, reads as the marker, whoever wrote it, so that a caller that writes the field back does not erase the entry unseen. An answer that repeats such an entry outside the page's frontmatter, such as a context or a pack, shows the marker or leaves the entry out, the same for a withheld and an absent page. The attention report on `supersedes` and `superseded_by` tells which entry resolves to no page, over all pages, so only the owner gets it. Outside a page's frontmatter, a list entry that is itself a vault path, and a graph edge to a page's node, are left out when no visible page answers them. The graph leaves such an edge out before it counts or caps anything.
- A path that the operation itself made keeps its text, because it names no page of the vault: a listed folder beside its own name, the companion page of a file that the caller may see, and the place where a new page goes.
- A reference that the product's own contracts, examples and starter folders write keeps its text in every answer, whatever the vault holds. A restricted caller fills in those paths. A marker in their place would give it a call that cannot work. The set follows from the shipped text alone, so it tells nothing about a page.
- An error marks a reference in caller text, such as a guess in `mode` or `note_type`, whether a withheld page answers it or no page does. The paths that the caller sent as the command's path arguments are echoed as sent, in an error and in the answer's own fields.
- A write reply names in `unpaged_mentions` only the links that the request itself carried. The other links of the page are the owner's.
- A line that names a raw-protected original keeps its text when that original is released to the caller. The gate marks the whole line otherwise, as before.
- When the gate changes the raw `content`, the answer leaves `content` out, because text that is not the file's is not raw. `content_hash` stays.
- A restricted writer's write that puts the marker over such a reference is refused with `WRITE_REFUSED` and a message that tells it to leave that text as it is. Writing its gated read back would otherwise erase the owner's link. An edit of other text passes, and so does a plain deletion of the reference. A preview refuses what its commit refuses. A marker that the stored page itself holds does not pay for a reference that the write drops. In the frontmatter of a stored page, every added marker is refused, also where no hidden reference goes: a property has no use for the marker as its value, and the check then holds for each rule by which a read hides an entry. The parsed keys and values count, so a list with the one word `unavailable` passes. An unquoted link to a page of that name parses like an unquoted marker in a list, so it is refused. The check also covers the collection writes that reach the store without a page write. A manifest revise takes both rules. A record update and a bulk upsert take only the rule on a dropped reference, because a record has no frontmatter.
- The owner reads every answer as before, and so does every caller of a vault that has neither a policy nor a collection store. In any other vault every caller other than an unrestricted owner reads the markers, also one from whom the policy withholds nothing today. A marker that appeared only once a page is withheld would tell that caller so. Internal readers, such as an exact unit read, still decide on the stored text.
- An episode of a restricted client takes a page as its input only when the client reads that page exactly. A page with a reference that no visible page answers is refused when the episode is created. Before, creation accepted some of those pages and recovery then refused them.
- A restricted caller's guess of a path gets one answer, whether a withheld file has that path or none does. `browse_memory` and `overview` answer `NOT_FOUND` for both, `process_media` gives no row for both with `status` and refuses both with `MEDIA_NOT_FOUND` for every other operation, and a folder that is asked for as a file is absent, because a folder can exist only to hold withheld pages. A batch of media paths is refused whole when one of them is not there; the owner still gets one failed row for it.
- A page of a collection store is named by what the store holds. Its file can be behind the store for a moment, and a visible collection keeps its name then.

### Where a reference is decided

The readers, the indexes and the parsed-page caches under a command are shared by every caller. Text that one caller's view changed must not enter them. A command's answer is therefore decided at the first place that holds both a page's text and who reads it: the dispatcher's release boundary. The gate reads there the stored text of each page that the answer prints a part of, and decides the page's references once. The second layer is the same gate over every string of the answer. It decides the text that no such page holds. Writes keep comparing against the stored text.

Stored text also leaves by exits that are no command answer. This is the complete list, taken from the registrations in the source. The spec's requirement "Every exit of stored text names where it is decided" keeps it after this change. `tests/test_release_exits.py` fails when a route, a resource, a prompt or an extension method is registered that the list does not name. The test sees registrations only. It does not see code that adds stored text to an answer after the dispatcher; a review must find that.

| Exit | What it gives | Where it is decided |
| --- | --- | --- |
| MCP tools, `/mcp`, `/api/{exposed_name}` | A command's answer or error. A plugin hook's packet, a saved result, a job's state, a held save and an upload's state are fetched through these. | The dispatcher (`writer_lease.invoke_command`), by the caller's view |
| Page titles that an MCP reply gets after the dispatcher | Titles read from the stored page | `page_names.read_identity` and its link renderer, by the caller's view |
| `collections.sql_queries` | Values of an expression over stored text | `query_engine/sql_copy.py`, before a statement runs; then the dispatcher |
| `/download`, `evermatter://original/{grant}` | A file's exact bytes | `egress.release_allows_download`, when the link is minted and when it is served: the file's level, then each reference in its text |
| `/download` with a picture box, a frame or an audio range | Pixels or sound of one original | `egress.release_allows_download` and `release_allows_frames`: the file's level. A picture's words are not read. |
| `skill://{name}/{path*}`, `skills/list`, `skills/get` | A vault skill's files | `skills_extension._offered`: a restricted caller gets none |
| `evermatter://adoption/runs`, `evermatter://adoption/run/{run_id}`, `continue_adoption` | The state of an adoption run | `egress.owner_only_aggregate`: a restricted caller gets none; another caller's text passes the dispatcher's filter |
| `/upload`, `/upload/sessions`, `/upload/sessions/{session_id}` | A receipt of the caller's own file | The route: a receipt names only what this caller sent |
| `/review/confirm` | A page that settles a held save | The route: only the signed-in owner |
| `/upload/send`, `/upload/sessions/sender`, `/studio`, `/studio/`, `/studio/assets/{asset_path:path}`, `/claude-plugin.zip`, `/favicon.ico`, `/favicon.svg`, `/api/openapi.json` | Files that the package ships | No stored text |
| `/health`, `/health/ready`, `/metrics.json`, `/control/promote`, `/import-recipient`, `/.well-known/exomem-cell`, `/.well-known/evermatter-cell`, `/.well-known/openid-configuration`, `/.well-known/oauth-protected-resource` | State, counters, keys and identity of the server | No stored text |
| `/v1/vaults/{vault_id:str}/lease`, `/v1/vaults/{vault_id:str}/lease/{operation:str}`, `/v1/vaults/{vault_id:str}/collection-store-fence`, `/v1/vaults/{vault_id:str}/collection-store-fence/retire`, `/v1/vaults/{vault_id:str}/collection-store-fence/retired`, `/v1/vaults/{vault_id:str}/schema-fence`, `/v1/vaults/{vault_id:str}/schema-fence/admit`, `/v1/state/{namespace:str}/{operation:str}` | The lease and state records of writers | The coordinator's own token: a service of the operator, no caller of the vault |
| The command line on the vault's machine | Any stored text | None: it runs as the owner, whose account can read the files |
| `/internal/v1/restore/permission`, `/internal/v1/export/{step}`, `/internal/v1/import-recipient/register`, `/healthz` | Steps of a hosted export, import or restore | The service's own token: a service of the operator, no caller of the vault |

The dispatcher's marker cannot serve three of these exits, so each has its own rule:

- **A download gives exact bytes.** A marker inside them would make a file that is not the file. When the file's level lets the caller have it and its text holds a reference that no page it may see answers, the answer is a refusal: the file holds a link that the caller cannot open, and it can read the page instead. The refusal is the same whether a withheld page answers the reference or no page does. The mint of a link takes the same decision. A file that the level withholds still answers as a missing file. A page and any other text file take the rule. A picture, a sound, a PDF, an office file and an archive are decided by their level, as before, because the gate reads no words in them. A text above 8 MiB is refused with its own reason, because the gate would hold the request too long.
- **SQL computes over the text.** `substr` or `replace` over a stored cell returns a name in pieces that no later gate can know. The copy that a statement reads holds the marked text, so an expression, a filter and a join all see the marker. A restricted caller's copy is not reused by the next statement: a page that is released or withheld later would not change the copy's basis.
- **An MCP reply gets page titles after the dispatcher.** The title is gated where it is read.

### A restricted caller computes on the marked text only

A reader that lets a restricted caller choose a window, a cut, a pattern or a comparison works on the marked text. Otherwise the caller moves the window or changes one letter of the pattern, and builds the hidden name from the answers.

- **Guaranteed:** no answer that Evermatter writes to a restricted caller as text or data, and no text file that it hands over, contains the name or path of a page that the caller may not open, whole or in part, in plain form, in one layer of percent, HTML or backslash encoding or as an `item_key`, at any exit. A name counts where the text shows a reference to a page. "What a cut text shows" and "What the marker still tells" name the pieces of prose that the gate cannot tell from ordinary words.
- **Not covered:** a file of another kind, such as a picture, a sound, a PDF, an office file or an archive. When the caller may open the file, it gets the file's bytes or pixels as they are, and they can hold such a name. The text that Evermatter extracts from such a file is covered.
- **Not guaranteed by this change:** that a caller cannot infer a name from many questions, by which rows match, how results are ordered or whether a guess hits. This change closes the ways of this kind that are known and cheap. "What stays open" lists the others. A separate change in January takes that class as a whole.

These are the parameters that were checked:

| Parameter | Commands | What it works on for a restricted caller |
| --- | --- | --- |
| `offset`, `next_offset` | `read_memory` on a long source | The marked text of the whole part, read with the edges of the parts beside it |
| The passage that a search picks | `find`, `search`, `ask_memory` | The marked text of the page, or of the whole part that holds the passage |
| `max_chars`, `max_body_chars`, `max_chars_per_source` | `fetch`, `get`, `review_item_context`, `connect_memory`, `adoption_studio` | The marked text, which is then cut |
| `max_chars` | `activate_context` | Whole entries. A text that an entry cuts takes the rule for a cut text. |
| `filters`, a negated one included | `find`, `ask_memory` | The value of each property as a read of the page shows it. The index holds the stored text, so it only proposes pages, and each value that can name a page is compared again. |
| `filters`, `sort_by`, `aggregate`, `date_column`, `timeline`, and the filter, sort, group and total of a typed `query` | `record_memory`, `plan_memory` | The marked value of each field, before a row is chosen, ordered or counted |
| `filters`, `columns`, `sort_by`, `aggregate`, `date_column` | `query_data`, `query_dataset` | The marked rows and column names |
| `sql` | `record_memory` | The marked copy |
| `title` of an exact lookup | `record_memory` | A whole title. One that holds a hidden reference finds no row. |
| `old_string`, `edits`, `heading`, `row_key` | `edit`, `edit_memory` | The marked text. A match that touches a hidden reference does not count and is not replaced. |
| `span` | `observe_memory` | The marked text of each list item |
| `limit`, `cursor`, `continuation`, `after`, `depth` and each other `max_` count | Every listing | Whole entries that the caller may see |
| `item_key`, `unit`, `record_path`, `tag`, `key`, `value` | `record_memory`, `observe_memory`, `query_data`, `provenance_report` | A whole stored name or value. A caller that sends it exactly learns that it is there. |
| A title or path that no page answers | Each command that takes a page, and `sql` for the name of a collection | The visible titles nearest to it. A title that holds a hidden reference is never offered. |
| `region`, `tile`, `start_sec`, `end_sec`, `at_sec` | `read_media`, `get_video_frames`, `/download` | Pixels or sound: the file's level |
| `query`, `turn`, `conversation` | `find`, `search`, `ask_memory`, `graph_context`, `evolution`, `activate_context` | The stored words. "What stays open" tells what follows. |

No command takes a regular expression.

Positions are the one number that still counts stored characters: `offset`, `next_offset`, `total_chars` and the place of a passage. They must fit the file that an edit or a next read uses. They show how long a marked passage is and none of its letters, and they are the same for a withheld and an absent page.

Extracted text above 512 KiB continues in part files. A link that spans the end of one part and the start of the next is decided over both, and each part shows the marker for its half.

### What a cut text shows

An answer can print a cut piece of a page. Where the answer names that page beside the piece, by path or by reference, the gate compares the piece with the page's whole text. Where nothing names the page, the piece itself must show the cut. For a restricted caller these pieces are marked:

- an unclosed `[[`, to the end of its line, a `[` that a cut left of `[[` and whose `]]` follows, and text before a `]]` that nothing opened, at the start of the piece or after an ellipsis;
- an unclosed Markdown destination, HTML address or quoted address that holds a `/`;
- a vault path directly before an ellipsis, written `…` or `...`, whatever its depth;
- a vault path with no file ending before an ellipsis later in its line, up to that ellipsis; here `...` counts only at the end of the line;
- a memory reference whose id is cut.

Three pieces keep their text, because nothing in them shows a reference: a cut text below 60 characters without an ellipsis, a bracket or a link mark; the end of a literal path or a bare word whose start was cut off; and a piece that is cut at both ends. Pieces of a long source are decided before the cut, so they never come to this rule. The three pieces can stand only in an answer that cuts a text by its own fixed length and names no page for it. `[[` in code, such as a shell test that a single `]` closes, also stays.

### Departures from the operator's choice

The chosen option read: "show a link to a withheld page as its visible text only, with no path or title, as listings already do".

- The marker replaces the whole link, alias label included, because a label can name its target. A visible label would be text the gate cannot decide.
- Listings leave a withheld entry out. Body text cannot drop a link without changing the sentence around it, so the body keeps the marker in its place.

### What the marker still tells

The marker tells a restricted reader that a link answers no page it can open. It does not tell whether such a page exists. The answer equals the answer from a vault without the withheld pages, so a writer that puts a guessed name in its own page and reads it back learns nothing from it, apart from the cases under "What stays open". These costs follow.

- A restricted reader no longer sees the text of a link to a page that nobody has written yet, in its own pages too, and also when the policy withholds nothing from it.
- A restricted reader cannot download a page or another text file that holds such a link. An HTML file or a source file with relative addresses is refused for the same reason. The read of the page still answers, with the markers.
- A restricted caller's SQL statements build their copy each time, and a filter on the text of such a link matches the marker.
- A restricted caller's typed record query that sorts on text, or filters on it by anything but an equality, reads every row, not an index. It counts one visit for each row, so a very large collection can reach the query limit where the owner's query does not. An equality to a text that the caller reads as it is written selects the same rows on the stored text, so it keeps its index.
- A restricted writer cannot replace or name text that holds such a link. It can replace the text beside it, or the whole body as before. In a frontmatter list where its read shows a marker it cannot add or change an entry, because a property is written whole. It can only leave the list as it is, or send it without the marker, which deletes the owner's entry. The refusal says so.
- A cut link to a page that the caller may see reads as the marker too when nothing names its page, and the rest of its line goes with it.
- A restricted writer can delete a reference that it cannot open. Refusing that only for a withheld page would confirm a guess, and refusing it for both would stop a writer from removing its own unanswered link. The check therefore refuses the accident, the marker written over a link, and allows the deliberate deletion.
- A bare file name in the prose of a page, such as `plan.md`, keeps its text even when a withheld page has that name. Marking it only when a page answers would confirm a guess, and marking every file name would damage ordinary prose.
- The words between a bare path in prose and the next file ending in its line can go, because nothing shows where the name ends. This holds also where a visible page or folder answers the start of the path, as in `Notes/plan [unavailable]` for `Notes/plan and list.md`, and a comma or a full stop after that start changes nothing, because a name can hold both. The download of such a page is refused. The words go whether or not a page is hidden.
- A path from a top folder that holds nothing the caller can see keeps its text, because it reads as a path of another tree. It reads the same when the folder does not exist. In a frontmatter reference field such a path is marked when it is the whole entry, or all that stands beside the links in it, and ends in `.md`, with or without an anchor or a label. Any other such path keeps its text there too.
- A path without a file ending keeps the words after its first punctuation mark, which can be a part of the name. One from a top folder also keeps its text when its second folder's name holds a space, as in `Notes/Old Work/plan`, unless it stands in backticks, because prose joins words with a slash too.
- A name that is encoded twice, or in a form other than those three, keeps its text. An `item_key` is the exception, as a later point says.
- A name that holds a file ending before its end keeps the words after that ending, as in `[unavailable] old.md` for a file named `README.md old.md`.
- A name that itself holds the mark that closes the bracket or quote around it keeps the words from that mark on, as in `([unavailable]) old.md)` for a file named `a) old.md`.
- In a field that Evermatter alone writes, such as `superseded_by` or `transcripts`, the marker shows that Evermatter once linked a page or file there. It reads the same when that page is withheld and when it is gone.
- A path without a suffix whose file name holds spaces is marked to the next punctuation mark or the end of the line, because nothing shows where the name ends. The words after it on that line can go with it.
- The `item_key` of an imported row spells its natural key in other letters. When a text of that key names a page that the caller may not open, the row shows the marker as its `item_key`, in SQL too. A key of more than 320 bytes is cut, so its lost end cannot be judged, and it always shows the marker. A link field names a page by a bare name, which nothing in the key shows to be a link. A collection that has a link field in its natural key therefore gives a restricted caller no `item_key` for any row: a query or a statement that asks for it is refused, as for a location field today. Its exact title lookup reads as incomplete, because each match would carry the key. Such a caller cannot copy the key to read a row's history or to join on it. It can still find the row by its other fields. A record that was not imported has a key that spells nothing, and keeps it.
- The label of a row leaves out a link field of the natural key for a restricted caller. When no other field is left, the row's `item_key` stands as the label.

A restricted answer keeps `content_hash`, the hash of the stored file, which an edit needs. A caller can rebuild the file with a guessed name and compare hashes. A match tells it the text of the link, and still not whether the page exists.

### A server without its file census

The gate needs the census of the vault's files for an answer that holds a reference. A running service publishes it. Before that, a restricted answer that has spent its whole deadline is refused with the fixed budget refusal, where a recall packet was served in part before. A walk past the deadline would hold the request without a bound.

### What stays open

- A full-text search matches the stored words on the index that every caller shares. It matches parts of a word too. So a caller that guesses a name can confirm that a page mentions it, and a caller that knows nothing can find the name one letter at a time from which queries return the page. The answer is the same whether a withheld page has the name or none does, so it never tells that the page exists. The corpus statistics that rank a search also count withheld pages. One withheld page that holds a searched word can change the order of two visible pages that score about the same, in a vault of any size, and with a small `limit` it changes which page is returned. A caller that can write two such pages can so test whether a withheld page holds a word.
- A typed query compares the stored `item_key` in a filter and in the order of its rows, where the collection gives the caller an `item_key`. The key of an imported row spells its natural key, so a caller can test a text field of that key piece by piece.
- A path in a link can fit a page inside the managed root and one outside it, as `[[Notes/plan]]` does when both places have `Notes/plan.md`. When the outer page is withheld, the link to the visible inner page can be missing from the outbound and inbound links, the hits, the packs and the context, although the body shows it. A writer that makes the inner page and links it can so learn that the outer page exists. A context can also lose a link when the path of a withheld page differs from the visible page's only in upper and lower case.
- A caller that sends a whole guess learns that it is right: a complete `item_key`, a property name that a filter tests for, a `unit`, a `tag` or a value that is looked up by its exact text, and a text whose hash is `content_hash`.
- Positions and lengths count stored characters, so they show how long a marked passage is.
- A list of collections stops comparing them with pages when half of its time is spent. The time spent on a withheld page's observations counts, so under load `coverage_not_measured` can name a collection sooner than in a vault without that page.

## Capabilities

### Modified Capabilities

- `release-gate`: a restricted caller's answers, errors and SQL copies mark every reference that no visible page answers, a download of a text that holds one is refused, the windows, filters and comparisons of such a caller that were checked work on the marked text, every exit of stored text names where it is decided, and a restricted writer cannot write the marker over one.
- `governed-sql-queries`: a restricted caller's copy is made for each statement.

## Impact

`governance/egress.py` (the dispatcher's terminal gate and the reference gate), `governance/shipped_references.py` (the product's own references), `governance/connector_boundary.py` (the write check), `query_engine/sql_copy.py` and `governed_sql.py` (the SQL copy), `query_engine/route.py`, `query_engine/reference_rows.py`, `record_governance.py`, `query_data.py`, `structured_filters.py`, `lexstore.py`, `item_keys.py`, `collection_store/field_admission.py` and `query_engine/reference_resolution.py` (item keys and row labels), `collection_store/timeline_query.py` and `title_lookup.py` (filters, sorts and groups), `extraction_parts.py` (windows of long sources), `artifact_recovery.py` and `server_transfer.py` (the download refusal), `set_take.py` and `observe_memory.py` (the place of an edit), `page_names.py` (titles after the dispatcher and near titles), `overview.py`, `vault.py`, `vault_store/targets.py` and `commands.py` (one answer for a guessed path), `working_set_learning.py`, `edit.py` and `semantic_writes.py` (the preview), and the collection writes that ask it (`records.py`, `collection_store/`, `query_engine/sql_views.py`). Each restricted answer now takes one reference-gate pass over its strings and over the stored text of the pages it prints. The write check reads the stored text once per restricted write and takes a gate pass only when the write adds a line with the marker; a bulk upsert decides all its replaced rows in one gate. A restricted download of a text file, each restricted SQL statement, each restricted record filter and each window of a long source take a gate pass too. No cost has been measured; task 2.2 measures it. The owner's reads and writes do not pay either.
