## ADDED Requirements

### Requirement: A restricted caller's answers name no withheld page

For a caller that the policy may withhold a page from, the dispatcher SHALL pass the whole answer of every command through the reference gate that excerpts use. The gate SHALL put `[unavailable]` in place of each reference that no page the caller may see answers, embed mark included. An answer whose raw `content` the gate changes SHALL omit `content`. The owner SHALL read every answer as released.

#### Scenario: A released page links a withheld page

- **WHEN** a restricted reader reads a page that the policy releases to it in full
- **AND** the page's body links a page that the policy withholds from that reader, as a wikilink with or without an alias, as an embed or as a vault path
- **THEN** the body carries `[unavailable]` where the link stood and keeps the rest of its text
- **AND** the answer has no raw `content` and names the withheld page nowhere, its outbound links included

#### Scenario: A search result for that page

- **WHEN** a restricted reader's `find` returns the released page
- **THEN** its excerpt carries `[unavailable]` where the link stood and names the withheld page nowhere

#### Scenario: An answer that prints a part of a page

- **WHEN** an answer prints a part of a page: a search excerpt that is cut inside a reference, a unit, a graph node, a title or the lines that an edit preview matched
- **THEN** the part shows no piece of a reference that the whole page's read marks

#### Scenario: A reference field with a hidden entry

- **WHEN** a restricted reader reads a page whose `sources`, `transcripts`, `superseded_by` or other reference field names a withheld page, quoted or as an unquoted YAML link
- **THEN** the field carries `[unavailable]` in place of that entry and keeps the others
- **AND** a read leaves no entry out of any frontmatter list, and words beside a link that the caller may follow stay, unless in a reference field those words end in `.md` and no visible file answers them
- **AND** a write or a preview that puts that value back over the entry is refused
- **AND** a filter reads the marker, and an answer that repeats the entry elsewhere shows the marker or leaves the entry out, the same for a withheld and an absent page
- **AND** no report tells a restricted caller whether the entry resolves to a page

#### Scenario: The owner reads the page

- **WHEN** the owner reads the same page
- **THEN** the body carries the link as written

#### Scenario: A policy that withholds nothing from the caller

- **WHEN** a caller other than an unrestricted owner reads a page that links a page nobody has written, in a governed vault that withholds nothing from that caller
- **THEN** the body carries `[unavailable]` where the link stood, as it would once a page is withheld

### Requirement: The guarantee and what it does not cover

No answer that the system writes to a restricted caller as text or data, and no text file that it hands over, SHALL contain a reference to a page that the caller may not open, whole or in part, in plain form, in one layer of percent, HTML or backslash encoding or as an `item_key`. A file of another kind that the caller may open SHALL be handed over as it is, and can hold such a name. A bare file name in a page's prose, and a path not written as a vault path, SHALL keep their text.

#### Scenario: A vault without rules

- **WHEN** a vault has neither a policy nor a collection in the store
- **THEN** every caller reads each reference as the owner does

#### Scenario: A path whose names hold spaces or punctuation

- **WHEN** a text holds a path from the managed root or from a top folder that the caller can see, and no visible file answers it
- **THEN** `[unavailable]` stands in place of everything up to the next file ending in that line, or up to a later path that ends at that file ending and that a visible file answers
- **AND** the longest start that ends at the end of a word and that a visible page or folder answers stays, but not a folder that a slash and a further name follow
- **AND** a link, a bracket, a quote, a code span or emphasis around the path ends it, and so does the cut of an excerpt that no page of the answer holds

#### Scenario: What a text can still show

- **WHEN** a path starts at a top folder that holds nothing the caller can see and is neither all that stands beside the links in an entry of a reference field nor the whole of a page property, a property name, a list entry or a field of a row that is read as a row, that names a page or an attachment and whose first folder name holds no space, or a path outside backticks has no file ending and holds a punctuation mark or a space before its second separator, or a name is encoded twice, or a name holds the mark that closes the bracket or quote around it
- **THEN** the path, the words from the punctuation mark or the closing mark on, or the encoded name keep their text, whether or not such a page exists

#### Scenario: A file that is not text

- **WHEN** a restricted caller may open a picture, a sound, a PDF, an office file or an archive
- **THEN** it gets the bytes as they are, and nothing checks them for the name of a hidden page
- **AND** the text that the system extracted from the file carries `[unavailable]` in place of such a reference

