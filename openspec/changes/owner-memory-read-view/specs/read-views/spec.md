## ADDED Requirements

### Requirement: A call selects a read view through request metadata

An MCP tool call SHALL select a read view only through the request metadata key `io.exomem/read_view`. The contract SHALL fix a closed set of view kinds: `owner_memory`, `member` and `public_knowledge`. The service SHALL serve `owner_memory`. The service SHALL refuse a value that is not a kind it serves with `READ_VIEW_UNKNOWN`, before the leaf runs. A call without the key SHALL bind no view and SHALL behave as it did before this capability. No tool input or output schema SHALL change.

#### Scenario: A call without the key binds no view

- **WHEN** a caller sends `search_memory` without `io.exomem/read_view`
- **THEN** the service binds no view
- **AND** the read admits pages through the caller's existing floors only

#### Scenario: A reserved kind refuses before the leaf runs

- **WHEN** a caller sends a read with `io.exomem/read_view` set to `member`
- **THEN** the service refuses with `READ_VIEW_UNKNOWN`
- **AND** the leaf does not run

#### Scenario: A malformed value refuses

- **WHEN** a caller sends `io.exomem/read_view` as an empty string, a list or an unknown word
- **THEN** the service refuses with `READ_VIEW_UNKNOWN`

### Requirement: One policy scope declares what the owner-memory view admits

The owner-memory view SHALL admit a page only when two conditions hold. The page belongs to the scope whose `serves_view` field is `owner_memory`. The caller's other floors admit the page. The scope's selectors SHALL decide its membership, as for every scope. The policy compile SHALL refuse a policy in which two scopes serve one kind. A policy edit SHALL change the view's membership on the next read.

#### Scenario: Two scopes serve one kind

- **WHEN** the owner proposes a policy in which two scopes declare `serves_view: owner_memory`
- **THEN** the policy compile refuses the proposal

#### Scenario: A memory note filed outside the scope is a miss

- **WHEN** the owner files a memory note at a path that the view scope's selectors do not match
- **THEN** a read under `owner_memory` does not return the note
- **AND** a read without a view returns it as before

#### Scenario: A policy edit moves a page into the view

- **WHEN** the owner commits a policy edit that adds a folder to the view scope's paths
- **THEN** the next read under `owner_memory` admits the pages of that folder

#### Scenario: The declared scope makes an empty policy non-empty

- **WHEN** the owner declares the view scope on a vault that had no governance policy
- **AND** a non-owner connector then creates a page outside a capture folder
- **THEN** the service refuses the create, as for any restricted writer

### Requirement: A view that no scope serves refuses

A read under a kind that no scope serves SHALL refuse with `READ_VIEW_UNDECLARED`. The service SHALL NOT answer it with an empty result, because a caller cannot tell an empty view from an undeclared one.

#### Scenario: No scope serves the view

- **WHEN** the policy holds no scope with `serves_view: owner_memory`
- **AND** a caller sends `search_memory` under `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNDECLARED`

### Requirement: Only the declared operations accept a view

Each door operation and typed tool SHALL declare `read_views` on its own, not through its grouped command. This capability SHALL declare it on the page search of `search_memory` and on the guarded unit operations of issue #3970. Under a view, any other operation SHALL refuse with `READ_VIEW_UNSUPPORTED`, before the leaf runs. Under a view, `search_memory` SHALL refuse `more` and `deep` the same way. An operation SHALL declare the feature only with its sample in the differential run.

#### Scenario: A policy change under a view

- **WHEN** a caller sends `govern_memory` with `io.exomem/read_view` set to `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`
- **AND** the policy does not change

#### Scenario: A typed note write under a view

- **WHEN** a caller sends `create_note` or a `manage_memory` file move under `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`
- **AND** nothing changes in the vault

#### Scenario: A recall under a view

- **WHEN** a caller sends `recall_context` or a typed page read under `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`
- **AND** the leaf does not run

#### Scenario: A continuation or packed context under a view

- **WHEN** a caller sends `search_memory` with `more` or `deep` under `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`

