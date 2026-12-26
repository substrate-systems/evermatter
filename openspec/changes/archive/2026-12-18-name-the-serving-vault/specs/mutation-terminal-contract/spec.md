## MODIFIED Requirements

### Requirement: Compact Success Is The Default Projection

Successful product mutations SHALL use compact detail by default. The compact response SHALL lead with `user_summary` when present and expose the caller-facing fields available in the terminal. Full detail SHALL include the available operational fields, including `ok`, `status`, `mutated`, `request_id` and `receipt_id`, under `diagnostics.operational`. The base `user_summary` sentence SHALL use the stored terminal fields and stay stable when a replay returns the stored terminal. It SHALL start with a verb followed by the path, or the first path and the count of the others. A batch with per-file states SHALL read them from its projected rows: `Saved` SHALL cover only the files this call stored, a batch with a failed or already-stored file SHALL read "Saved S of T files -> <first stored path> and S-1 more; F files could not be saved" plus "K already saved" when K > 0, and a batch that stored nothing SHALL NOT read as "Saved" ("Already saved -> <path>", "Nothing saved; F files could not be saved", or both counts). A single file whose bytes were already stored SHALL read "Already saved -> <path>". The sentence SHALL carry no code, id or reason. Every sentence SHALL end in parentheses with the vault's label, or its store name when no label is set (`<store name>` below), read at render time and never from the stored terminal. Every write operation SHALL declare its verb from a closed set (saved, updated, moved, deleted, replaced, discarded or restored), and a write that declares none SHALL carry no `user_summary`. A replacement leads with the new page and names the old one after a comma. A result whose status is `replayed` (the effect was already in place) SHALL read "Already" plus the lower-cased verb. Over MCP, the reply SHALL name each page after the egress release: the primary `path` is replaced by the page's `title` and short `id`, several pages by `pages`, each with `title` and `id`, and `user_summary` names each page by its title. A page that cannot be read as a Markdown page keeps its path, and a tool whose subject is a file keeps `path`. The CLI and REST projections keep `path`, and the stored terminal is unchanged. A scenario below that reads a path describes the stored terminal. `response_detail="full"` SHALL add the complete leaf result under `diagnostics`, and keeps the page's path under `diagnostics.operational`; `response_detail="legacy"` SHALL return the pre-change raw leaf result during the compatibility window.

For file-backed Records and Planning item writes, MCP SHALL name the title in `user_summary` when the ordinary terminal path check grants full disclosure under an empty governance policy. The system SHALL prove the committed item bytes under the receipt's existing hash, including on replay. The title SHALL come from those bytes. The access configuration file SHALL be absent before the title read and at final confirmation. Configured access or unavailable proof SHALL retain the existing summary. Episode receipts SHALL reuse the released Source title. The stored terminal and structured receipt fields SHALL stay unchanged.

For a SQLite-backed Records item write, MCP SHALL replace the touched pages in `user_summary` with the row and its collection: "<verb> <row label> in <collection title>". A summary collection touches only its manifest and rendered views, and a person asked for neither. The row label SHALL come from what the collection declares: its presentation title field, else its natural-key text values. A row SHALL be named only to a caller who reads it whole and only at the item version the receipt names, so a replay after a later change says "a row". The collection title SHALL be released only to a caller with full disclosure of its manifest, and the sentence SHALL otherwise omit the collection. A collection that declares no label, or a failed or withheld read, SHALL give "a row" and never a page path. A collection that the store does not hold SHALL keep its existing summary. `paths` and the structured receipt fields SHALL stay unchanged.


#### Scenario: Default committed response is decisive
- **WHEN** a governed product mutation succeeds without an explicit response detail
- **THEN** the reply includes the available summary and fields the caller can use
- **AND** the terminal’s commit status and mutation flag are available in full detail under `diagnostics.operational`

#### Scenario: Full diagnostics are requested
- **WHEN** the system projects a terminal with `response_detail="full"`
- **THEN** the reply keeps the caller-facing fields of the compact projection
- **AND** `diagnostics` includes the available leaf payload and the terminal’s operational fields

