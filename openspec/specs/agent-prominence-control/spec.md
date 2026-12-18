# agent-prominence-control Specification

## Purpose
Allow an authenticated user to select Exomem engagement through an agent and recover that choice on subsequent requests without affecting other users or vaults.

## Requirements

### Requirement: Agent-accessible prominence selection

The system SHALL let an authenticated user inspect and change the Off, Light, Balanced or Maximal level, identity-wide or per context. Over MCP this is `memory_settings`, guarded by the revision the server recorded at the session's last show. REST and the CLI keep one inspect, set and clear operation that requires the inspected revision. Inspect SHALL be read-only and SHALL report each saved value, the detected context and the effective level.

#### Scenario: Each level survives a new request
- **WHEN** an authenticated user inspects and sets any supported level
- **THEN** a subsequent bootstrap for the same principal and vault reports that level and its contract without a service restart

#### Scenario: A stale update cannot overwrite a later choice
- **WHEN** a set uses a revision older than the currently stored preference, copied by a REST or CLI caller or recorded by the server at an MCP show
- **THEN** it is refused without changing the preference and asks the caller to inspect again

#### Scenario: Invalid selection has no side effects
- **WHEN** a caller supplies an unsupported level, an unsupported context or invalid action arguments
- **THEN** the operation reports an input error without writing preference state

#### Scenario: A context value is set and cleared under one revision
- **WHEN** an authenticated user sets Balanced for the coding context with the inspected revision and later clears the coding context with the new revision
- **THEN** the identity-wide value is untouched by both operations, the clear leaves no coding value and clearing an absent context reports no mutation

#### Scenario: An existing client keeps its three-argument set
- **WHEN** a REST or CLI client sets a level with only the action, level and expected revision
- **THEN** the identity-wide value changes and no context value is created or changed

#### Scenario: Set and clear return the result
- **WHEN** a set or a clear succeeds on any surface
- **THEN** the reply carries the resulting effective level; on REST and the CLI it also carries the durable revision

### Requirement: Preference identity and vault isolation

The preference SHALL be scoped to the server-bound vault and verified principal, and SHALL hold one identity-wide value plus at most one value per engagement context in a single record under a single durable revision. Request arguments MUST NOT select another principal, owner identity or storage path; an argument MAY name which context value to write, but the context that applies to a request is derived only from the detected surface. Unresolved identities MUST NOT inspect or mutate preference state. A change MUST NOT modify other principals, other vaults, compute modes or governance/delegation ceilings. A record written by an earlier schema SHALL read as its identity-wide value with no context values and SHALL be upgraded in place by the next successful write.

#### Scenario: Two users and two vaults remain independent
- **WHEN** one principal selects Maximal in one vault
- **THEN** another principal in that vault and the same principal in another vault retain their own effective preferences

#### Scenario: Missing identity is refused
- **WHEN** an unresolved request attempts preference inspection or mutation
- **THEN** it receives a content-free identity error and no preference file is created

#### Scenario: An earlier record is upgraded without loss
- **WHEN** a record written by the previous schema holds Maximal and the user sets Balanced for the coding context
- **THEN** the record reports Maximal identity-wide and Balanced for coding under a new revision, and the previous value is never lost

#### Scenario: A previous reader degrades without erasing
- **WHEN** a service running the previous schema reads a record written by this schema
- **THEN** it reports the preference as unavailable, resolves from configuration or defaults and neither rewrites nor deletes the record

### Requirement: Honest precedence and defaults

Effective prominence SHALL resolve from a valid operator environment override, the current principal's stored value for the request's engagement context, the current principal's stored identity-wide value, existing explicit machine configuration, and finally the detected client default, in that order. The response SHALL identify the effective source, distinguishing a context value from an identity-wide value, the saved values, the request's context, scope and overriding operator value. A conflicting set under an operator override MUST be refused before writing. A clear under an operator override SHALL be applied and SHALL report the override, because removing a saved value cannot contradict the operator's level. Known hookless clients SHALL receive their existing Maximal default when no explicit selection exists; unknown clients SHALL retain the generic default. A stored preference record that cannot be read SHALL resolve to the generic default rather than the client default, SHALL report `preference:unavailable` as the source, SHALL keep the unavailable diagnostic visible, and SHALL withhold proactive capture in every projection of capture authority while it applies -- the capture gate, the delegation envelope's proactive capture class, and the workflow contract's effective capture -- so an unreadable record never grants more proactivity than the user last chose. An explicit operator override or explicit machine configuration SHALL still take precedence over that floor, because each is a choice someone actually made.

