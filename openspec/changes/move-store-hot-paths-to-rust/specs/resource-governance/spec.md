## ADDED Requirements

### Requirement: Whole-vault background passes run their walks and builds in a low-priority child

A whole-vault background pass SHALL run its read-heavy walk or its build in a supervised child process. The child SHALL run at lower CPU priority than the request process, where the platform allows it. A pass stays in the request process only when the pass inventory names a reason. A child SHALL keep a progress floor, so a busy service slows background work but never stops it. A setting SHALL return each moved pass to the request process.

#### Scenario: The freshness reconcile walks in the child

- **WHEN** the service serves requests and the store-mode freshness reconcile is due
- **THEN** the reconcile's walk runs in the child process
- **AND** the request process runs no reconcile walk

#### Scenario: A stopped child loses no work

- **WHEN** the child process stops in the middle of a pass
- **THEN** the next child resumes the pass
- **AND** no outside edit that the pass would have found is lost

### Requirement: The background child never writes the store

The child SHALL hold no store writer and SHALL NOT write a store database. It SHALL open every store connection read-only, with `mode=ro` or `query_only`. It SHALL talk to the serving process only over an inherited pipe whose other end only the serving process holds. The serving process SHALL import the paths that the child reports through its own store path, as it imports outside edits today.

#### Scenario: The serving process imports an edit that the child found

- **WHEN** the reconcile's walk in the child finds an outside edit
- **THEN** the child reports the edit's path over the pipe
- **AND** the serving process imports the edit through its own store path

#### Scenario: A store write from the child fails

- **WHEN** code in the child tries to write the store
- **THEN** the write fails at the child's read-only store connection
- **AND** the store's rows do not change

### Requirement: The background child has a memory bound

The contention drill SHALL report the child's peak resident memory. Its baseline is the serving process alone, with every moved pass returned to it by its setting. Over the median of five repeats, the serving process and the child together SHALL peak at most 1.25 times the baseline.

#### Scenario: The drill bounds the child's memory

- **WHEN** the contention drill runs the request mix beside every inventoried thread at work, five times
- **THEN** it reports the child's peak resident memory
- **AND** the serving process and the child together peak at most 1.25 times the serving process's peak with every pass returned to it

### Requirement: A product built in the child reaches requests in bounded steps

When the request process uses a pass's product from memory, the child SHALL build that product. It SHALL write the product to a derived file of its own in the state root. That file SHALL hold no canonical data, and the child SHALL be able to rebuild it from the store. The serving process SHALL read the file read-only in bounded steps, never in one load that holds the GIL.

#### Scenario: A background build does not stretch the lexical stage

- **WHEN** the child builds the store corpus product while activation runs on the harness's store-mode arm with a restricted caller
- **THEN** the activation lexical stage's p95 is at most 1.5 times its p95 with no build running

### Requirement: Warm and maintenance threads give way to requests

Every thread in the serving process other than request threads and the store thread SHALL take a treatment that the thread inventory names. It SHALL move to the background child, yield to requests between units of work, or start after a quiet gap in requests. A waiting thread SHALL start anyway when its maximum wait, its progress floor, passes. A native thread pool that serves background work SHALL have a bounded thread count. A setting SHALL return each thread to its earlier behaviour.

#### Scenario: A yielding thread parks while a request runs

- **WHEN** an activation arrives while a yielding maintenance thread works
- **THEN** the thread parks at its next yield point until the activation ends or its longest yield passes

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