#### Scenario: An operation declares the feature without its sample

- **WHEN** an operation declares `read_views`
- **AND** the differential run holds no sample for it
- **THEN** the run fails before any comparison

#### Scenario: Maintenance and capture under a view

- **WHEN** a caller sends `maintain_memory` or `capture_source` under `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`
- **AND** the leaf does not run

### Requirement: Prompts and resources refuse a view

An MCP prompt request or resource read that sends `io.exomem/read_view` SHALL refuse with `READ_VIEW_UNSUPPORTED`. Neither declares the view, and both would read past it.

#### Scenario: A prompt or a resource read under a view

- **WHEN** a caller requests an MCP prompt or reads an MCP resource with `io.exomem/read_view` set to `owner_memory`
- **THEN** the service refuses with `READ_VIEW_UNSUPPORTED`

### Requirement: A view narrows every caller, the owner included

A view SHALL narrow every caller, the owner included. In an operation that accepts the view, no owner fast path, unrestricted check, empty connector ceiling or missing connector configuration SHALL release, rank or count a page outside the view. Under a view, the admitted pages SHALL be the pages that both the view and the caller's other floors admit. Every reader that builds a connector ceiling SHALL build it through one accessor that carries the view.

#### Scenario: The owner with no connector configuration

- **WHEN** the owner's bearer calls `search_memory` under `owner_memory` on a vault with no connector configuration
- **AND** the query is the unique title of a page outside the view
- **THEN** the reply holds no hit for that page

#### Scenario: A connector restriction and a view combine

- **WHEN** a caller whose connector entry denies a scope searches under `owner_memory`
- **AND** a page belongs to both the view scope and the denied scope
- **THEN** the search does not admit that page

### Requirement: In store mode a caller under a view is a filtering caller

In store mode, a caller under a view SHALL be a filtering caller, the owner included. It SHALL take every effect and exception that the kernel names for one.

#### Scenario: A just-written note waits for its derivation

- **WHEN** in store mode the owner creates a unit in the view scope with a guarded create under `owner_memory`
- **AND** the note's derivation is still pending
- **THEN** a search under `owner_memory` does not return the note until the pass derives it

### Requirement: Page search ranks only admitted pages

Under a view, the page search of `search_memory` SHALL build the admitted set before ranking. Lexical statistics, vector selection, unit selection, relation filters and every rank feature SHALL read admitted pages only. The reference gate SHALL strip each hit pointer, such as `superseded_by`, that names a page outside the view.

#### Scenario: An outside page does not move a score

- **WHEN** a caller searches under `owner_memory` for a term that outside pages hold many times
- **THEN** the scores and the order of the hits equal those of the same search on the vault without the outside pages

#### Scenario: A hit superseded by an outside page

- **WHEN** a memory note that an outside page supersedes is a hit under `owner_memory`
- **THEN** the hit names no path, title or ref of the outside page

### Requirement: A view search can rank by cosine alone

`search_memory` SHALL accept `temporal` in its options and SHALL pass it to the search. A call without it SHALL behave as before. Under a view, a page search with `mode` set to `vector` SHALL keep each hit's `signals.vector_score`, the similarity of its best chunk. Every other pre-admission signal SHALL stay stripped. A caller without a view that the service filters SHALL still receive no `vector_score`.

#### Scenario: A cosine-only search under a view

- **WHEN** a caller searches under `owner_memory` with `mode` `vector`, `graph` false, `rerank` false, `temporal` false, `prefer_compiled` false, `prefer_active` false and `prefer_used` false
- **THEN** each hit carries `signals.vector_score`
- **AND** the hits come in the order of that score

#### Scenario: A fenced caller without a view

- **WHEN** a connector with a restricted ceiling searches without a view
- **THEN** no hit carries `signals.vector_score`

### Requirement: Passage search refuses under any view

Passage search requires whole-namespace authority. Under any view, the service SHALL refuse a passage search with `PASSAGE_AUTHORITY_REQUIRED`.

#### Scenario: A passage search under the owner-memory view

