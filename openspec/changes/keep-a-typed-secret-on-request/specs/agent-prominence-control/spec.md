## MODIFIED Requirements

### Requirement: Client context tunes eagerness only

The engagement context that applies to a request SHALL be derived only from the server-detected client surface or the operator's explicit surface override. Surfaces in the known hookless set SHALL map to the conversation context; Codex, Claude Code and unknown or undetected clients SHALL map to the coding context. The applied context MUST NOT be supplied by a request argument, and the context string MUST NOT reach principal resolution, audience derivation, storage path selection or authorization, and MUST NOT change any authority ceiling. A context value saved through one client SHALL apply to every client of the same identity, vault and context on its next request without a restart.

#### Scenario: Unknown client stays in the coding context
- **WHEN** a request presents no client name or an unrecognized client name
- **THEN** it resolves in the coding context and receives the generic default when nothing is saved

#### Scenario: A second client of the same identity observes the change
- **WHEN** one coding client saves Balanced for the coding context
- **THEN** a fresh connection from another coding client with the same identity and vault resolves Balanced, and a conversational client with the same identity is unaffected

#### Scenario: Context cannot widen authority
- **WHEN** a client presents any client name or surface
- **THEN** the delegation envelope and authorization ceilings are identical to those of the same identity under any other client name, except that a client which names itself as ChatGPT keeps and reads no text that is kept on request