### Requirement: A restricted answer never tells whether a hidden page exists

The reference gate SHALL treat a withheld page and an absent page the same, so that a restricted caller's answer or error equals the one from a vault without the withheld pages. Only what the scenario "What may differ" names is excepted. A bare file name SHALL count as a reference only in an error or an adoption answer. A reference that a visible page or file answers, a web address, an anchor of the same page and other prose SHALL stay as written.

#### Scenario: A guessed name

- **WHEN** a restricted writer puts a guessed name in its own page, in any form of reference, and reads or searches that page
- **THEN** each answer is the same whether a withheld page answers the name or no page does

#### Scenario: A guessed path as the whole of a property or a row field

- **WHEN** a restricted writer puts a guessed path, from any top folder, as the whole of a page property, a property name, a list entry or a field of a collection or dataset row, and reads that page, that row, the row's history or any other answer that prints the value
- **THEN** a path that ends in `.md` or in the ending of a picture, a sound, a video, a PDF, an office file, a book or a saved web page reads as `[unavailable]` unless a visible file answers it
- **AND** a text whose first folder name holds a space, a text of several lines, a path of code or data and any other text follow the rules for text
- **AND** the page keeps its other properties and the collection keeps the row, whether a withheld page answers the path or no page does

#### Scenario: A page that the access file excludes

- **WHEN** `_access.yaml` excludes a page that no rule withholds, and a restricted caller reads a page that links it, or names it by path, bare name, title or id
- **THEN** the answer equals the answer for a page that does not exist, also in a vault whose rules were removed

#### Scenario: An excluded page that links a visible one

- **WHEN** `_access.yaml` excludes a page that links a visible page, and a restricted caller asks for the inbound links, the graph, the counts or the context of the visible page
- **THEN** the answer holds no row, no count and no text of the excluded page
- **AND** a link by bare name counts for the visible page, also when an excluded page has the same file name

#### Scenario: A recall item whose text names an excluded page

- **WHEN** a restricted caller's recall reaches a visible item whose title or line links an excluded page, in a vault with or without rules
- **THEN** the packet keeps the item and shows the link as it does when no page has that name

#### Scenario: A kept revision whose text names an excluded page

- **WHEN** a restricted caller reads the history of a page, and a kept revision links a name that a visible page and an excluded page have
- **THEN** the history is the one of a vault without the excluded page

#### Scenario: The history of a page that moved

- **WHEN** a restricted caller reads the history of a page that had another path when a revision was kept
- **THEN** the answer holds that revision, whether or not another page has the old path now
- **AND** it leaves the revision out when a rule or the access file hides the old path from the caller

#### Scenario: An excluded file is downloaded

- **WHEN** a restricted caller asks for a download of an excluded page or an excluded original, also through a link that was made before the exclusion
- **THEN** the refusal equals the one for a file that does not exist

#### Scenario: The access file changes

- **WHEN** `_access.yaml` starts or stops excluding a page that a restricted caller already read
- **THEN** the caller's next request follows the file as it is now, also where an earlier answer, verdict or set of pages was kept

#### Scenario: The parent of a page is hidden

- **WHEN** a page that a restricted caller may see names a video or a picture as its parent, and the caller may not see that parent
- **THEN** a search finds the page by its own words and its own fields, as it does when the parent does not exist
- **AND** no field of the parent decides whether the page is found
- **AND** a parent with a protected name takes its page along, whether or not the parent exists

#### Scenario: A page inherits its scopes from an excluded page

- **WHEN** `_access.yaml` excludes a video or a long Source, but not the pages of its scenes or parts, in a vault with rules
- **THEN** a restricted caller's answer about such a scene or part is the one of a vault without the video or the Source
- **AND** the exclusion and its removal count from the next request
- **AND** the unrestricted owner still reads the scene
- **AND** a restricted writer that edits, moves, deletes or files over the scene, or files a page that names the video as its parent, gets the refusal of a vault without the video
- **AND** the scene stays withheld from a restricted caller after its deletion, in the trash too
- **AND** the picture of the scene is withheld with its page, in each vault whose rules read what a picture is from its page, such as by a tag