#### Scenario: Operator override remains authoritative
- **WHEN** the operator pins Light and an agent requests Maximal
- **THEN** the operation reports that the override prevents the change, leaves storage untouched and continues reporting Light

#### Scenario: A clear proceeds under an operator override
- **WHEN** the operator pins Light and an agent clears a saved coding context value
- **THEN** the value is removed, the identity-wide value is untouched, and the response reports Light from the operator override

#### Scenario: Known web client has no stored selection
- **WHEN** a known hookless client bootstraps without an explicit preference
- **THEN** the response reports Maximal from its surface default

#### Scenario: Context value beats identity-wide value
- **WHEN** a principal has saved Maximal identity-wide and Balanced for the coding context
- **THEN** a coding client resolves Balanced with a context source and a conversational client resolves Maximal with the identity-wide source

#### Scenario: Unreadable preference does not fail open
- **WHEN** a principal who saved Off has a preference record that cannot be read and bootstraps from a hookless client
- **THEN** the response reports Balanced from `preference:unavailable`, keeps the unavailable diagnostic, and does not grant proactive capture

#### Scenario: An explicit choice still outranks the unreadable-record floor
- **WHEN** the preference record cannot be read and the machine configuration names Light
- **THEN** the response reports Light from the configuration source rather than the floor

### Requirement: Consistent contract projection and guidance

Bootstrap, workflow effective capture, the delegation envelope and the activation capture-policy block SHALL use the same effective request preference, and SHALL derive every statement of capture authority from the same resolved gate rather than from the level alone, so the served contract and the delegation envelope can never disagree about whether this agent may write unasked.

#### Scenario: Saved Off disables proactive capture in every request projection
- **WHEN** a user selects Off and then resolves a workflow and bootstraps
- **THEN** both responses prohibit proactive capture while explicit user requests remain available

#### Scenario: The served contract and the envelope agree about proactive capture
- **WHEN** any engagement block is served, at any level and under the unreadable-record floor
- **THEN** the contract's effective capture and the delegation envelope's proactive capture class state the same permission

#### Scenario: Current conversation adopts the new contract
- **WHEN** an agent successfully sets a preference
- **THEN** the result contains the effective contract for immediate use and later bootstrap reports the same selection

#### Scenario: Hook-capable client is told what the hooks read
- **WHEN** a client in the coding context bootstraps, or inspects, sets or clears a preference through the agent-accessible operation
- **THEN** the engagement block states that the hooks resolve from the operator environment, then the saved level, then that client machine's configuration file
- **AND** it states that only hooks installed in MCP activation mode receive the saved level, and that the command-line route on that machine sets the configuration file, which a saved level outranks

#### Scenario: A client without hooks is told nothing about hook cadence
- **WHEN** a client in the conversation context bootstraps
- **THEN** the engagement block carries no hook-cadence statement

#### Scenario: Hookless surface is told a route it can take
- **WHEN** bootstrap is served through a descriptor that excludes the agent-accessible operation
- **THEN** the guidance names the custom-instructions route and does not name a command-line route

#### Scenario: The activation block states the same permission as the envelope
- **WHEN** an activation packet carries a `capture_policy` block, at any level, under an envelope override and under the unreadable-record floor
- **THEN** the block's disposition equals the delegation envelope's proactive capture class in the same request scope
- **AND** the block's `link_acceptance`, when it carries one, equals the delegation envelope's link acceptance class in the same request scope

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
- **THEN** the delegation envelope and authorization ceilings are identical to those of the same identity under any other client name

### Requirement: A user's correction of stored advice is durable, and advice turns recall

