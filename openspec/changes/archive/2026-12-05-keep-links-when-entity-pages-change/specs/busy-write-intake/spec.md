## ADDED Requirements

### Requirement: An untyped link to a page that exists is refused before queueing

Before a `create_note` or `edit_note` save queues, the intake SHALL refuse a plain link or generic relation it adds to a target that resolves, with its commit's code and options.
It SHALL judge from a warm corpus and link resolver within the declared check's budget.
An unresolved target, a cold index, a spent budget, or an open save that may set a page's frontmatter SHALL leave the save queued.

#### Scenario: A busy save's plain link to an existing page is refused
- **WHEN** a busy `create_note` adds `- links_to [[Hub]]` under `## Relations` and the page Hub exists
- **THEN** the call is refused with `PLAIN_LINK_REFUSED` and its options, and nothing queues

#### Scenario: A forward link still queues
- **WHEN** a busy `create_note` adds a plain link to a page that does not exist yet
- **THEN** the save queues

#### Scenario: An edit that keeps an existing plain link queues
- **WHEN** a busy `edit_note` changes a page that already holds a plain link and adds none
- **THEN** the save queues

#### Scenario: A queued supersede is not counted
- **WHEN** a supersede of the page is queued ahead and a later busy `edit_note` adds a plain link on it
- **THEN** the later save may be refused at call time, and a resend after the supersede commits judges the retired page

#### Scenario: A save queued ahead leaves the link to the replay
- **WHEN** a queued `edit_note` changes a page and a later busy `edit_note` adds a plain link on that page
- **THEN** the later save queues, and its replay judges the link against the page the earlier save left

## MODIFIED Requirements

### Requirement: A save its arguments condemn is refused, not queued

Before the intake accepts a save, the server SHALL apply its argument-only checks: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A save that one of them refuses SHALL get that refusal at once and SHALL NOT be queued, also when the terminal egress filter faults. A refusal that reads vault state SHALL stay at the replay, except the declared value and untyped-link refusals that the requirements below define.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose decided item exceeds its size cap
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE`
- **AND** the intake holds only the earlier saves

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** an owner sends an edit of a page that a queued save will create
- **AND** that queued save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake holds only the earlier saves