#### Scenario: A page is deleted

- **WHEN** a restricted caller lists the trash, after the deletion of a page or a folder that it may not see
- **THEN** no listing names the copy or its deletion record, whose name holds the old path
- **AND** the record of a page that the caller may see still shows, and so does the record of a folder that held only such pages
- **AND** the list of the trash gives the caller no number of links that led to the page, and does not tell whether any was left
- **AND** no list names an empty folder when a rule withholds, by its path, all that lies in it
- **AND** the unrestricted owner's listing is unchanged

#### Scenario: The unrestricted owner and an excluded page

- **WHEN** the unrestricted owner reads a page that links an excluded page
- **THEN** the page's text and its fields are as the owner wrote them
- **AND** every other part of the answer is the one of a vault without the excluded page

#### Scenario: A visible file beside a hidden page of its name

- **WHEN** a file or folder that a restricted caller may see stands beside a withheld page whose name is that name with `.md`
- **THEN** each answer names the file or folder as in a vault without that page
- **AND** the media status of a file whose page is withheld or absent gives neither a name nor a state of that page

#### Scenario: What may differ

- **WHEN** a restricted caller's answer is compared with the one from a vault without the withheld pages
- **THEN** the order of full-text results MAY differ, and so which of them a small `limit` returns
- **AND** in a vault of files, the number of results under a small `limit` MAY differ
- **AND** where rules use sensitivity classes, a page that cites a withheld page with a class MAY be withheld with it
- **AND** a page that a bridge releases MAY be withheld when a source of the bridge is gone or excluded, and stay released when a rule withholds the source
- **AND** after the deletion of a folder that held a withheld page, its other pages MAY be withheld in the trash with it
- **AND** the presence of the trash folder and the number of folders MAY differ after a deletion
- **AND** in a vault of files, a list MAY name a folder that is empty since the deletion of its last page, when a rule or an entry of `_access.yaml` withheld that page by itself and not the folder
- **AND** in a vault of files, the downloaded record of a deletion MAY hold the number of links that led to the page
- **AND** under load, the names in `coverage_not_measured` MAY differ
- **AND** a data file that a visible page and a withheld page both declare MAY be withheld
- **AND** a file of an archive whose own page is excluded MAY be shown where the same file with no page is withheld
- **AND** a link to a visible page MAY be missing when its path also fits a withheld page outside the managed root or, in a context, a withheld page whose path differs only in upper and lower case
- **AND** a recall packet MAY leave out an item, and a page history MAY leave out its kept revisions, for a link to a page that a rule withholds, as they did before this requirement
- **AND** an entry MAY be missing when it repeats a writer's own row or mapping in a place that the gate does not know, and a field in it that has a name the product uses for paths holds the path of a withheld file; the answer without that file MAY print that path as written
- **AND** the preview of a stored plan that folds duplicates or episodes, or that is about an entity, and the refusal to run it MAY tell a page of the plan that is withheld from one that is gone, by the health and the code, but not by a name or by text of the page
- **AND** a writer that files a page with the id of a withheld page MAY be refused, without a name or a path

#### Scenario: The product's own examples

- **WHEN** a restricted caller asks for a collection contract, the authoring contract or the starter folders
- **THEN** each example path and suggested folder in the answer stays as written, whether or not a page has that name

#### Scenario: A guess in a request argument that names no path

- **WHEN** a restricted caller sends a guessed reference in an argument such as `mode` or `note_type` and the error repeats it
- **THEN** the error is the same whether a withheld page answers the guess or no page does

#### Scenario: An error that names a hidden file

- **WHEN** the error of a restricted caller's command, or an adoption answer, names a file by its bare file name
- **AND** the caller did not send that name, no visible file has it and the product does not define it in every vault
- **THEN** the text carries `[unavailable]` in its place

#### Scenario: Text that names no hidden page

- **WHEN** a restricted reader reads a page that links a visible page, an image it may see, a web address and an anchor of the same page
- **THEN** each of them stays as written and the answer keeps its raw `content`

### Requirement: A closed folder is absent from every reply

A page or file in a folder that `_access.yaml` excludes SHALL be absent from every reply to every caller, the unrestricted owner included. The reply SHALL equal the one of a vault with the same rules and without what the folder holds: no path, title, text, count, suggestion or other refusal. This SHALL hold from the first request after the closing, in each kind of vault. The shared reads of pages SHALL leave out what is closed, and code that needs it SHALL say so where it reads.