The `balanced` and `maximal` capture contracts and the activation `capture_policy` block SHALL serve one sentence that makes stored advice the user says failed, or a claim the user corrects, durable, to be corrected under `proactive_capture`. Under `advisory` the agent offers the correction; under `silent` it makes it. The server instructions and the native MCP activation nudge SHALL count advice on the user's own case as clear relevance for recall. At `balanced` and `maximal` the nudge SHALL also ask the agent to call `recall_context` for a task in the user's own repository or project before it inspects that repository or project; at `light` it SHALL NOT. The agent decides what counts as a correction or an advice turn; no word list or detector SHALL decide it.

#### Scenario: A bootstrap-only client learns the correction rule
- **WHEN** a client reads the `balanced` or `maximal` contract from bootstrap and never calls `recall_context`
- **THEN** its capture contract carries the correction sentence

#### Scenario: An advisory vault offers the correction
- **WHEN** the effective `proactive_capture` is `advisory` and the user says stored advice failed
- **THEN** the guidance tells the agent to offer the correction, not to write it unasked

#### Scenario: Advice on the user's own case is relevant at light
- **WHEN** the level is `light` and the user asks what to do about their own system or project
- **THEN** the server instructions count the turn as clear relevance for recall

#### Scenario: Light carries no repository-task sentence
- **WHEN** the hook's level is `light` and the native MCP activation nudge is sent
- **THEN** the nudge carries no repository-task sentence and still counts advice on the user's own case

### Requirement: A hookless agent's first recall asks for a lookup on later new questions
In the conversation engagement context, at a level that recalls without being asked (`balanced` or `maximal`), an MCP agent's first `recall_context` result in a conversation SHALL carry `later_turns`. It is one sentence that asks the agent to look up a later turn that asks something new about the user's life or work, or about a topic their memory lists, and that says general questions need none. No word list or detector SHALL decide what counts.

#### Scenario: A first recall from a hookless client
- **WHEN** an MCP agent on a conversation surface such as claude.ai recalls at `balanced` with no `continuity` token
- **THEN** the result carries `later_turns`, of at most 240 characters

#### Scenario: Where the sentence is not served
- **WHEN** the call carries a `continuity` token, or comes from a hook, the CLI or REST, or from a coding surface, or the level is `off` or `light`
- **THEN** the result carries no `later_turns`

#### Scenario: The sentence names only calls the caller can make
- **WHEN** the serving surface does not let the caller call `search_memory` or the recall
- **THEN** the result carries no `later_turns`

### Requirement: The later-turns sentence fits the packet budget
The `later_turns` sentence SHALL count against the packet's character budget. The packet SHALL hold its characters back before it composes the map only when they are at most a tenth of the requested characters; otherwise the sentence SHALL be added only when room remains. A sentence that cannot be added SHALL leave `later_turns_unavailable` in `diagnostics` and SHALL NOT fail the recall.

#### Scenario: A full map at the default budget
- **WHEN** a first recall that gets the sentence asks for the default budget and the map could fill it
- **THEN** the result carries both map items and `later_turns`, within the budget

#### Scenario: A small requested packet keeps its map
- **WHEN** a first recall that gets the sentence asks for fewer than ten times its characters
- **THEN** the map is composed with the whole requested budget, and the sentence is added only if room remains

### Requirement: The shipped skill's description counts a matter under way as the user's own case
The description of the shipped skill SHALL say that a practical question about a job, a purchase or a booking under way for the user is their own case, so that an agent which sees only skill descriptions recalls before it advises on it. The description SHALL stay within 1024 characters, and the rules it gives up for that room SHALL stay in the skill body. The agent decides what counts; no word list or detector SHALL decide it.

#### Scenario: A job at the user's home in a client that shows only skill descriptions
- **WHEN** the user asks what to check before tradespeople finish a job at their home, and memory records what was agreed for it
- **THEN** the description the agent holds names a job under way for the user as their own case

