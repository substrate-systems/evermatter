## ADDED Requirements

### Requirement: A domain's capture value only lowers
A domain MAY carry its own `proactive_capture` value, stored on its registry entry in the vault, not in the shared engagement configuration. The value in force for a page SHALL be the lowest of the vault-wide value and the values along its domains' chains. A domain SHALL NOT raise the vault-wide value, so that no domain overrides a deliberate vault-wide `off`.

#### Scenario: A subject value never raises capture
- **WHEN** the vault-wide value is advisory and a domain carries silent
- **THEN** the value in force for that domain is advisory

## MODIFIED Requirements

### Requirement: The envelope derives from prominence with explicit overrides

Three classes SHALL carry a configurable disposition drawn from a class range:
`proactive_capture` {off, advisory, silent}; `link_acceptance` {off, advisory,
confirm-shortcut}; `structural_suggestions` {off, advisory}. Two SHALL be
fixed: `hygiene_writes` silent and `restructure_execution` confirm — any
attempt to change `restructure_execution` is governed solely by the
standing-delegation refusal below. `disclosure` SHALL carry no disposition and
SHALL be served marked governance-owned.

`confirm-shortcut` SHALL mean an inline single-action confirmation rendered
with the surfaced item — one action approving that one named acceptance. The
confirmation step itself is never skipped, so `confirm-shortcut` sits below the
`confirm` ceiling.

A disposition SHALL govern agent-initiated behaviour only: an explicitly
requested read or review is always served, matching the family-disposition
rule that quiet is silent, not clean.

Absent an explicit override, each configurable disposition SHALL be a pure
derivation from the active prominence level: `proactive_capture`
off/off/silent/silent for off/light/balanced/maximal; `link_acceptance` and
`structural_suggestions` off at prominence `off` and advisory otherwise. An
explicit override SHALL persist across engine restarts and prominence changes
until reset, SHALL be stored in the shared engagement configuration (the same
per-machine file prominence lives in — the envelope is machine posture by
design, while family dispositions travel with the vault), and SHALL be refused
when outside the class range. The active envelope — every class, its
disposition or governance-owned marker, and whether a disposition is fixed,
derived, or overridden — SHALL be served by bootstrap and SHALL be inspectable
from the same surface that lists family dispositions, structurally separated
from the family rows so the two vocabularies never share a column. A reset
SHALL restore pure derivation for the named class.

The resolved `proactive_capture` value, the disposition lowered by the domains of
what is being saved, SHALL bound what the involvement level's Records disposition
and a workflow contract's proactive capture do. A Records disposition SHALL hold
when the resolved value is `off`, and SHALL ask at most when it is `advisory`,
whether the vault-wide disposition or a domain set it. A workflow contract SHALL
permit proactive capture only when the resolved value is `silent`.

The existing triage surface SHALL support `exomem://envelope/<action-class>`
before family and item references. Its `action` SHALL be an allowed disposition
or `reset`; it SHALL refuse irrelevant `until` and `expected_fingerprint`,
delegate the canonical class refusal unchanged, and return class, ceiling,
disposition, provenance, and the stable envelope ref. This adds no tool input
parameter.

#### Scenario: An override outlives a prominence change and a restart

- **WHEN** `proactive_capture` is explicitly set `advisory` while prominence is
  `maximal`, prominence is then changed to `balanced`, and the engine restarts
- **THEN** the served envelope still carries `proactive_capture: advisory`,
  marked as an override, and every other configurable class re-derives from
  `balanced`

#### Scenario: Out-of-range dispositions are refused

- **WHEN** `link_acceptance` is set to `silent`, or `structural_suggestions`
  to `confirm-shortcut`
- **THEN** each request is refused naming the class's range and nothing changes

#### Scenario: Reset restores derivation

- **WHEN** the `proactive_capture` override is reset at prominence `balanced`
- **THEN** the served disposition returns to `silent` and is marked derived

#### Scenario: Class off never blocks an explicit request

- **WHEN** `structural_suggestions` is `off` and the user explicitly requests a
  structural review
- **THEN** the review is served, and only agent-initiated surfacing is absent

#### Scenario: An explicit vault-wide value bounds the Records disposition

- **WHEN** the involvement level is maximal, `proactive_capture` is explicitly
  set `advisory`, and a note's recurring items would be filed
- **THEN** the disposition asks and does not file them, and with `off` it holds
