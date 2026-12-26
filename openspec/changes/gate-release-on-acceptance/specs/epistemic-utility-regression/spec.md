## MODIFIED Requirements

### Requirement: Paid probes are bounded and opt-in

Ordinary instrument tests SHALL run without model calls or network access. Paid probes SHALL require explicit execution selection, known pricing, per-phase limits and a total budget. The ledger SHALL reserve a conservative complete-pair amount before launch and retain unknown charges. Failure SHALL produce explicit outcome data without automatic frontier fallback or an expensive replay restart. An acceptance run is no paid probe.

#### Scenario: Remaining budget cannot cover the next pair

- **WHEN** the conservative reservation for the next pair exceeds the remaining cap
- **THEN** the pair is not started
- **AND** the report identifies unattempted coverage without imputing success

## ADDED Requirements

### Requirement: Acceptance journeys run for a release cut under a cap

The acceptance run SHALL play each journey case that says `acceptance: true` once on one candidate commit with a real agent, on a subscription, under a notional cap of 5 USD. It SHALL check the cap before each session, and SHALL count a session of unknown cost as a fixed amount and a play that left no record as its whole budget. It SHALL record a journey that the cap stopped, and SHALL end a journey at the first session that the provider did not serve.

#### Scenario: The cap is reached between journeys

- **WHEN** the counted spend reaches the cap before a journey starts
- **THEN** that journey is recorded as `cap-reached`

#### Scenario: The provider stops serving in mid-journey

- **WHEN** a session ends with an error of the provider or a usage limit
- **THEN** the journey starts no further session, and is `unavailable` unless a step had failed

### Requirement: Acceptance classifies a play from structured signals

The run SHALL classify a play from step statuses, recorded fault classes, the exit code and timeouts, never from the words of a model's answer. A failed step SHALL make the play `failed`, whatever stopped it later. A turn or a play that ran out of time SHALL be `timed-out`, because a product that hangs looks the same. Only an error of the provider or the network, or a usage limit, SHALL be `unavailable`.

#### Scenario: A play is stopped by its time limit

- **WHEN** a play reaches its time limit after a step had failed
- **THEN** the play is `failed`
- **AND** with no failed step it is `timed-out`

### Requirement: Public acceptance evidence holds verdicts only

The acceptance artifact and the run's log SHALL hold each step's status, fault class and checks, with the actor, the model and each journey's status. They SHALL NOT hold a cost, a raw session stream or the text of a fault, and SHALL give a usage limit of the account the same class as an outage.

#### Scenario: A session reports an account limit

- **WHEN** a session's stream names the account's usage or its reset time
- **THEN** the artifact gives the step the fault class `unavailable` and none of that text

### Requirement: Acceptance journeys gate a release and the outcome panel does not

The acceptance journeys SHALL gate a release cut through their evidence. The outcome panel that a release records SHALL stay evidence and SHALL NOT gate a release.

#### Scenario: The panel regresses

- **WHEN** a panel case scores lower than the previous version's
- **THEN** the release that the panel measured stays published and the panel report names the case