- **WHEN** a caller sends a passage search under `owner_memory`
- **THEN** the service refuses with `PASSAGE_AUTHORITY_REQUIRED`

### Requirement: The guarded read refuses an outside page as a missing page

Under a view, the guarded unit read SHALL refuse a page outside the view with the same refusal as a missing page. This SHALL hold for a page path and a `unit_ref`. A history read SHALL return only admitted history entries.

#### Scenario: An outside path and a missing path

- **WHEN** a caller sends a guarded read of an outside page under `owner_memory`
- **AND** the same caller reads a path that does not exist
- **THEN** both refusals carry the same code and the same message

### Requirement: Caches carry the view

Every verdict cache and result cache that keys on the caller's ceiling or admission identity SHALL include the view in its key.

#### Scenario: A full read does not serve a later view read from cache

- **WHEN** the owner runs a search without a view and then the same search under `owner_memory`
- **THEN** the second reply holds no outside page

### Requirement: Writes under a view stay inside the view scope

A view SHALL only narrow writes: a write under it SHALL be one the caller could make without it, and its resulting page SHALL belong to the view scope. A write that only the view scope check refuses SHALL refuse with `READ_VIEW_WRITE_OUTSIDE`, decided from the proposed page alone, and the refusal SHALL name no path. A write that the caller could not make without the view SHALL keep its existing refusal. A write to an existing page outside the view SHALL refuse as a missing target.

#### Scenario: A create inside the view scope

- **WHEN** a caller sends a guarded create in a folder that the view scope selects, under `owner_memory`
- **THEN** the note is created

#### Scenario: A view does not widen a restricted writer

- **WHEN** a non-owner connector, which creates only in a capture folder, sends a guarded create in the view scope under `owner_memory`
- **AND** the note's folder is not a capture folder
- **THEN** the service refuses the create with the connector's existing refusal

#### Scenario: A write whose result leaves the view

- **WHEN** a caller sends a guarded write under `owner_memory` whose resulting page leaves the view scope
- **THEN** the service refuses with `READ_VIEW_WRITE_OUTSIDE`
- **AND** the vault does not change

#### Scenario: A write to an outside page

- **WHEN** a caller sends a guarded write to an outside page under `owner_memory`
- **THEN** the refusal equals the refusal for a path that does not exist

### Requirement: A created note's name never depends on an outside page

Under a view, the file name of a note that a create or a supersede makes SHALL end with a tag derived from its draft id. It SHALL take no number, so no outside page changes it.

#### Scenario: A slug that an outside page holds

- **WHEN** a caller previews a create under `owner_memory` whose slug an outside page in the same folder holds
- **THEN** the proposed file name equals the name that the preview proposes when no such page exists

### Requirement: A resend under a view rests on its receipt

Under a view, a create or supersede commit SHALL count as a resend only when the draft's relation-review receipt proves that this draft committed. The service SHALL read that receipt without the view. A proven resend whose note lies outside the view SHALL refuse with `WRITE_REFUSED`, before any replay. A draft token that no receipt proves SHALL name a destination that carries its draft's tag, or SHALL refuse with `INVALID_DRAFT_TOKEN`.

#### Scenario: A create resend whose note lies outside the view

- **WHEN** a caller resends a committed create under `owner_memory`, and the note that it committed lies outside the view
- **THEN** the service refuses with `WRITE_REFUSED`
- **AND** the reply carries nothing from the first result

#### Scenario: A supersede replay whose successor lies outside the view

- **WHEN** a caller resends a committed supersede under `owner_memory` with its first key, and its successor lies outside the view
- **THEN** the service refuses with `WRITE_REFUSED`
- **AND** the reply carries nothing from the first result

#### Scenario: A resend committed under the view

- **WHEN** a caller commits a create or a supersede under `owner_memory`, and resends it under the view with another key or none
- **THEN** the reply carries `already_committed: true`

#### Scenario: A forged draft token

- **WHEN** a caller sends a create commit under `owner_memory` whose draft token names an outside page, and no receipt proves the draft
- **THEN** the service refuses with `INVALID_DRAFT_TOKEN`
- **AND** the refusal equals the refusal for a token that names a missing page

