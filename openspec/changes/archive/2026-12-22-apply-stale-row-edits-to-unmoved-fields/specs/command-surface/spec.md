## MODIFIED Requirements

### Requirement: Every Page Parameter Takes A Title Or A Short Id

Each MCP parameter that names a page SHALL accept the page's title or its short id beside a vault-relative path, a KB-relative path and an `exomem://` ref. These parameters are the page path of `read_memory`, `edit_note`, `change_observations`, `prepare_note`, `supersede_note` (`old_path`), `read_connections` (path and target), `change_connections` (accept-relation), `read_review` and `triage_memory`; `search_memory.relation_of`; `recall_context.anchor` and `conversation.refs`; and `approve_procedure.ref`. A parameter whose subject is a file SHALL keep taking paths only. The resolver SHALL try, in order, an `exomem://` ref, an existing path, a short id, then a title. A value that none of these names SHALL then be tried as a page's stored `exomem_id` without its scheme and as the first part of a short id without its version, among the pages that the caller may see. A first part that several of those pages share SHALL refuse with `AMBIGUOUS_REFERENCE`, their candidates and a retry, as a shared title does. A value that names nothing SHALL pass on unchanged so that each not-found and create-missing path behaves as before. A title SHALL resolve through the writer's shared resolver, so a page created by the previous call resolves. A short id SHALL be 7 base32 characters of the page's `exomem_id`, a dot, and 4 base32 characters of its content hash; a page without an `exomem_id` SHALL take a hash of its path in the first part. No published tool schema or description SHALL change.

#### Scenario: A page created a second ago resolves by its title
- **WHEN** a caller creates a page and reads it by its title in the next call
- **THEN** the read returns that page

#### Scenario: A path that exists keeps its meaning
- **WHEN** one page's path equals another page's title
- **THEN** the path names the first page and the title names the second

#### Scenario: An id names the page across edits
- **WHEN** a caller names a page by an id issued before the page was edited
- **THEN** the call selects that page, and an operation without a version guard applies

#### Scenario: A bare id or the first part of a short id names its page
- **WHEN** a caller names a page by its `exomem_id` without the scheme, or by the first part of its short id
- **THEN** the call selects that page

#### Scenario: A title spelled like an id keeps naming its page
- **WHEN** one page's title equals another page's `exomem_id` or the first part of its short id
- **THEN** the value names the page with that title

#### Scenario: Two visible pages share the first part of a short id
- **WHEN** a caller names a page by a first part that two pages it may see share
- **THEN** the refusal is `AMBIGUOUS_REFERENCE` with both pages as candidates
- **AND** a page that the caller may not see is not counted
