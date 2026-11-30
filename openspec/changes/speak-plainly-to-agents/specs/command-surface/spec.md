## MODIFIED Requirements

### Requirement: Tool Descriptions Teach Intent

Generated MCP tool descriptions SHALL state when an agent should use the tool,
what kind of durable memory it creates or retrieves, and how it preserves
sources/provenance. Primary tool descriptions SHALL use simple product language:
full sentences that a person who has never seen the code can follow. Advanced tool
descriptions MAY include internal page-type details.

#### Scenario: Agent sees proof intent
- **WHEN** the MCP schema/tool-description snapshot is inspected
- **THEN** the proof/evidence path tells the agent to use it for cases, claims,
  disputes, warranties, records, or other proof-bearing contexts
- **AND** it does not describe Evidence as the default destination for all raw
  input

#### Scenario: A mechanism the agent takes part in is explained by its purpose
- **WHEN** a field asks the agent to pass back a value that the server issued, such as a continuity value or a skill-contract value
- **THEN** its description says what the value is for in plain words, and names no internal mechanism behind it

### Requirement: The MCP tool surface has a size budget

The MCP tool surface SHALL stay within a committed byte budget, measured as the compact UTF-8 JSON size of each tool's complete wire object, for the total and for each tool, so that clients which resend every schema do not pay for prose an agent does not need. A tool description SHALL tell its callers in plain words every refusal, guard and destructive-operation requirement they must act on. Long reference material SHALL live in the skill references or an on-demand bootstrap profile.

#### Scenario: The surface regrows past the budget

- **WHEN** a change adds description or parameter prose that takes the total, or any one tool, over its committed budget
- **THEN** the budget test fails and names the tool and the excess

#### Scenario: Shrinking preserves published behaviour

- **WHEN** the tool descriptions are shortened
- **THEN** no tool, parameter, enum value or refusal code is removed, and the tool-surface fingerprint and schema-fidelity baseline are regenerated together in one change

#### Scenario: Frozen hosted profiles are unaffected

- **WHEN** the live tool surface is shortened
- **THEN** hosted candidates v1 to v4 and the command-binding candidate resolve their pinned legacy schemas and stay byte-identical

#### Scenario: Optional parameters accept an explicit null the schema no longer advertises

- **WHEN** a client sends an explicit null for a nullable optional parameter of any tool
- **THEN** argument validation accepts it, because validation is built from the function signature and the published schema omits the null arm and the null default

#### Scenario: A shared contract is projected once per tool

- **WHEN** several tools share one contract
- **THEN** it is projected once into each tool that needs it and is not repeated in parameter descriptions

#### Scenario: A description names no internal code

- **WHEN** a description tells the caller about a refusal or a guard
- **THEN** it says what the caller must do in plain words and does not name the refusal's code, because the refusal names its own code

#### Scenario: Plain wording spends the same budget

- **WHEN** the descriptions are rewritten in plain words
- **THEN** the total budget stays as committed, except that it grows by the wire bytes of the `recall_context` `response_detail` field
- **AND** a tool's own ceiling moves only to its measured size rounded up to ten bytes, and only while the total holds

## ADDED Requirements

### Requirement: Agent-read text names only what the agent can use

Every tool description, field description and the server instructions SHALL name only tool names, the field names and values that the tool's published schema accepts, the rare settings it accepts under `options` or `fields`, door operation names where the tool takes one, and the reply-contract keys. A test SHALL check this from each tool's own schema, reading identifier-shaped tokens only, with no list of forbidden words.

#### Scenario: A description names something the agent cannot use
- **WHEN** a tool or field description names an identifier that is not a tool name, a field or field value of that tool, an accepted rare setting, a door operation where one applies, or a reply-contract key
- **THEN** the description test fails and names the tool, the field and the token

#### Scenario: The server instructions follow the same rule
- **WHEN** the server instructions name an identifier
- **THEN** it resolves to a tool name, a field of some tool or a reply-contract key, or the test fails

### Requirement: A refusal says what happened in plain words

An MCP refusal's `message` SHALL be plain sentences that say what was refused, what happened to the data and, when a retry can help, when to try again. It SHALL NOT name an internal mechanism such as a lock, a queue, a lease, a timeout's name or a store's internal state. `error.code` SHALL stay. Operator detail SHALL go to `diagnostics`, where the tool has `response_detail`, and to the service log.

#### Scenario: A busy read
- **WHEN** `query_records` is refused because the Records store is busy
- **THEN** the message says that Records are busy and ends with "Nothing was read or changed."
- **AND** `retry.after_s` says when to try again, and the message names no internal mechanism

#### Scenario: A busy write
- **WHEN** `add_record` is refused because the Records store is busy
- **THEN** the message says that Records are busy and that nothing was saved
- **AND** it carries `retry` with `after_s`

#### Scenario: A shared code reads the same from every raise site
- **WHEN** any producer raises `COLLECTION_STORE_BUSY`, `MUTATION_BUSY`, `MUTATION_WARMING` or `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **THEN** the seam composes the message from the code and the called tool's effect, and the producer's own text goes to diagnostics and the log

#### Scenario: Every refused read says nothing changed
- **WHEN** the refusal seam renders a refused call to a tool that the surface declares read-only
- **THEN** the message ends with "Nothing was read or changed."

#### Scenario: The common refusal messages stay plain
- **WHEN** the busy, warming and acknowledgement-pending refusals are rendered through the seam
- **THEN** each message contains no identifier-shaped token other than a tool or field name of the called tool