#### Scenario: Every reading mode

- **WHEN** the owner or a restricted caller asks any reading mode of any command, in a vault that holds a closed folder
- **THEN** the answer equals the one of a vault without the pages, files, collections and pictures of that folder
- **AND** a reading mode that is added later is asked the same, or it gives its reason why it reads no page

#### Scenario: A folder is closed after its pages were read

- **WHEN** a folder is closed after its pages were indexed, listed, counted or reported
- **THEN** the next reply is the one that the vault gives when those pages are deleted
- **AND** no reply waits for a repair or a background pass to leave them out

#### Scenario: A link to a closed page

- **WHEN** an open page links or cites a closed page or another closed file, by path or by name
- **THEN** each list, graph, count and check treats the link as one that leads to nothing, so an audit reports it like the link to a deleted file
- **AND** the text of the open page keeps the link for the owner, as its author wrote it
- **AND** a field that lists the pages it draws on leaves the link out, as it does for a page that is gone
- **AND** a name that an open page and a closed page share leads to the open page

#### Scenario: A page is deleted and its folder closed later

- **WHEN** a page is deleted, and the folder that it lay in is closed after that
- **THEN** its copy in the trash is as closed as the page would be, in the list of the trash and in a read of the copy
- **AND** a restore names no closed page

#### Scenario: Another path to a hidden file

- **WHEN** a caller names a file of a closed folder by a path with a doubled slash, with a step up or through a link, or a restricted caller names so a file that a rule withholds
- **THEN** the reply equals the one for a path that leads to no file

#### Scenario: Work on all that the vault holds

- **WHEN** an index is kept up to date, or the owner moves, backs up or exports the whole vault
- **THEN** the work takes the closed pages along, and it leaves no closed page behind or broken
- **AND** the reply that an assistant gets about that work names and lists no closed page

#### Scenario: What an earlier state can still change

- **WHEN** a folder was just closed
- **THEN** the raw score of a full-text search MAY change until the word index has followed, and the graph of a vault of files MAY answer that it is being refreshed, while an audit of its rows still takes the link of an open page to a closed one as resolved
- **AND** in a vault with a store, a link by a name that a closed page shared MAY be missing until the store has read the access file
- **AND** a count of what was shown or decided before MAY stay, as after the deletion of a page
- **AND** the state and the plan of an export or a cutover of all collections MAY follow from a closed collection, without its name

### Requirement: A restricted writer cannot write the marker over a reference

A write by a caller whose reads the gate restricts SHALL be refused with `WRITE_REFUSED`, before anything is written, when it drops a stored reference that no page the caller may see answers and adds an `[unavailable]`. The message SHALL tell the writer to leave that text as it is. Neither the decision nor the message SHALL tell whether a withheld page answers the reference.

#### Scenario: A writer writes its gated read back

- **WHEN** a restricted writer reads its own page, which links a page withheld from it, and writes that body back whole
- **THEN** the write is refused with `WRITE_REFUSED` and the stored page keeps the link

#### Scenario: A preview of that write

- **WHEN** the writer sends the same body with `validate_only`
- **THEN** the preview is refused with the same code and message as the commit

#### Scenario: The stored page holds a literal marker

- **WHEN** the stored page holds a literal `[unavailable]` and a link to a withheld page, and the writer drops the literal one and writes the marker over the link
- **THEN** the write is refused and the stored page keeps the link

#### Scenario: A write adds the marker to the frontmatter

- **WHEN** a restricted writer's text for a stored page holds more `[unavailable]` in its frontmatter than the stored page does
- **THEN** the write is refused, whether or not the stored page holds a reference that the writer cannot open
- **AND** a manifest revise takes this rule, and a record update or a bulk upsert does not
- **AND** a list whose one entry is the word `unavailable` is written, unless a reference that the writer cannot open goes from the frontmatter in the same write

#### Scenario: A writer edits other text of that page

- **WHEN** the same writer replaces other text of the page
- **THEN** the edit is written and the page keeps the link

#### Scenario: A writer deletes a reference it cannot open

