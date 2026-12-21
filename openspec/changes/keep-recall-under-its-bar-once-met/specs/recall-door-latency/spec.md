## ADDED Requirements

### Requirement: A nightly series times the core read doors over HTTP

The latency measurements SHALL include a door series that starts a warmed, served service and times six doors:
- `recall_context` over MCP with a turn;
- the hook's per-prompt session fetch, run through the hook script's own entry point as a client runs it;
- `search_memory` over MCP;
- `read_page` over MCP;
- `bootstrap` over MCP;
- `query_records` over MCP.

The series harness SHALL import nothing from `evermatter`. It SHALL reach the service only through HTTP, the CLI and the hook script.

#### Scenario: The hook door is timed as a client calls it
- **WHEN** the series times the hook door
- **THEN** it runs the hook script with the hook's JSON input on stdin and times the whole call
- **AND** the script's session budget is extended, so latency past the hook's cut-off is recorded


### Requirement: A run can measure a chosen read engine

A run MAY set the served service's read engine to `off`, `shadow` or `on` on both arms. Each verdict SHALL record the setting, or that it was unset.

#### Scenario: A run measures a chosen read engine
- **WHEN** a run sets the read engine to `shadow`
- **THEN** both arms' services run with that read engine
- **AND** each verdict document states `shadow`

### Requirement: The reference vault and the writer exercise the real paths

The reference vault SHALL hold skills, Records collections with rows, marked pages and domain profiles with repository goals. These SHALL be created through the public write commands, except the domain and project-key schema files that no public command writes, at counts that the declared reference profile sets, and SHALL never be copied from a real vault. A writer SHALL save pages during the series at the rate that the profile declares.

#### Scenario: Reads after a write are in the sample
- **WHEN** the series runs
- **THEN** some timed reads follow a write that the writer saved in the same run
- **AND** the verdict states the share of timed reads that followed a write

### Requirement: Each door's verdict comes from a paired tail test on one runner

Each run SHALL interleave the reference arm and the candidate arm on one runner. For each door, T SHALL be the reference arm's own p95 in that run. The verdict SHALL be:
- `missed` when the candidate's share of calls above T × 1.1 is at least twice the reference's share above T, and a one-sided two-proportion test rejects equality at 0.95;
- `unknown` when samples fall below the profile's minimum, the service fails to start, or the instrument faults;
- `met` otherwise.

#### Scenario: A slow runner cannot produce a miss
- **WHEN** the runner is slow and both arms slow down by the same factor
- **THEN** the door's verdict is `met` or `unknown`, never `missed`

#### Scenario: A tail regression is caught
- **WHEN** the candidate is as fast as the reference on most calls but much slower on a few
- **AND** the share of its calls above T × 1.1 is at least twice the reference's share above T, and the test rejects equality
- **THEN** the door's verdict is `missed`

#### Scenario: Too few samples is unknown, never met
- **WHEN** a door has fewer samples than the profile's minimum
- **THEN** that door's verdict is `unknown`

### Requirement: Each verdict document states its evidence

Each verdict document SHALL state the door, the candidate tree, the reference, the read engine setting, the sample counts, both shares, T, each arm's p50 and p95, request-thread CPU, waiting and stage spans. Each sample SHALL keep the door wall time, the filter and the receipt as top-level fields when the service returns them.

#### Scenario: A verdict can be checked from its document
- **WHEN** a door's verdict is `missed`
- **THEN** its document holds both shares, T and the sample counts that the test used

### Requirement: An armed door is judged by its armed instrument

When a door is armed, the tag `recall-ratchet/<door>` SHALL name the commit whose harness, profile, cases, bars and hook budget constant judge that door. A cut SHALL take only the service and the hook script from the candidate tree. Only the release App SHALL be able to create, move or delete a `recall-ratchet/*` tag.

#### Scenario: A pull request that loosens a bar changes nothing
- **WHEN** a candidate tree changes a door's bar or the reference profile
- **AND** that door is armed
- **THEN** the cut judges the door with the bar and profile from the door's tag

### Requirement: An armed cut refuses only a confirmed miss

