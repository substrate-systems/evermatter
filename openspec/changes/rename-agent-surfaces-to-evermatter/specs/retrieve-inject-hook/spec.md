## MODIFIED Requirements

### Requirement: Recall Injection Defaults Off

The `UserPromptSubmit` retrieve hook (`evermatter_retrieve_nudge.py`) SHALL keep its
current reminder-only `additionalContext` behavior unchanged unless
`EXOMEM_RETRIEVE_INJECT` is set truthy (per the repo's `_env_flag` truthy-parse
convention: unset, `""`, `0`, `false`, `no`, `off` — any case — count as unset).
The legacy `KB_RETRIEVE_INJECT` name is still accepted (aliased onto
`EXOMEM_RETRIEVE_INJECT` at startup). No inject-mode code path SHALL be reached,
and no network or subprocess call SHALL be attempted, when `EXOMEM_RETRIEVE_INJECT`
(nor its legacy alias) is set.

#### Scenario: Default install is untouched

- **WHEN** `EXOMEM_RETRIEVE_INJECT` is not set in the hook's environment
- **THEN** a `UserPromptSubmit` event that passes the existing min-chars and
  cooldown gates produces the exact same `additionalContext` reminder string
  the hook produces today
- **AND** no REST request or CLI subprocess is attempted