- **WHEN** a restricted writer removes such a reference and writes no marker in its place, and the reference does not go from a frontmatter that still holds a marker
- **THEN** the edit is written, whether a withheld page answers the reference or no page does

#### Scenario: The stored page spells the link differently in YAML

- **WHEN** a frontmatter value of the page folds, quotes or escapes a link to a withheld page, and the writer sends back the value that its read showed
- **THEN** the write is refused and the stored page keeps the link

### Requirement: A restricted collection write cannot write the marker over a reference

A manifest revise and its validation, a record update, and each row that a bulk upsert replaces SHALL follow the same rule as a restricted writer's page write. A call that would put `[unavailable]` over a reference SHALL be refused with `WRITE_REFUSED`; a bulk upsert SHALL reject that row and name the reason in its outcome.

#### Scenario: A writer revises a collection from its gated read

- **WHEN** a restricted writer reads a collection's manifest page, which links a page withheld from it, and sends that text back as a revise or for validation
- **THEN** the call is refused with `WRITE_REFUSED` and the stored manifest keeps the link

#### Scenario: A writer replaces a record that links a withheld page

- **WHEN** a restricted writer sends a bulk upsert row or a record update whose text carries `[unavailable]` where the stored record holds the link
- **THEN** that row or update is refused with `WRITE_REFUSED` and the stored record keeps the link
- **AND** an update of the record's other fields is written

### Requirement: Every exit of stored text names where it is decided

Each HTTP route, MCP resource, prompt and extension method SHALL stand in the list of this requirement's first scenario with the place that decides a restricted caller's text. A check SHALL fail when one is registered that the list does not name. The check sees registrations only, not code that adds stored text after the dispatcher.

#### Scenario: The list of exits

- **WHEN** a restricted caller gets text through an exit
- **THEN** the place that this list names decides the text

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

#### Scenario: A new route

- **WHEN** a change registers a route, a resource, a prompt or an extension method that the list does not name
- **THEN** the check fails and names the registration

#### Scenario: A title that is added after the dispatcher

- **WHEN** a restricted caller's MCP reply names a page whose title holds a reference that no visible page answers
- **THEN** the title carries `[unavailable]` in its place

### Requirement: A restricted caller computes on the marked text only

A window, a cut, a pattern, a comparison, a sort or a group that a restricted caller chooses SHALL work on the text in which `[unavailable]` stands for each reference that no page the caller may see answers. Positions SHALL count stored characters. Full-text search, and a comparison or an order by `item_key`, SHALL use the stored text. The first scenario lists the parameters that were checked. A name that many questions lead to is outside this requirement.

#### Scenario: The list of parameters

- **WHEN** a restricted caller sends a parameter that chooses a window, a cut, a pattern or a comparison
- **THEN** the parameter works on what this list names

| Parameter | Commands | What it works on for a restricted caller |
| --- | --- | --- |
| `offset`, `next_offset` | `read_memory` on a long source | The marked text of the whole part, read with the edges of the parts beside it |
| The passage that a search picks | `find`, `search`, `ask_memory` | The marked text of the page, or of the whole part that holds the passage |
| `max_chars`, `max_body_chars`, `max_chars_per_source` | `fetch`, `get`, `review_item_context`, `connect_memory`, `adoption_studio` | The marked text, which is then cut |
| `max_chars` | `activate_context` | Whole entries. A text that an entry cuts takes the rule for a cut text. |
| `filters`, a negated one included | `find`, `ask_memory` | The marked value of each property. An index over stored text only proposes pages. |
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
| `query`, `turn`, `conversation` | `find`, `search`, `ask_memory`, `graph_context`, `evolution`, `activate_context` | The stored words |

No command takes a regular expression.

#### Scenario: A window inside a hidden link

- **WHEN** a restricted caller reads a long source with an `offset` that lies inside a hidden reference, on its second bracket or in the part after the one where it starts
- **THEN** the window shows the marker and no letter of the name

#### Scenario: A filter with one more letter

- **WHEN** a restricted caller filters pages, records or a data file by a part of a hidden name, once with the right next letter and once with a wrong one
- **THEN** both answers are the same
- **AND** the same holds for a negated filter that a search index answers

#### Scenario: A title that is nearly right