For each armed door, the release cut SHALL rerun a first `missed` verdict once. It SHALL refuse the cut only when the rerun is also `missed`, and the refusal SHALL name the door, both shares and T. Before a door is armed, the cut SHALL NOT refuse on that door.

#### Scenario: Before arming, a miss does not stop a release
- **WHEN** a door has no `recall-ratchet/<door>` tag
- **AND** the candidate's verdict for that door is `missed`
- **THEN** the cut proceeds and records the verdict

#### Scenario: After arming, a confirmed regression is refused
- **WHEN** a door is armed
- **AND** the candidate's verdict is `missed` twice in a row
- **THEN** the cut refuses and names the door, both shares and T

### Requirement: An armed cut never refuses on unknown and reuses only met

For each armed door, the release cut SHALL rerun an `unknown` verdict up to the acceptance gate's run limit. It SHALL NOT refuse on a final `unknown`, and SHALL write on the release page that recall latency is unverified for that door. The cut SHALL reuse only a `met` verdict, and only for the same candidate tree and armed tag.

#### Scenario: An unknown result is visible but does not refuse
- **WHEN** a door is armed
- **AND** every run for the candidate ends `unknown`
- **THEN** the cut proceeds
- **AND** the release page states that recall latency is unverified for that door

### Requirement: A persistent unknown opens one issue

When the nightly series reports `unknown` for one door three nights in a row, the workflow SHALL open one issue labelled `recall-ratchet`, or update the open one. The issue SHALL name the door and the outcome only.

#### Scenario: Three unknown nights open one issue
- **WHEN** a door's nightly verdict is `unknown` on three consecutive nights
- **THEN** exactly one open `recall-ratchet` issue names that door

### Requirement: Each door arms on its own live bar

The arm workflow SHALL create a door's tag only when the series on that release gave a verdict other than `unknown`, and the dispatch states that the installed service met that door's live bar over at least 24 hours. When a door arms, every armed door whose live bar still holds SHALL move to the same release. The arm workflow SHALL run only with the owner's approval.

#### Scenario: One door arms without the others
- **WHEN** the installed service meets the live bar of `read_page` only
- **AND** the owner approves the arm dispatch for `read_page`
- **THEN** only `recall-ratchet/read_page` is created

### Requirement: Each door's live bar is named

The live bar of each door SHALL be:
- `recall_context`: `activation-live-warm`, and `programme-public-warm` for that operation;
- `search_memory`, `read_page`, `bootstrap` and `query_records`: `programme-public-warm` for that operation;
- the hook door: a ready share of at least 95% of prompts within the hook's budget, read from the hook's own outcomes.

#### Scenario: The hook door's live bar reads the hook's own outcomes
- **WHEN** the arm dispatch for the hook door states that its live bar was met
- **THEN** that statement rests on the hook's own outcome log, not on server-side activation rows

### Requirement: The owner can override one cut or re-arm, visibly

With the owner's approval, a maintainer SHALL be able to override one armed refusal with a written reason, re-arm a door, or re-arm a door's harness while keeping its bars. An overridden cut's release page SHALL state that the release shipped above an armed door's bar, with the reason. The override SHALL apply to that cut only.

#### Scenario: The override is visible and single-use
- **WHEN** the owner approves an override of an armed refusal with a reason
- **THEN** the release page states the override and its reason
- **AND** the next cut faces the ratchet again

#### Scenario: A harness-only re-arm keeps the bars
- **WHEN** the owner approves a harness-only re-arm for a door
- **THEN** the door's tag moves to the new commit
- **AND** the door's bars are the bars of its previous tag

### Requirement: The installed canary summarises the doors

The installed recall canary SHALL report once a day, for each of the six doors, the p95 and sample count of the service's own retained calls. It SHALL also report the share of prompts on which the hook's per-prompt fetch was ready within its budget, read from the hook's own outcomes. The canary SHALL report and SHALL NOT gate.

#### Scenario: A live miss is reported, not hidden
- **WHEN** a door's retained calls for the day miss its live bar
- **THEN** the summary states the miss with the p95 and the sample count
- **AND** no release or service action follows from it