### Requirement: Recall is asked for per new subject
The native MCP activation nudge and the server instructions SHALL ask the agent to recall when the user's turn opens a subject from the user's work or life that the context it already holds does not cover, with `recall_context` carrying that subject as `conversation.focus`, before it answers. The nudge also offers `search_memory` with the agent's own query.
They SHALL NOT limit recall to one call per conversation. The nudge SHALL also say that general questions need no recall, because an unscoped rule made agents recall on general-knowledge turns and added that latency for nothing. The server instructions gate recall on the engagement level instead ("when recall is warranted").
The agent decides what counts as a new subject; no word list or detector SHALL decide it.

#### Scenario: A follow-up turn changes subject
- **WHEN** a later turn in a conversation raises a subject the held context does not cover
- **THEN** the instructions the agent holds tell it to recall for that subject before answering

#### Scenario: The first subject from the user's life comes on a later turn
- **WHEN** a conversation in a client without hooks opens with a general question, and a later turn opens a subject from the user's own life or work
- **THEN** the server instructions tell the agent to recall before it answers that later turn, and they say that the balanced and maximal levels recall on any such subject

#### Scenario: A follow-up on the same subject
- **WHEN** a later turn continues the subject the held context already covers
- **THEN** the instructions ask for no new recall

#### Scenario: A general question needs no recall
- **WHEN** a turn asks a general question that needs nothing from the user's work or life
- **THEN** the instructions ask for no recall

### Requirement: The shipped skill's description asks for recall on the user's own subjects
The description of the shipped skill SHALL ask the agent to recall before it recommends, asks the user for a fact, or writes about a subject of the user's own life or work. It SHALL also say that a general-knowledge question needs no recall, and that the engagement level a tool reports wins, so that at off the agent searches memory only when the user asks. The agent decides what counts; no word list or detector SHALL decide it.

#### Scenario: A question about the user's own equipment in a client that hides server instructions
- **WHEN** a client shows the skill's description but not the server instructions, and the user asks which cable to buy for their own monitor
- **THEN** the agent recalls before it recommends, and answers from what memory records about the cables the user owns

#### Scenario: A general question in the same client
- **WHEN** the user asks a general-knowledge question that touches nothing of their own
- **THEN** the agent answers without recall

#### Scenario: The engagement level is off in the same client
- **WHEN** the engagement level is off and the user asks which cable to buy for their own monitor without asking for memory
- **THEN** the agent does not search memory

### Requirement: The shipped skill's description asks for recall before drafting as the user
The description of the shipped skill SHALL ask the agent to recall before it drafts text that the user will send as themselves, even one line, because the user's voice and the people involved live in memory. The agent decides what counts; no word list or detector SHALL decide it.

#### Scenario: A one-line message to a friend in a client that shows only skill descriptions
- **WHEN** a client shows the skill's description but not the server instructions, and the user asks the agent to text a friend a one-line reply in their name
- **THEN** the agent recalls before it drafts

#### Scenario: A template or fictional text that is not in the user's voice
- **WHEN** the user asks for a sample template or for a character's text in a story, which the user will not send as themselves
- **THEN** the agent drafts it without recall

### Requirement: Bootstrap teaches the settings route that the surface offers

Bootstrap SHALL teach the inspect/set route that the served command set actually offers: the agent-accessible operation when it is served, otherwise the custom-instructions route, and never a command-line route.

#### Scenario: A surface that serves the operation is told to use it
- **WHEN** bootstrap is served through a descriptor that includes the agent-accessible operation
- **THEN** the guidance names that operation as the inspect and set route

### Requirement: A prominence change keeps level meanings and identity scope

Changing prominence MUST NOT alter the four levels' existing meanings, compute policy or authority ceilings. Cross-client persistence SHALL be promised only for the same canonical identity and vault/state root; local-owner and OAuth identities SHALL remain distinct.

#### Scenario: Two identities keep their own levels
- **WHEN** a local-owner identity and an OAuth identity on the same vault each save a different level
- **THEN** each identity's later requests resolve its own saved level

### Requirement: Hook-capable clients are told what their hooks read

Where the detected client resolves to the coding context, bootstrap and every arm of the agent-accessible operation SHALL serve a hook-cadence statement. It SHALL name what the hooks resolve from: the operator environment, then the saved level, then the client machine's configuration file. It SHALL say that only hooks installed in MCP activation mode receive the saved level. Every other surface SHALL serve no such statement.

