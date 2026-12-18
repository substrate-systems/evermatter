## ADDED Requirements

### Requirement: Slow local commands identify overlapping thread CPU

On Linux, the local call ledger SHALL report a bounded sample of thread CPU for each command whose wall time reaches 10 seconds.
The sample SHALL name its window and source, the command thread's CPU and the process CPU.
It SHALL name up to six other threads with the largest CPU deltas, and a residual for exited or unmatched threads.
It SHALL distinguish incomplete coverage from a measured zero.
A fast command SHALL cost at most one shared task snapshot per second across the process.

#### Scenario: Another thread runs during a slow command

- **WHEN** a slow command overlaps measurable CPU use by another thread
- **THEN** the ledger row names the busiest other threads and their CPU deltas, separately from the command thread
- **AND** it marks a thread that runs reads for requests as shared
- **AND** its labels hold no digits, arguments, paths or stack text

#### Scenario: Delegated work ends before the command

- **WHEN** a thread that worked for the command exits before the exit snapshot
- **THEN** its CPU appears in the residual and is not attributed to another thread

#### Scenario: A thread id is reused

- **WHEN** a native thread id in the exit snapshot belongs to a thread with a different start time
- **THEN** the sample does not attribute the difference to that id

#### Scenario: Sampling fails

- **WHEN** the worker cannot read task counters
- **THEN** the command keeps its normal outcome and the sample reports unavailable or partial coverage

#### Scenario: Content-private logging

- **WHEN** a hosted or content-private worker records a call
- **THEN** the worker records no thread sample