- **WHEN** a restricted caller names a page or a collection that does not exist, with a part of a hidden name that a visible title holds
- **THEN** the refusal offers no title that holds a hidden reference

#### Scenario: A sort and a group over hidden names

- **WHEN** a restricted caller sorts or groups rows whose text holds hidden references
- **THEN** the order and the groups are those of the marked text

#### Scenario: An edit that is placed by a guess

- **WHEN** a restricted writer gives a part of a hidden name as the text, the heading, the row or the list item to change
- **THEN** the answer is the one for text that the page does not hold, and nothing is written

#### Scenario: A search for a hidden name

- **WHEN** a restricted caller searches for a name or a part of it that a page mentions
- **THEN** the search can return the page, and its text carries `[unavailable]` in place of the name
- **AND** the answer is the same whether a withheld page has the name or no page does, except that the order of results can differ

### Requirement: A restricted download of a text file gives no hidden reference

A download, and the mint of its link, SHALL refuse a restricted caller when the file's level releases it and its text holds a reference that no page the caller may see answers. The refusal SHALL say to read the page instead, and SHALL NOT tell whether a withheld page answers. A withheld file SHALL answer as a missing file. A file that is not text SHALL be decided by its level alone, whatever it holds. The owner's downloads SHALL be unchanged.

#### Scenario: A text that is too long to decide

- **WHEN** a restricted caller asks for a text file that is longer than the gate decides
- **THEN** the download is refused with that reason

#### Scenario: A page that links a withheld page

- **WHEN** a restricted caller asks for a link to a page that the policy releases in full and that links a withheld page, or uses a download token on its path
- **THEN** both answer with that refusal, which says that the file holds a link the caller cannot open, and name no page
- **AND** a page that links an absent page gets the same answers

#### Scenario: A page that links only visible pages

- **WHEN** a restricted caller downloads a page whose references visible pages answer
- **THEN** it gets the exact bytes

#### Scenario: A link that was minted before

- **WHEN** a page that a file links is gone or withheld after the link was minted
- **THEN** the link answers with that refusal

### Requirement: Restricted SQL computes over marked text

The copy that a restricted caller's SQL statement reads SHALL hold `[unavailable]` in place of each reference that no page the caller may see answers, before the statement runs.

#### Scenario: An expression over a hidden reference

- **WHEN** a restricted caller's statement takes a part of a text cell that links a withheld page, with `substr`, `replace`, `hex`, `instr` or `LIKE`
- **THEN** the result holds no part of the name and equals the result in a vault where no page has it

### Requirement: An encoded name is a name

The `item_key` of an imported row spells its natural key. For a restricted caller, an `item_key` that holds a hidden reference, or that was cut to its limit, SHALL read as `[unavailable]`, in a SQL copy too. A collection whose natural key has a link field SHALL give such a caller no `item_key`, because a link names its page by a bare name. A row's label SHALL leave out such a field.

#### Scenario: The key of an imported row

- **WHEN** a restricted caller reads a row whose natural key has no link field and holds a reference that no page it may see answers
- **THEN** the row's `item_key` is `[unavailable]`, and the answer equals the one where no page has that name
- **AND** the `item_key` of a row without such a reference is unchanged, and the owner reads every key

#### Scenario: A natural key with a link field

- **WHEN** a restricted caller selects, filters or sorts by the `item_key` of an imported collection whose natural key has a link field, in a typed query or in SQL
- **THEN** the request is refused as for a field that the caller cannot see, whether or not a page has the linked name

#### Scenario: The label of a row

- **WHEN** a restricted caller reads a link to a row whose natural key is a link to a hidden page
- **THEN** the label is the row's `item_key`, which for a record that was not imported spells nothing

### Requirement: A cut text that shows a hidden reference is marked

A restricted caller's answer SHALL carry `[unavailable]` in place of an unclosed `[[`, the text before an unopened `]]`, an unclosed Markdown or HTML address, and a vault path or a memory reference that an ellipsis cuts. A cut text whose answer names its page SHALL take the decision of that page's whole text. Three pieces with no page beside them SHALL keep their text, because nothing in them shows a reference. This requirement's last scenario names them.

#### Scenario: A cut link beside its page

- **WHEN** an answer gives a page's path or reference and a text of that page that ends inside a link
- **THEN** the text shows no part of the link's target

