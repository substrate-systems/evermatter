## ADDED Requirements

### Requirement: Warm and maintenance threads give way to requests

Each serving-process thread that runs a whole-vault pass, warm-up, maintenance or deferred replay, except the store thread, SHALL yield to requests or start after a quiet gap. It MAY stay only when a request needs its product at once, stating why where it starts. A yielding thread's whole-vault steps SHALL run in its bulk scope, and it SHALL NOT wait while holding a mutation boundary. Passes beside one request SHALL share one progress floor.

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

#### Scenario: A background native pool has a bounded thread count

- **WHEN** a native thread pool serves background work
- **THEN** its thread count is bounded, so it leaves cores to requests

### Requirement: A new collection reaches recall within seconds

Once a collection's declaration lands in the vault, in file mode, beside a collection store or in store mode, the serving process SHALL ask for the index build that lists it, without waiting for a recall. That build, the catalogue fold and the owner-map build after it SHALL each start no sooner than a short gap after its own last build, instead of the coalescing gap, and SHALL make no running build give way. A save of rows alone SHALL NOT ask for the short gap.

#### Scenario: The next recall lists a collection that was just made

- **WHEN** an agent creates a collection inside the coalescing gap of an earlier build, and its declaration has landed
- **THEN** the builds that list it start within the short gap, and a recall after them lists it from a current map

#### Scenario: Many new collections in a row stay bounded

- **WHEN** an agent creates several collections one after another
- **THEN** two index builds never start closer together than the short gap

#### Scenario: A save of rows gains no build

- **WHEN** an agent saves rows to a Records collection that recall already lists
- **THEN** the save asks for no build with the short gap, and beside a collection store it asks for no build at all

#### Scenario: A map owed from before the index build is built at the newer key

- **WHEN** a request owes its owner map at the freshness key it read, and an index build then records a newer key
- **THEN** the pass after that build builds the map at the index's own key, and asks for no further index build

### Requirement: Requests keep their time beside background work

A contention drill on a scratch vault SHALL run a fixed request mix alone and beside every inventoried thread at work. The mix SHALL hold an activation with a restricted caller, a find and a save acknowledgement. Over the median of five repeats, each request's p95 beside the background work SHALL be at most 1.5 times its p95 alone. Every background job SHALL still finish within its progress floor. The nightly latency measurements SHALL run one repeat of the drill.

#### Scenario: The drill holds requests within the bar

- **WHEN** the contention drill runs the request mix beside every inventoried thread at work, five times
- **THEN** each request's median p95 is at most 1.5 times its median p95 alone
- **AND** every background job finishes within its progress floor
