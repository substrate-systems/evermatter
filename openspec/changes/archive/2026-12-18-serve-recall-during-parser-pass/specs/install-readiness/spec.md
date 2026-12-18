## ADDED Requirements

### Requirement: Readiness reports a running parser pass

During a parser upgrade, readiness SHALL report the state in `retrieval.parser_pass`. Only a probe with proven loopback origin SHALL include progress and both parser versions. The pass SHALL NOT change readiness or takeover eligibility.

#### Scenario: A running parser pass is reported without changing readiness

- **WHEN** a ready process receives a probe with proven loopback origin during a parser upgrade
- **THEN** readiness reports `retrieval.parser_pass.state` as `running` with both parser versions and counts from a valid cursor
- **AND** `status`, `retrieval.state`, `admitted` and `reasons` are the same as without the pass

#### Scenario: Parser diagnostics time out

- **WHEN** a parser progress read exceeds its probe budget while the process is ready
- **THEN** the probe reports the parser state as `unknown` and returns the ready verdict
- **AND** later probes can reuse that readiness proof and obtain fresh parser diagnostics

#### Scenario: A remote probe reaches the worker over loopback

- **WHEN** the service manager forwards a remote probe over the worker's Unix socket
- **THEN** the parser block reports only the state
- **AND** a later local probe with the service manager's proof can still read the figures

#### Scenario: An older supervisor forwards the probe without proof

- **WHEN** a managed worker receives a readiness probe without proof of loopback origin
- **THEN** readiness reports the parser pass state alone

#### Scenario: The cursor does not cover this revision

- **WHEN** a commit between batches or a removal during a batch invalidates the cursor's counts
- **THEN** the pass reports unknown page counts until it finishes
- **AND** the worker continues without recounting the vault for progress

### Requirement: An unattended upgrade does not wait for a parser pass

An unattended upgrade SHALL report the pass and any available progress when its promoted-worker probe shows a running pass. It SHALL finish without waiting for the pass.

#### Scenario: An upgrade finishes during a parser pass

- **WHEN** the installer verifies that the promoted worker serves and its parser pass runs
- **THEN** the upgrade prints the pass's state and any available progress
- **AND** the upgrade finishes