#### Scenario: A cut link beside nothing

- **WHEN** an answer gives a text that ends inside a link and names no page for it
- **THEN** the text shows no part of the link's target

#### Scenario: A cut piece that shows no reference

- **WHEN** an answer cuts a text by its own fixed length, names no page for it, and the piece is a text below 60 characters without an ellipsis, a bracket or a link mark, or is the end of a literal path or a bare word whose start was cut off, or is cut at both ends
- **THEN** the piece keeps its text, which can be a part of a hidden name

### Requirement: No file name is made from a title that hides something

An operation that a restricted caller runs SHALL make no file name from a stored text in which that caller reads `[unavailable]`, neither when it plans the name nor when it applies, resumes or retries what another caller planned. Its refusal SHALL repeat no word of the text. A file name that was planned from a stored text SHALL read as `[unavailable]` in an answer to a restricted caller. A name from the caller's own argument takes no such rule.

#### Scenario: A rename after a title that links a hidden page

- **WHEN** a restricted caller relocates a page whose title links a withheld page, and the file name does not follow the title yet
- **THEN** the page keeps its name and is listed as refused with a fixed reason
- **AND** the answer is the same when no page answers the link

#### Scenario: A plan that the owner made

- **WHEN** a restricted caller applies a stored plan of the owner that renames, creates or imports a page after such a title
- **THEN** the plan is refused with the fixed reason, and nothing changes
- **AND** the owner can still apply it

#### Scenario: The preview of a plan that would make a page

- **WHEN** a restricted caller previews a stored plan that creates a page
- **THEN** every field that names the new page reads `[unavailable]`, whatever the title holds
- **AND** the owner's preview names the page

#### Scenario: A stored step on a page that the caller cannot see

- **WHEN** a restricted caller applies or resumes a stored plan with a step on a page that is withheld from it, and the call is refused
- **THEN** the refusal reads `[unavailable]` in place of the page's whole path
- **AND** the preview, and the refusal to approve the plan, are those of a plan on a page that is gone, and the plan stays open for its owner
- **AND** the preview of that plan shows only the id and the kind of that step, also when a visible page has the same name in another folder

#### Scenario: A stored step that keeps older text

- **WHEN** a restricted caller previews a stored plan with a step that has run, a step that changes a row, or a step on a page that changed since the plan was sealed
- **THEN** the preview shows only the id and the kind of that step, also when the caller may read the page as it is now
- **AND** the preview shows `[unavailable]` as the title of the plan, only the codes of its blockers, and no entity that the plan is about
- **AND** a proposed undo shows only the id and the kind of each of its steps
- **AND** an undo that needs a page hidden from that caller is refused as when the page is gone

#### Scenario: A run that the owner began

- **WHEN** a restricted caller resumes a run that the owner approved, retries its failed import or finishes a row that another caller held, and what is left names a page after such a text
- **THEN** the call is refused with a fixed reason and makes no such page
- **AND** the owner can still finish it

#### Scenario: A collection row whose name field links a hidden page

- **WHEN** a restricted caller previews the filename maintenance of a collection with a row that would move to such a name
- **THEN** the plan is blocked with a fixed reason that names no row, and the row keeps its file name

#### Scenario: A rename after a title that the caller reads in full

- **WHEN** a restricted caller relocates a page whose title holds no hidden reference
- **THEN** the plan shows `[unavailable]` in place of the new file name, and applying it renames the page

### Requirement: A guessed path tells nothing

A command that takes a path from a restricted caller SHALL answer a path that a withheld file or folder has as it answers a path that nothing has. A folder asked for as a file SHALL answer a restricted caller as absent.

#### Scenario: A file that one vault holds

- **WHEN** a restricted caller sends the path of a withheld page, picture or folder to `browse_memory`, `overview`, `read_media` or any operation of `process_media`
- **THEN** the answer is the one of a vault without that file

#### Scenario: An import of a folder