#### Scenario: Hooks that cannot receive the saved level are named
- **WHEN** a client in the coding context inspects its settings
- **THEN** the hook-cadence statement says that only hooks installed in MCP activation mode receive the saved level

### Requirement: The retrieve hook's own session fetch carries a saved level

When the retrieve hook makes its own session fetch in the coding context, every answer with room for it SHALL carry a `hook_cadence` block: the level and its source for a saved preference, and no level for a configuration or default level. Other requests, an operator environment and an unreadable record SHALL carry none.

#### Scenario: A session that already held the block is told a changed level
- **WHEN** one session's hook fetch received `maximal`, another session's fetch then stored `light`, and the person saves `maximal` again
- **THEN** the first session's next hook fetch carries `maximal`

#### Scenario: An agent's own recall gets no hook block
- **WHEN** an agent calls the recall command with a saved level in force
- **THEN** the activation packet carries no `hook_cadence` block

#### Scenario: A level that is not a saved preference is never carried
- **WHEN** the resolved level comes from the machine configuration or the default
- **THEN** the hook's session fetch carries a `hook_cadence` block that names no level and says that no saved level is in force

#### Scenario: An operator environment or an unreadable record sends no block
- **WHEN** the resolved level comes from the service's operator environment or from an unreadable preference record
- **THEN** the hook's session fetch carries no `hook_cadence` block

#### Scenario: A conversation client gets no hook block
- **WHEN** a request in the conversation context receives an activation packet
- **THEN** the packet carries no `hook_cadence` block

### Requirement: Client hooks resolve their level from the stored saved level

Each hook SHALL resolve its level from the operator environment, then the level that a `hook_cadence` block stored, then the machine configuration file, then its default. A failed fetch SHALL NOT clear the stored level; a `none` block or a day without renewal SHALL end it. The Stop hook SHALL make no network call to resolve its level.

#### Scenario: A saved level reaches the hooks
- **WHEN** a person's saved level is `maximal`, the operator environment and the machine configuration set no level, and the prompt hook's session fetch returns a packet
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: The operator environment still wins
- **WHEN** the operator environment sets `light` and the stored level is `maximal`
- **THEN** both hooks resolve `light`

#### Scenario: A hook that never reached the service keeps today's resolution
- **WHEN** no level was ever stored for the client
- **THEN** the hooks resolve from the environment, then the machine configuration, then the default

#### Scenario: A cleared saved level stops outranking the machine configuration
- **WHEN** the stored level is `maximal`, the machine configuration says `light`, and the prompt hook's next session fetch says that no saved level is in force
- **THEN** the hooks drop the stored level and run at `light`

#### Scenario: A stored level that no fetch renewed for a day stops outranking the configuration
- **WHEN** the stored level is `maximal`, no fetch has renewed it for more than one day, and the machine configuration says `light`
- **THEN** both hooks resolve `light`

#### Scenario: A stored Off still lets a later level arrive
- **WHEN** the stored level is `off` and the person then saves `light`
- **THEN** a prompt hook session fetch within five minutes stores `light`, and the hooks run at `light`

#### Scenario: A stored Off asks at most once every five minutes
- **WHEN** the stored level is `off` and the hook home received it less than five minutes ago
- **THEN** the prompt hook injects nothing and makes no session fetch

#### Scenario: A stored Off dated in the future holds until the service answers
- **WHEN** the stored level is `off`, its receipt time and file time are later than the hook's clock, and the service cannot be reached
- **THEN** the prompt hook injects nothing and both hooks resolve `off`

#### Scenario: A stored Off whose file time is in the future still asks
- **WHEN** the stored level is `off`, its file time is later than the hook's clock, and the person has since saved `light`
- **THEN** the next prompt hook session fetch stores `light`, and the hooks run at `light`

#### Scenario: A fetch that carries Off marks nothing as shown
- **WHEN** a prompt hook session fetch carries the saved level `off` with session context
- **THEN** the prompt hook injects nothing and keeps its continuity token and delivery markers unchanged
