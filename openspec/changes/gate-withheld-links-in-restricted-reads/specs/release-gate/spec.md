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

- **WHEN** a restricted reader reads a page whose `sources` list names a withheld page, quoted or as an unquoted YAML link
- **THEN** the list carries `[unavailable]` in place of that entry and keeps the others

#### Scenario: The owner reads the page

- **WHEN** the owner reads the same page
- **THEN** the body carries the link as written

#### Scenario: A policy that withholds nothing from the caller

- **WHEN** a caller other than an unrestricted owner reads a page that links a page nobody has written, in a governed vault that withholds nothing from that caller
- **THEN** the body carries `[unavailable]` where the link stood, as it would once a page is withheld

### Requirement: A restricted answer never tells whether a hidden page exists

The reference gate SHALL treat a withheld page and an absent page the same, so that a restricted caller's answer or error equals the one from a vault without the withheld pages. A literal path SHALL count as a reference only when it is written as a vault path, and a bare file name only in an error or an adoption answer. A reference that a visible page or file answers, a web address, an anchor of the same page and other prose SHALL stay as written.

#### Scenario: A guessed name

- **WHEN** a restricted writer puts a guessed name in its own page, in any form of reference, and reads or searches that page
- **THEN** each answer is the same whether a withheld page answers the name or no page does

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

#### Scenario: A writer edits other text of that page

- **WHEN** the same writer replaces other text of the page
- **THEN** the edit is written and the page keeps the link

#### Scenario: A writer deletes a reference it cannot open

- **WHEN** a restricted writer removes such a reference and writes no marker in its place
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
- **AND** the answer is the same whether a withheld page has the name or no page does

### Requirement: A restricted download gives no hidden reference

A download, and the mint of its link, SHALL refuse a restricted caller when the file's level releases it and its text holds a reference that no page the caller may see answers. The refusal SHALL say that the file holds a link that the caller cannot open and to read the page instead, and SHALL NOT tell whether a withheld page answers. A withheld file SHALL answer as a missing file. A file that is not text SHALL be decided by its level alone. The owner's downloads SHALL be unchanged.

#### Scenario: A text that is too long to decide

- **WHEN** a restricted caller asks for a text file that is longer than the gate decides
- **THEN** the download is refused with that reason

#### Scenario: A page that links a withheld page

- **WHEN** a restricted caller asks for a link to a page that the policy releases in full and that links a withheld page, or uses a download token on its path
- **THEN** both answer with that refusal and name no page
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

An answer to a restricted caller SHALL contain no name or path of a page that it may not open in the spelling of an `item_key`. An `item_key` whose text holds such a reference SHALL read as `[unavailable]`, in a SQL copy too.

#### Scenario: The key of an imported row

- **WHEN** a restricted caller reads a row whose natural key holds a reference that no page it may see answers
- **THEN** the row's `item_key` is `[unavailable]`, and the answer equals the one where no page has that name
- **AND** the `item_key` of a row without such a reference is unchanged, and the owner reads every key

### Requirement: A cut text shows no part of a hidden reference

A restricted caller's answer SHALL carry `[unavailable]` in place of an unclosed `[[`, of a link whose first bracket a cut removed, of the text before an unopened `]]`, of an unclosed Markdown or HTML address that holds a `/`, and of a vault path or a memory reference that an ellipsis cuts. A cut text whose answer names its page by path or by reference SHALL take the decision of that page's whole text.

#### Scenario: A cut link beside its page

- **WHEN** an answer gives a page's path or reference and a text of that page that ends inside a link
- **THEN** the text shows no part of the link's target

#### Scenario: A cut link beside nothing

- **WHEN** an answer gives a text that ends inside a link and names no page for it
- **THEN** the text shows no part of the link's target

### Requirement: A guessed path tells nothing

A command that takes a path from a restricted caller SHALL answer a path that a withheld file or folder has as it answers a path that nothing has. A folder asked for as a file SHALL answer a restricted caller as absent.

#### Scenario: A file that one vault holds

- **WHEN** a restricted caller sends the path of a withheld page, picture or folder to `browse_memory`, `overview`, `read_media` or any operation of `process_media`
- **THEN** the answer is the one of a vault without that file

## MODIFIED Requirements

### Requirement: Link resolution for restricted readers follows their view

For a reader other than the owner, a derived answer that depends on how a visible page's link resolves SHALL use the resolution a vault without the withheld pages would give, for the links whose candidate set includes a withheld page. A page read's link list SHALL leave out each link that no page the reader may see answers. The owner's resolution and its cost SHALL be unchanged.

#### Scenario: A withheld page shares a visible link's stem

- **WHEN** a withheld page's stem or title collides with a visible link's target
- **THEN** a restricted reader's graph context, context pack, links and inbound counts are those of the twin without the withheld page

#### Scenario: A bare link only a withheld page answers

- **WHEN** a visible page links a bare name that only a withheld page answers
- **THEN** a restricted reader's link list leaves the name out, and the page text and frontmatter show `[unavailable]` in its place, exactly as when no page answers it