- **WHEN** a restricted caller imports a folder that holds a file that a rule or the access file hides from them, or names such a file for an import
- **THEN** no scan, plan or copy of the files in that folder holds that file, and no count of them, also when the file is hidden after the plan was made
- **AND** the import derives nothing from that file for that caller: a hidden chat export makes no transcripts, a hidden photo sidecar gives no caption, and a recording brings no hidden transcript
- **AND** an import that this caller began ends as the import of a folder without that file does, after as many calls and with the same counts
- **AND** the import of the other files goes on, except that a run whose planned file is no longer there asks for a new scan
- **AND** a file that is absent, and not hidden, is reported to this caller as to every other caller
- **AND** a link in the folder that leads to a hidden place reads as a link that leads nowhere

#### Scenario: An import that several callers move on

- **WHEN** an owner and a restricted caller each run steps of the import of one folder
- **THEN** the restricted caller reads each run, its counts and its finish as if the hidden files had never been in the folder, and a run of a hidden folder as a run that does not exist
- **AND** a scan summary that was made for another caller is left out of what the restricted caller reads
- **AND** a hidden file that a page has not filed yet leaves the page when the restricted caller moves it on, with no failure recorded, and the next call of a caller who sees the file scans it again and files it
- **AND** the owner gets each transcript and caption that an import by the owner alone gives, except the caption of a photo that the restricted caller filed first
- **AND** the sidecar of such a photo is reported as not applied and counts as unfiled, because it can hold the only copy of the caption
- **AND** no chat export and no sidecar that is hidden from one caller stops or ends the reading of it for another caller

#### Scenario: What an import leaves behind

- **WHEN** a restricted caller asks which files of an import are still unfiled
- **THEN** the answer always says to keep the source folder until the owner's status says that nothing is left, whether a hidden file is there or not
- **AND** the answer of a step of the import offers no discard, and says that only the owner's own `file` call on the folder says what is left
- **AND** the figures of a discarded window, and the counts of the background filing of an import, read as unknown for that caller
- **AND** a restricted caller cannot acknowledge a member of a discarded window: the refusal is the same for every window and path, and changes nothing
- **AND** a pending rename shows only when the caller may see both the renamed file and the staged file that it came from
- **AND** an owner who reads an import that a restricted caller finished reads the files that are left when the owner reads it, with the discard that they allow
- **AND** the owner's answer lists and counts each file that is left, also one that the access file excludes, because it can be the only copy

#### Scenario: A guess sent beside the page that holds it

- **WHEN** a restricted caller asks a command about a page or a collection that holds a guessed path, and sends the guess in another path argument of the same call
- **THEN** the answer shows the guess only in the field that repeats the argument, in `path` or `paths` where it names an item of the answer, in `outcome`, and in a warning about the argument by the rules for prose, and the stored value reads as it does without that argument
- **AND** the answer is the same whether a withheld file has the path or none does

#### Scenario: A path that a command only repeats

- **WHEN** a restricted caller sends a path to a command that looks no page up for it
- **THEN** the answer is the same whether a withheld file has the path or none does

#### Scenario: A named original or import file that is hidden

- **WHEN** a restricted caller asks for the status or the processing of an original, for the context of its page, or for the import of a chosen file, and the file is hidden from it
- **THEN** the answer is the one for a file that is gone
- **AND** a skipped import file that is hidden or gone shows its place in the caller's own list, and not its path

## MODIFIED Requirements

### Requirement: Link resolution for restricted readers follows their view

For a reader other than the owner, a derived answer that depends on how a visible page's link resolves SHALL use the resolution a vault without the withheld pages would give, for the links whose candidate set includes a withheld page. A page read's link list SHALL leave out each link that no page the reader may see answers. The owner's resolution and its cost SHALL be unchanged.

#### Scenario: A withheld page shares a visible link's stem

- **WHEN** a withheld page's stem or title collides with a visible link's target
- **THEN** a restricted reader's graph context, context pack, links and inbound counts are those of the twin without the withheld page
- **AND** only the links that the scenario "What may differ" names are excepted

#### Scenario: A graph around a link to a hidden page

- **WHEN** a restricted reader asks for the graph around a page whose units and relations link a page that no page it may see answers
- **THEN** the seeds, nodes, edges, counts and caps are the same whether the linked page is withheld or absent

#### Scenario: A bare link only a withheld page answers

- **WHEN** a visible page links a bare name that only a withheld page answers
- **THEN** a restricted reader's link list leaves the name out, and the page text and frontmatter show `[unavailable]` in its place, exactly as when no page answers it
