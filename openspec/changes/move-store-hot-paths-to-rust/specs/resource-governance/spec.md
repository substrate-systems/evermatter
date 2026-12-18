## ADDED Requirements

### Requirement: Warm and maintenance threads give way to requests

Each thread in the serving process other than request threads and the store thread SHALL yield to requests or start after a quiet gap. It MAY stay as it is only when a request needs its product at once, with the reason stated where it starts. A yielding thread SHALL run each whole-vault step in its bulk scope, and SHALL NOT wait while holding a mutation boundary. Passes that meet one request SHALL share one progress floor. Background native pools SHALL have bounded thread counts.

#### Scenario: A yielding thread parks while a request runs

- **WHEN** an activation arrives while a yielding maintenance thread works
- **THEN** the thread parks at its next yield point until the activation ends, its cap per yield passes, or its progress floor stops the wait

#### Scenario: The reconcile's binding check gives way to a request

- **WHEN** a store-mode sweep that holds no mutation boundary checks the media bindings of pages outside the store while a request runs
- **THEN** the check waits before its next page until the request ends, its cap per yield passes, or its progress floor stops the wait

#### Scenario: Passes beside one request share one floor

- **WHEN** several yielding passes run beside one long request
- **THEN** together they work no longer than one pass's progress floor allows

#### Scenario: A waiting thread starts after requests go quiet

- **WHEN** a waiting warm-up thread is due while requests are in flight
- **THEN** it starts only after requests have been quiet for its gap

#### Scenario: A waiting thread starts by its maximum wait

- **WHEN** requests arrive without a quiet gap for longer than a waiting thread's maximum wait
- **THEN** the thread starts when its maximum wait passes

### Requirement: Requests keep their time beside background work

A contention drill on a scratch vault SHALL run a fixed request mix alone and beside every inventoried thread at work. The mix SHALL hold an activation with a restricted caller, a find and a save acknowledgement. Over the median of five repeats, each request's p95 beside the background work SHALL be at most 1.5 times its p95 alone. Every background job SHALL still finish within its progress floor. The nightly latency measurements SHALL run one repeat of the drill.

#### Scenario: The drill holds requests within the bar

- **WHEN** the contention drill runs the request mix beside every inventoried thread at work, five times
- **THEN** each request's median p95 is at most 1.5 times its median p95 alone
- **AND** every background job finishes within its progress floor