#### Scenario: A committed save leads with a plain summary
- **WHEN** a governed product mutation saves one file without an explicit response detail
- **THEN** the first key of the response is `user_summary`, reading "Saved -> <path> (<store name>)"
- **AND** a delete reads "Deleted -> <path> (<store name>)", a move reads "Moved <from> -> <to> (<store name>)", a supersede reads "Replaced -> <new path>, was <old path> (<store name>)", and a result whose status is `replayed` reads "Already saved -> <path> (<store name>)"
- **AND** a repeat request with the same idempotency key repeats the sentence before the parentheses, because it projects the stored terminal

#### Scenario: The summary names the store that took the write
- **WHEN** the same committed terminal is projected by a personal deployment and by an Evermatter Cloud cell
- **THEN** the personal sentence ends with "(personal Evermatter)" and the Cloud sentence ends with "(Evermatter Cloud)"
- **AND** every other key and its order are unchanged

#### Scenario: The summary names the labelled vault
- **WHEN** a personal deployment whose operator set the label "Home notes" projects the same committed terminal
- **THEN** the sentence ends with "(Home notes)"
- **AND** a replay after the operator changes the label ends with the new label

#### Scenario: A partial batch never reports a failed file as saved
- **WHEN** a batch of three files stores two and fails one
- **THEN** `user_summary` reads "Saved 2 of 3 files -> <first stored path> and 1 more; 1 file could not be saved (<store name>)"
- **AND** a batch that stores nothing reads "Already saved -> <path> (<store name>)" or "Nothing saved; 1 file could not be saved (<store name>)", never "Saved"
- **AND** a single file whose bytes were already stored reads "Already saved -> <path> (<store name>)"
- **AND** a repeat request with the same idempotency key repeats the sentence before the parentheses

#### Scenario: An MCP create reply names the page by title
- **WHEN** a caller creates a page over MCP
- **THEN** the reply carries `title` and `id`, no `path`, and `user_summary` reads "Saved -> <title> (<store name>)"

#### Scenario: Full detail keeps the path
- **WHEN** the same MCP write is requested with `response_detail="full"`
- **THEN** `diagnostics.operational.path` holds the vault path

### Requirement: One Narration Rule Reaches The Agent Through Two Carriers

The system SHALL define the rule for narrating a write to the user once, as `mutation_terminal.NARRATION_RULE`: tell the user `user_summary`; mention codes, ids, hashes, retries and sync state only if asked; state a blocker plainly. The compact bootstrap `write.canonical_loop` SHALL carry that sentence as its final step, and the shipped skill scaffold SHALL carry it too, because a client with the skill installed receives the session profile, which omits the `write` block. The scaffold SHALL also say that working on Evermatter does not make an unrelated conversation diagnostic. It SHALL tell the agent that each result's `store` names the vault that served it; that for a different Evermatter it uses the connector the user named, or says it is unavailable and writes nothing elsewhere, except as rule 1 of `serving-vault-identity` directs; and that it never reports a write in a store other than the one `user_summary` names. Every standalone workflow skill SHALL embed the same operating rules.

#### Scenario: Both carriers hold the rule
- **WHEN** the compact bootstrap and the shipped skill scaffold are read
- **THEN** each contains `NARRATION_RULE` verbatim

#### Scenario: Every skill carries the store rule
- **WHEN** the core skill and each standalone workflow skill are read
- **THEN** each tells the agent to use the connector the user named and never to report a write in another store
- **AND** each lets rule 1 send a refused write to the primary that a `VAULT_READ_ONLY` refusal names, for that refusal only

## ADDED Requirements

### Requirement: A Refusal Carries A Summary Only When It Says Nothing Was Saved

A refusal or a validation result SHALL carry no `user_summary`, except a read-only vault's refusal (`VAULT_READ_ONLY`). That refusal SHALL read "<label or store name> is read-only, so nothing was saved." When the refused call acts on an item held on that vault, such as a kept save or a held upload, it SHALL read "<label or store name> is read-only, so nothing changed. <the item> stays held on this vault."

#### Scenario: A read-only vault's refusal says so in plain words
- **WHEN** a save reaches a read-only vault
- **THEN** the error's `user_summary` reads "<label or store name> is read-only, so nothing was saved."
- **AND** a refused redeem of a kept save reads "<label or store name> is read-only, so nothing changed. A kept save stays held on this vault."
- **AND** a refusal with any other code carries no `user_summary`
