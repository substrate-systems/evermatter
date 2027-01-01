## MODIFIED Requirements

### Requirement: Terminal secret scrubber at the shared dispatcher

An always-on deterministic secret and authorization-bearer scrubber SHALL run at the
dispatcher shared by MCP, REST, Hosted, CLI, and retrieve/inject hooks over the final
result of every command. It SHALL cover successful content, raised/returned errors,
governance inspection and authoring, authorization-session lifecycle, receipts and
mutation previews, diagnostics, warming/unavailable responses, and every other control
envelope before serialization. It SHALL run when no governance policy exists and SHALL
be non-disableable whenever governance is active. No rule option, scope, grant, purpose,
surface, owner status, error handler, or control route MAY bypass, weaken, or disable it.

The scrubber has one owner exception. When a caller without any restriction reads, through
`read_page`, a Source page that carries `kept_on_request: true`, the page's body SHALL pass
without the scrubber. An authorization-session bearer in it SHALL still be scrubbed, and so
SHALL every other field of the reply. The exception SHALL NOT apply to a client that names
itself as ChatGPT, to raw content, to an error, a receipt or a log, or to any other command.

The closed governance option registry SHALL NOT contain `credential_scrubber`. Every
authored occurrence or legacy spelling/value, including `false`/`off` and `true`/`on`,
SHALL be a compile ERROR that leaves the immutable active tuple unchanged, blocks
ordinary content serving while the enrolled workspace is invalid, and requires a
reviewed owner migration removing the field. It MUST NOT be normalized into permission
to emit a secret. The scrubber MAY structurally allowlist registered identifier fields
such as content hashes, refs, and policy fingerprints only when their values do not
match an authorization bearer or registered secret form.

The authorization-bearer matcher SHALL be generated from the canonical bounded bearer
parser: exact 70-byte ASCII `as1.` plus 22-character canonical unpadded base64url locator,
`.` plus 43-character canonical unpadded base64url 32-byte secret. Candidate scanning
SHALL call the same decode/re-encode validation and MUST NOT use an independently edited
regex, alphabet, padding rule, or length. Thus every credential the parser accepts is
also scrubbed wherever it is not the exact typed issuance exception.

The only bearer exception SHALL be the exact `issued_credential.bearer` occurrence in a
successful authorization-session `open` or `rotate` response after route-variant/schema
validation and equality with the just-minted non-serializable request-context value.
That exception SHALL remain non-disableable and non-extensible; any duplicate, wrong
field, malformed response, error, receipt, log copy, or other envelope SHALL be scrubbed
and malformed issuance SHALL refuse.

#### Scenario: Credential blocked on an ungoverned vault

- **WHEN** any content or control result contains a private key, API-key-shaped token, or
  authorization-session bearer and the protected registry proves never-enrolled state
- **THEN** the value does not cross the boundary and a content-safe notice reports the
  block

#### Scenario: Structural identifiers are not false positives

- **WHEN** a result contains registered content hashes, fingerprints, and `exomem://`
  refs that are not bearer or secret forms
- **THEN** the scrubber leaves them intact

#### Scenario: Every surface and envelope family is covered

- **WHEN** the same secret-shaped value appears through MCP, REST, Hosted, CLI, or the
  retrieve/inject hook in content, error, governance, session, receipt, diagnostic,
  warming, or other control output
- **THEN** every copy is scrubbed at the shared terminal boundary

#### Scenario: Active policy cannot disable scrubbing

- **WHEN** one or multiple scopes/items attempt to author any `credential_scrubber`
  option, including a legacy off value
- **THEN** compilation fails with an owner migration finding, no new generation
  activates, enrolled content serving fails closed until repair, and all emitted
  error/control envelopes remain scrubbed

#### Scenario: Mixed decisions cannot weaken the terminal boundary

- **WHEN** an output aggregates items with different scopes, purposes, grants, levels,
  or option conflicts and one contains a secret
- **THEN** the final scrubber removes the secret independently of every per-item decision
  and aggregation order

#### Scenario: Issuance exception remains exact

- **WHEN** successful open/rotate carries its just-issued value once in the typed field
  and the same bearer also appears in another field or envelope
- **THEN** only the exact typed occurrence may cross; every other copy is scrubbed and an
  invalid issuance shape refuses

#### Scenario: L6 raw content remains exact only when scrub-safe

- **WHEN** an L6 governed or registry-proven never-enrolled raw read contains no
  registered secret or canonical authorization bearer, and the page keeps no text on request
- **THEN** `content` is byte-for-byte the immutable file snapshot and `content_hash` is
  the hash of those exact raw bytes

#### Scenario: L6 secret hit refuses raw without changing hash semantics

- **WHEN** the same L6 raw snapshot contains a registered secret or canonical bearer
- **THEN** the terminal boundary omits `content` and returns deterministic content-free
  `SECRET_BLOCKED`; it does not label a redacted rendering as raw
- **AND** any otherwise-authorized `content_hash` and every stale-edit comparison remain
  computed over the complete unmodified raw file bytes

#### Scenario: Every surface is covered

- **WHEN** the same restricted query is issued over MCP, REST, and CLI (including
  the retrieve-inject hook path)
- **THEN** all three responses carry field-identical projections with no
  sub-notice paths or excerpts

#### Scenario: The owner reads a page that was kept on request

- **WHEN** a caller without restriction reads such a page with `read_page`
- **THEN** the body arrives whole, except an authorization-session bearer
- **AND** the same value in any other field or reply is scrubbed