### Requirement: Each reply confirms its view and discovery lists the served kinds

Each successful reply to a call under a view SHALL carry the view kind in the result `_meta` under `io.exomem/read_view`. A refusal SHALL carry no echo. The service contract SHALL list the feature `read_views` and a `read_views` list of the kinds that the release serves. A caller that requires a view SHALL treat a successful reply without the matching echo as unconfirmed and SHALL NOT use it. A reply under a view SHALL carry no save notice and no unsettled-writes block.

#### Scenario: A reply under a view

- **WHEN** a caller searches under `owner_memory`
- **THEN** the result `_meta` carries `io.exomem/read_view` with `owner_memory`

#### Scenario: A reply under a view after another save

- **WHEN** a caller saves a note, and then calls an operation under `owner_memory`
- **THEN** the reply carries no save notice and no unsettled-writes block

#### Scenario: A refusal under a view

- **WHEN** a call under `owner_memory` refuses with `READ_VIEW_UNDECLARED`
- **THEN** the reply carries the refusal code and no `io.exomem/read_view` echo

#### Scenario: A release that predates the view

- **WHEN** a caller sends the key to a release whose service contract lacks the `read_views` feature
- **THEN** the caller does not use the reply, because it carries no echo

### Requirement: A declared view records a state floor

A policy commit that leaves a `serves_view` scope SHALL record the optional state compatibility ID `read-views-v1` before it commits. A commit that leaves no such scope SHALL drop the ID after it commits. A vault that never declared a scope SHALL carry no ID. The record and the drop SHALL pass an authority check: the running release supports the ID, and the process is not in service standby.

#### Scenario: The first serving scope

- **WHEN** the owner commits a policy with the first `serves_view` scope
- **THEN** the state manifest records `read-views-v1`
- **AND** a release that does not know the ID refuses to start the vault

#### Scenario: The last serving scope is removed

- **WHEN** the owner commits a policy with no `serves_view` scope left
- **THEN** the state manifest no longer records `read-views-v1`

#### Scenario: A declaration while a governance rollback is pending

- **WHEN** the owner commits a policy with the first `serves_view` scope
- **AND** a governance rollback or adoption is pending in the state manifest
- **THEN** the service refuses the commit with `StateMigrationOfflineRequired`
- **AND** the policy does not change

#### Scenario: A removal while a governance rollback is pending

- **WHEN** the owner removes the last `serves_view` scope while a governance rollback or adoption is pending
- **THEN** the policy commits
- **AND** the state manifest keeps `read-views-v1` until the next policy commit with no serving scope

### Requirement: A view call equals the call on the vault without its outside pages

Each operation that declares `read_views` SHALL answer under a view as the same operation answers on the same vault with every outside page removed. A run on a running server, through the MCP door, in store mode and in file mode, SHALL prove it by that equality. The run SHALL take its operations from the declarations. This change's run covers no compiled note and no captured Source with passages. It asserts no canary absence, because an inside note can name an outside note's slug.

#### Scenario: The differential run

- **WHEN** the run builds a FULL vault with owner-memory notes inside the view and outside pages: a note outside the view's folder, a note in it under the excluded tag, and a Markdown page of type `source`
- **AND** inside notes link to an outside note, and one is superseded by it
- **AND** each outside page carries a unique canary in its title, body, tags and slug
- **AND** the run builds TWIN, which is FULL minus every outside page
- **AND** the run calls each operation that declares `read_views` on FULL under `owner_memory`, through the MCP door
- **AND** the arguments are hostile: outside canaries as queries, outside paths, unit refs, `relation_of` values and tags of outside pages
- **THEN** each reply equals the same call's reply on TWIN under `owner_memory`, without call ids and timestamps
- **AND** the only differences are the effects and exceptions that the kernel names for a filtering caller
- **AND** the two replies hold the same items, order, scores, kept `vector_score` values, counts and pointers
- **AND** each reply echoes `owner_memory`
- **AND** the refusal for an outside path equals the refusal for a missing path
