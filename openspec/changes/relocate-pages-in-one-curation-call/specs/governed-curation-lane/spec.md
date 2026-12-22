## MODIFIED Requirements

### Requirement: Exact plan approval gates bounded execution

The first forward execution request SHALL require the exact `plan_id`, current
`expected_plan_fingerprint`, and a bounded one-line rationale. Under the vault
mutation boundary, the system SHALL revalidate the plan fingerprint and every
live binding, or a current relocation plan's seal, before recording approval. Approval SHALL bind only those bytes. Each `apply` or `resume` SHALL
run the approved plan's uncommitted steps in order, and `resume` only the
approved forward or compensation plan.

#### Scenario: Confirmed plan begins execution

- **WHEN** the agent invokes apply after explicit user confirmation with the
  exact current plan identity, fingerprint, and rationale
- **THEN** Exomem durably binds approval to that plan and runs its uncommitted
  steps in order until the run ends or the request budget is spent

#### Scenario: Resume tries to switch plans

- **WHEN** a resume request names a different or newly proposed plan from the
  plan whose approval is stored
- **THEN** the request is refused and neither plan advances

### Requirement: A preview that creates or moves notes asks the ownership question once

A curation preview whose agent-written plan holds `create-note` or `move` steps
for compiled notes SHALL carry one ownership question. The question SHALL name
each such step by its step id with the project the step assigns, state the
ownership test and the deferral rule from the guidance routes, and tell the
agent to correct a step's project before the user confirms. The question SHALL
NOT block the preview, change a step, or alter the plan's fingerprint.

#### Scenario: A split's children are each named

- **WHEN** a plan splits one note into two `create-note` steps, each with the project key `project-alpha`
- **THEN** the preview carries one ownership question that names both step ids with `project-alpha`
- **AND** the plan's fingerprint is the same as without the question

#### Scenario: A plan without note placement carries no question

- **WHEN** a plan holds only `edit` steps
- **THEN** the preview carries no ownership question

#### Scenario: A relocation names its project

- **WHEN** the agent previews a plan that a relocation derived
- **THEN** the preview carries no ownership question

## ADDED Requirements

### Requirement: A request runs as many steps as its budget allows

A request SHALL run one step at a time. Each step SHALL hold the vault mutation
boundary as hosted-mutation-safety's "Curation Holds The Boundary Only At
Canonical Seams" states, and its derived fan-out SHALL run before the next step
starts. A request SHALL stop starting steps by the next requirement's rule. It
SHALL then answer `executing` with `progress`: the plan's steps, the committed
steps and the steps this request ran.

#### Scenario: A run spans several requests

- **WHEN** an approved plan's steps take longer than one request budget
- **THEN** apply answers `executing` with `progress`
- **AND** each resume continues from the first uncommitted step, and the run
  completes in fewer requests than it has steps

#### Scenario: A foreground write arrives during a run

- **WHEN** another write waits for the vault mutation boundary while a step holds it
- **THEN** that write commits before the next step commits

#### Scenario: A step reads what the step before it wrote

- **WHEN** one request runs a step that binds a page which the step before it rewrote
- **THEN** the step finds its binding current and commits

#### Scenario: The process stops during a run

- **WHEN** the process stops after some steps of a request committed
- **THEN** a resume runs the remaining steps, and no step is lost or repeated

### Requirement: A request stops by the deadline its caller waits on

`apply`, `resume` and `apply-compensation` SHALL stop against the deadline that
the collection store waits on: a request SHALL NOT start a further step when the
time left would not cover its slowest step so far. For a caller that stops
waiting at that deadline, a request SHALL start no step once it has passed, and
a wait for the vault mutation boundary before a step commits SHALL end there. A
request that stops for its deadline SHALL answer `next_action: resume` with
`retry_after`.

#### Scenario: A call whose deadline passed starts no further step

- **WHEN** an `apply` or `resume` call over a connector reaches the deadline
  that its caller waits on before its next step
- **THEN** it starts no further step and answers its `progress` with
  `next_action: resume` and `retry_after`
- **AND** the next `resume` goes on from the first uncommitted step

#### Scenario: A wait for the boundary runs to the deadline

- **WHEN** another writer holds the vault mutation boundary until the call's
  deadline
- **THEN** the call answers `next_action: resume` with `retry_after`, and its
  `stopped` names the busy vault, instead of raising a refusal

### Requirement: A step's waits end at the deadline only before its commit

Each wait of a step for the vault mutation boundary that starts before the step
commits, the move or field-edit leaf's own included, SHALL end at its caller's
deadline, refused as busy with nothing written. A wait after the step committed
SHALL NOT be capped, so the step records its receipt.

#### Scenario: A step's own leaf waits for the boundary

- **WHEN** another writer takes the vault mutation boundary after a step
  recorded its state and holds it past the call's deadline, while the vault's
  own bound on a wait is longer still
- **THEN** the step's leaf stops waiting at the deadline, nothing is written,
  and the call answers `next_action: resume` with `retry_after`

#### Scenario: A step that committed records its receipt

- **WHEN** a step's move committed and another writer holds the boundary past
  the call's deadline before the step records its receipt
- **THEN** the step waits for the boundary and records its receipt as
  committed

### Requirement: A request that already holds the boundary runs its steps in that hold

A request that already holds the vault mutation boundary, as the episode
workflow and a revert do, SHALL run every step inside that one hold. Its
derived fan-out SHALL run once, when the hold ends, and not after each step.

#### Scenario: A revert runs several steps

- **WHEN** a revert runs a compensation plan of several steps
- **THEN** the steps run inside the revert's one hold, and the fan-out runs
  when that hold ends

### Requirement: A refusal after committed steps stops the request

A refusal of a request's first step SHALL be raised, unless it is a busy vault
at the request's deadline. After the request committed steps, no refusal SHALL
be raised. The request SHALL answer its
`progress` and `stopped`: the code, the reason, the stopped step and
`committed`. `committed` SHALL be true when the request knows the step's leaf
committed, false when it recorded the step refused, and null otherwise. The
next resume SHALL settle a null step from its witness.

#### Scenario: A busy vault refuses a request's first step

- **WHEN** the first step of a request meets a busy vault before the request's
  deadline
- **THEN** the request answers `MUTATION_BUSY` as an error and commits no step

### Requirement: A stopped request names the run's next action

After committed steps, `CURATION_RUN_BUSY` and `MUTATION_BUSY` SHALL keep the
phase `executing`, with `next_action` `resume`. Any other refusal after
committed steps SHALL return `stopped` with an honest `partial` or `blocked`
phase, and SHALL NOT be raised. An agent SHALL follow the answer's
`next_action`.

#### Scenario: A busy vault stops a request after a committed step

- **WHEN** a request committed a step and the next step's leaf meets a busy vault
- **THEN** the request answers with its `progress` and with `stopped`, which names
  `MUTATION_BUSY`, that step and `committed: false`
- **AND** the phase is `executing` and `next_action` is `resume`
- **AND** the next resume commits that step once

#### Scenario: Another refusal stops a request after a committed step

- **WHEN** a request committed a step and the next step meets a refusal that is
  not a busy run or vault
- **THEN** the request answers with its `progress` and with `stopped`, which
  names that refusal's code, and raises no error
- **AND** the phase is `partial` or `blocked`, as the run's receipts show

### Requirement: A relocation derives one sealed plan from a set of pages

`curation.relocate` SHALL take `pages` or one `review_ref`, and optionally
`to_project`, `folder` and `from_project`. Without `to_project` it SHALL only
rename the pages to their titles. It SHALL derive every step on the server,
read-only, from registry attributes, and SHALL seal one plan for the whole set.
The memory refs among `pages` SHALL resolve over one identity census.

#### Scenario: Forty pages move to a new project in one approval

- **WHEN** the agent relocates 40 pages of two projects, among them an entity and
  an insight, to a new project, and the user approves the one preview
- **THEN** every compiled page moves to its title-named path in the new project's
  folder, and the entity stays in its own folder, takes its title-named path
  there and changes its project field
- **AND** each page keeps its identity and records its old path in `moved_from`
- **AND** no page links to an old path
- **AND** each cited Source differs only in its project fields and in its
  rewritten back-references

#### Scenario: A relocation without a project renames only

- **WHEN** the agent relocates two pages without `to_project`
- **THEN** each page moves to its title-named path in its own folder
- **AND** no project field of a page or a Source changes

#### Scenario: The whole relocation is undone with one approval

- **WHEN** the owner approves the compensation of a completed relocation that
  nothing changed since
- **THEN** every moved page, edited Source and rewritten referrer returns to its
  bytes before the relocation, except the bare-title links that the unmove
  requirement names

### Requirement: A relocation that runs short of time goes on from its prepared steps

A relocation SHALL prepare its steps by the stop rule of the next requirement.
When it stops before the seal, it SHALL keep the prepared steps, seal nothing,
and answer `preparing` with `progress` and `next_action: relocate`. The same
relocation by the same caller SHALL go on from the kept steps and seal the plan
that one uninterrupted relocation would seal. A page saved after its step was
kept SHALL NOT refuse the seal.

#### Scenario: A long preparation seals over several calls

- **WHEN** preparing a relocation's steps takes longer than one request budget
- **THEN** each call answers `preparing` with its progress, and no call prepares
  a kept step again
- **AND** a later call seals the plan with the fingerprint that one uninterrupted
  relocation gives

#### Scenario: A page that changes between calls moves with the change

- **WHEN** another session saves a page after its move step was prepared and
  kept
- **THEN** the next call seals the plan
- **AND** the applied move carries the page with the save kept

### Requirement: A relocation answers before its caller stops waiting

A relocation SHALL stop before a step when the time left to the deadline that the
collection store waits on, less the room to keep its progress, would not cover the
slowest step so far, and SHALL answer `preparing` with its progress. It SHALL stop
the same way before the seal when it prepared a step in that call. A call that goes
on from kept progress SHALL prepare at least one step or seal.

#### Scenario: A call whose work ended inside the window answers preparing

- **WHEN** a relocation routed through the collection store ends its scan and
  derivation inside the window, with no time left for its first step
- **THEN** the caller receives `preparing` with its progress
- **AND** the next identical call goes on and seals

#### Scenario: A call whose scan or derivation outlasts the window is unconfirmed

- **WHEN** the scan or the derivation of a relocation routed through the store
  ends after the store stopped waiting
- **THEN** the caller hears that the outcome is unconfirmed, with the text that
  the same call goes on
- **AND** the call keeps its batch, and the same call made again goes on from it

### Requirement: A relocation chooses its batch once

A relocation by `review_ref` that stops before its first step SHALL keep the
batch it chose. The same relocation made again by the same caller SHALL go on
from the kept batch without choosing it again.

#### Scenario: A batch chosen by a scan that ended inside the window is chosen once

- **WHEN** a relocation by a review item's `review_ref` ends the scan that
  chooses its batch inside the window, with no time left for its first step
- **THEN** the call keeps the batch and answers `preparing` with its progress
- **AND** each later identical call goes on from the kept batch without scanning
  the corpus again, until the plan seals

### Requirement: A relocation keeps what its caller may not have heard

A relocation routed through the collection store SHALL keep its seal for the same
caller, and SHALL keep a refusal that ends after the store's deadline. The same
relocation made again SHALL be handed what was kept once, without preparing again,
a seal only while its run is still proposed with the same fingerprint. A relocation
on any other route, and a refusal that ends before the deadline, SHALL keep nothing.

#### Scenario: A repeat is handed the seal while it is proposed

- **WHEN** a store-routed relocation seals, whether or not the store stopped waiting
- **THEN** the same relocation made again returns the same run and fingerprint
  without reading the corpus again

#### Scenario: A repeat after the run was applied prepares afresh

- **WHEN** the run of a kept seal was applied before the same relocation is made
  again
- **THEN** the call derives afresh and is not handed the completed run

#### Scenario: A refused seal is given once

- **WHEN** `apply` refuses a kept seal, as when a registry identity changed
  after it was sealed
- **THEN** the relocation made again derives afresh, because the seal was given once

#### Scenario: A refusal that ended after the deadline is handed back once

- **WHEN** a store-routed relocation is refused after the store stopped waiting, whether by the
  seal or by the corpus scan that found its review item empty
- **THEN** the same relocation made again is refused with the same code and reason,
  without preparing or scanning again
- **AND** the call after that derives afresh

#### Scenario: A refusal that its caller heard is derived afresh

- **WHEN** a relocation is refused before the store's deadline and its cause is fixed
- **THEN** the same relocation made again seals from a fresh derivation

### Requirement: A relocation refuses invalid arguments before it reads the corpus

A relocation SHALL refuse arguments that no pages could satisfy before it reads
the corpus.

#### Scenario: A folder without a destination project reads nothing

- **WHEN** a relocation names a `folder` and no `to_project`
- **THEN** it is refused with `INVALID_RELOCATION` and the corpus is not read

### Requirement: An unconfirmed call says that the same call goes on only where progress is kept

When a call is acknowledged as pending (`MUTATION_ACKNOWLEDGEMENT_PENDING`), on
the in-process route and on the route through the collection store alike, its
outcome text SHALL say that the same call made again goes on only for a
`resume`, a `propose-compensation`, or a `relocate` whose progress is kept. Any
other call keeps the advice to retry with its original replay identity.

#### Scenario: A store-routed relocate says that the same call goes on

- **WHEN** a store-routed `relocate` call is acknowledged as pending
- **THEN** its remediation says that the same call made again goes on, and a
  `propose` keeps the replay-identity advice

### Requirement: A store-mode move commits its witness with the move

A curation `move` or `unmove` step in a store-mode vault SHALL commit its witness
in the same store transaction as the move, though its page is no planned write of
the batch. A step whose witness did not commit SHALL NOT complete.

#### Scenario: A move that changes a page's path completes in a store-mode vault

- **WHEN** a sealed run moves one page to a new path in a store-mode vault and is
  applied
- **THEN** the run completes, the page is at its new path and a committed receipt
  exists for the step

### Requirement: A blocked move is finished or retried only from what the vault shows

`resume` of a run blocked as uncertain on a `move` or `unmove` step with no rename
intent SHALL retry the step when its page is still at its old path with the sealed
bytes and nothing is at its destination. It SHALL record the step committed only when the source is absent, the
destination holds the sealed bytes and the store records the move. Otherwise it
SHALL stay blocked with no receipt and name what differs.

#### Scenario: A run blocked by a move that committed without its witness finishes

- **WHEN** a run is blocked as uncertain after its move committed without its witness
- **THEN** `status` offers `resume`, and `resume` records the step as recovered from
  the postcondition and completes the run

#### Scenario: A move that never started is retried

- **WHEN** a run is blocked as uncertain with no rename intent and its page is still
  at its old path with the sealed bytes
- **THEN** `status` offers `resume`, and `resume` moves the page once and completes
  the run with one committed receipt

#### Scenario: A page that changed after the move keeps the run blocked

- **WHEN** the moved page changed before `resume`
- **THEN** `status` offers no `resume`, `resume` raises `CURATION_OUTCOME_UNCERTAIN`
  naming the page, and no receipt is written

### Requirement: A move rewrites only live links

A move SHALL rewrite only the links that a write reads as live. A link inside a
code span or a fenced block SHALL keep its bytes, on every page and not only on an
append-only Source.

#### Scenario: A page that quotes a link in code is still moved

- **WHEN** a page links the moved page both live and inside inline code
- **THEN** the move repoints the live link and leaves the quoted link unchanged

### Requirement: Kept steps go on only for the caller who kept them

A relocation SHALL go on from kept steps only for a caller with the same
audience, purpose and connector ceiling as the caller who kept them. Any other
caller SHALL prepare its own plan.

#### Scenario: A caller under another ceiling prepares its own plan

- **WHEN** the owner's relocation stops with kept steps, and an owner client
  whose connector ceiling withholds one referrer makes the same relocation
- **THEN** the client seals the plan that its own relocation gives, which counts
  only the referrers it sees
- **AND** its apply completes

### Requirement: A relocation lists what it cannot change and seals the rest

A page that the lane cannot change SHALL be listed under `refused` with its
code, and the other pages SHALL still seal. A cited Source whose correction its
leaf refuses at preparation SHALL be listed under `refused` and keep its keys,
and the relocation SHALL go on without it.

#### Scenario: A Source that its leaf refuses is listed

- **WHEN** the leaf refuses the correction of one cited Source at preparation
- **THEN** the relocation seals, the Source is listed under `refused` with that
  code, and the other Sources gain the new key

### Requirement: A relocation plan holds one step per change

A derived relocation plan SHALL hold:

- a `move` with a `fields` patch for each page whose path changes, which
  rewrites the links to that page itself;
- a pointer `edit` for each page whose path stays and whose fields change;
- an `edit` of the project fields of each Source that a relocated page cites.

It SHALL hold no `repoint-links` step.

#### Scenario: A page whose path stays is corrected in place

- **WHEN** a relocation changes the project of a page whose type has no project folder
- **THEN** the plan edits that page's project fields and does not move it

#### Scenario: A relocation derives no link rewrite step

- **WHEN** a relocation moves 40 pages that other pages link to
- **THEN** the plan holds a `move` step for each page and no `repoint-links` step

### Requirement: A relocated page lands where the writer would put it

A compiled page's destination SHALL follow its note type's folder and the
project registry as the plan leaves it. Its filename SHALL follow its title
under the vault's filename style. A name that a file, a moved page's lineage,
an earlier move of the plan or another live page's title holds SHALL take the
writer's number, so the page never takes over another page's bare links.

#### Scenario: Another page holds the title

- **WHEN** a relocated page's title is the title of another live page
- **THEN** the page moves to its title's name with the writer's number

### Requirement: A plan may split its link rewrite by referring page

A `repoint-links` step MAY take `referrers`, the referring pages it rewrites. A
step without `referrers` SHALL rewrite every page that links to a page an
earlier `move` of the plan moves. A plan's `repoint-links` steps SHALL be its
last steps and SHALL follow a `move` step. A plan with more than one such step
SHALL give each step `referrers`, and no referring page SHALL be named by two
steps.

#### Scenario: Two link rewrites name one page

- **WHEN** an agent-written plan names one referring page in two
  `repoint-links` steps
- **THEN** proposal refuses the plan with `CURATION_STEP_INVALID`

### Requirement: A move with more linking pages than one step rewrites is left out

A relocation SHALL NOT seal a move whose linking pages exceed one move step's
bound, because one step holds the vault mutation boundary while it rewrites
them all. It SHALL record such a page through the review item's refusal record,
with the reason "too many linking pages for one step", and its reply SHALL list
the page under `too_many_linking_pages`, apart from the refused pages. The
other pages SHALL still seal.

#### Scenario: One page has more linking pages than the bound

- **WHEN** a relocation renames several pages, and one of them has more linking
  pages than one move step rewrites
- **THEN** the reply lists that page under `too_many_linking_pages` and not
  under `refused`
- **AND** the plan moves the other pages, each with the pages that link to it
- **AND** the page that was left out keeps its path and its bytes after `apply`

### Requirement: A relocation keeps every key that another page still needs

A cited Source SHALL gain the destination key. It SHALL lose the replaced key
only when no citer outside the set still carries that key. A citer that links
the Source by one of its earlier paths SHALL count. A key that the plan
registers SHALL stay registered after the plan's compensation, and the
relocation's summary SHALL say that the plan registers it.

#### Scenario: A Source shared with a page that stays keeps the old key

- **WHEN** a relocated page and a page outside the set both cite one Source
- **THEN** the Source gains the new key and keeps the old key

#### Scenario: A page cites a Source by its earlier path

- **WHEN** a Source moved before, and a page outside the set that carries the
  old key still cites the Source's earlier path
- **THEN** the Source keeps the old key

### Requirement: A new project's folder is one portable name

`folder` SHALL be one portable folder name, the name the vault's writer would
give it, and the registry SHALL record it as a quoted scalar. Any other
`folder` SHALL be refused with `INVALID_RELOCATION`, and nothing SHALL be
written.

#### Scenario: A new project's folder is named

- **WHEN** the agent relocates pages to a new key with `folder`
- **THEN** the pages move into that folder and the registry records it for the key

#### Scenario: A folder that is not one portable name

- **WHEN** the agent relocates pages to a new key with a `folder` that holds a
  path separator or a colon
- **THEN** the relocation refuses with `INVALID_RELOCATION` and the registry
  keeps its bytes

### Requirement: A derived plan is bounded by its sealed size

A plan that a server action derives SHALL carry the sealed field `derived_by`,
whose closed values are the deriving actions. Such a plan SHALL take up to 2048
steps. An agent-written plan SHALL keep its 64-step and 256 KiB bounds. One
1 MiB bound SHALL apply to every stored run artifact, when the store writes it
and when any read loads it. A plan above that bound SHALL be refused at proposal
with `CURATION_PLAN_TOO_LARGE`, and nothing SHALL be written.

#### Scenario: An oversized relocation is refused before it seals

- **WHEN** a relocation would seal a plan above the stored-artifact bound
- **THEN** the relocation refuses with `CURATION_PLAN_TOO_LARGE`
- **AND** no run directory is created

#### Scenario: An agent-written plan keeps its step bound

- **WHEN** an agent-written plan holds 65 steps
- **THEN** proposal refuses it with `CURATION_PLAN_TOO_LARGE`

### Requirement: A step seals a preimage only when its undo reads one

A `move`, pointer `edit`, `repoint-links`, `delete` or `recover` step SHALL seal
no full-text preimage, because its compensation reads the sealed line delta,
the pointer-write record, the trash identity or, for a move of a derived plan,
the step's intent record instead.

#### Scenario: A relocation's steps seal no page text

- **WHEN** a relocation seals its plan
- **THEN** no step of the plan holds a page's full text

### Requirement: A derived run returns no page text

No plan, undo plan argument, receipt or reply of a derived run SHALL hold a
page's bytes or the text of a link it rewrote. An undo SHALL read that text
from the forward step's records when it runs.

#### Scenario: A run and its undo carry no page text

- **WHEN** a relocation runs and its undo is proposed
- **THEN** no receipt, `status` reply or undo plan holds a rewritten page's
  text or a rewritten link's text

### Requirement: A derived plan previews as a grouped summary

The relocation reply, `preview` and `propose-compensation` of a derived plan
SHALL answer with a grouped summary: the count of each group and at most 20
sample rows of it. The relocation reply SHALL group moves, pages corrected in
place, Sources gaining, losing and keeping a key, referrers rewritten, unchanged
pages and refused pages. The plan SHALL seal that summary, and a later
`preview` SHALL answer the same groups. None of these replies SHALL hold the
step list or the binding manifest.

#### Scenario: The person approves a summary

- **WHEN** the agent previews an 81-step relocation
- **THEN** the preview holds the summary, the binding health and the fingerprint
- **AND** the summary holds the groups that the relocation reply held
- **AND** it holds no step list and no binding manifest

#### Scenario: The undo of a relocation is summarized

- **WHEN** the owner proposes the compensation of a completed relocation
- **THEN** the reply holds the summary of the undo plan, not the plan

### Requirement: Execution of a derived run answers with counts

`apply` and `resume` of a derived run SHALL answer with counts and SHALL NOT
list every receipt. `status` SHALL still read the whole run.

#### Scenario: A derived run's apply lists no receipts

- **WHEN** the owner applies a derived relocation plan
- **THEN** the reply holds the phase and `progress`, and no receipt list

### Requirement: A relocation run's reply leads with its counts

The reply of a relocation run SHALL lead with the pages moved out of the pages
planned and the count refused, as in "38 of 40 pages moved, 2 refused", so that
a partial run never reads as complete. It SHALL list each refused step with its
page and reason under `refused_steps`, and give `retry_after` while the run is
open. When the run ends, it SHALL list under `residual_links` each page that a
final inbound read finds still linking an old path.

#### Scenario: A run with a refused move says so first

- **WHEN** a relocation of two pages completes with one move refused
- **THEN** the reply leads with "1 of 2 pages moved, 1 refused"
- **AND** `refused_steps` names the refused page and its reason

### Requirement: A derived move changes a page and the links to it in one step

A derived relocation's `move` step SHALL call the move leaf with
`update_wikilinks`, so that the rename, the page's own transform and each
linking page's rewrite land together. After every committed step, forward or
undo, and after a stop or a crash at any point of a step, every live link to a
page that the run moved SHALL resolve, through the page's lineage included. A
page that links to several moved pages SHALL be rewritten once by each move.

#### Scenario: A run stopped after any step leaves no broken link

- **WHEN** a project relocation is stopped after each of its steps, moves,
  in-place corrections and Source edits alike, and resumed each time
- **THEN** after each stop every link to a moved page resolves
- **AND** the run completes

#### Scenario: A Source links two moved pages

- **WHEN** one Source links two pages of one relocation
- **THEN** each move rewrites its own link in the Source, and neither move
  refuses the other

#### Scenario: A run stopped after its first move resumes past a save

- **WHEN** a sealed plan moves two pages that one page links and a third page
  that another page links, the run stops after its first move, and another
  session saves an observation on the page that links the third page
- **THEN** `resume` completes the run, every link to a moved page resolves, and
  that page keeps the observation

### Requirement: A derived plan seals no page hash

For each move, a plan that a relocation derives SHALL seal the old path, the
new path, the title that names it, the registry identities that decided it, the
linking pages with their link counts, and, for each append-only linking page, a
span digest: the page path and the sorted link rewrites it receives from that
move. It SHALL seal the proposer's run key. It SHALL NOT seal a hash of the
moved page or of a linking page.

#### Scenario: A save to a linking page between two steps

- **WHEN** another session saves a page that a later move rewrites, while the
  run is between two steps
- **THEN** the next step runs, the later move rewrites that page from its saved
  bytes, and the save is kept

### Requirement: A derived plan is checked against its seal, not its pages

For a plan that a relocation derived in its current shape, `apply`, `resume`
and `apply-compensation` SHALL check the plan fingerprint, the registry
identities and the sealed run key in place of every live binding, because each
step checks the pages it writes when it runs.

#### Scenario: A caller under another ceiling applies the plan

- **WHEN** a caller whose connector ceiling differs from the proposer's applies
  a derived relocation plan
- **THEN** `apply` refuses with `CURATION_RUN_OTHER_VIEW` and nothing is written

### Requirement: A derived run is keyed by the view that proposed it

A derived plan SHALL seal a run key: a digest of the proposer's audience,
whether anything is withheld from it, purpose, ceiling key, registry assignment and session grants. It SHALL leave
out the authorization session id and the configuration revision. A view that
cannot be read SHALL refuse with `CURATION_VIEW_UNAVAILABLE`.

#### Scenario: A new session with equal grants

- **WHEN** a run's proposer signs in again with equal grants, or the owner edits
  configuration that leaves its denied scopes as they were, and resumes the run
- **THEN** the run goes on

#### Scenario: A caller whose view cannot be read

- **WHEN** a caller whose session grants cannot be read proposes a relocation or
  resumes a run
- **THEN** the call refuses with `CURATION_VIEW_UNAVAILABLE` and nothing is
  sealed or written

### Requirement: Only the run's own view acts on a derived run

`apply`, `resume` and `apply-compensation` SHALL run a derived plan only for a
caller with its run key. `status`, `preview` and `propose-compensation` SHALL
also serve a caller that sees the whole vault, which proposes an undo under its
own key. Any other caller SHALL be refused with `CURATION_RUN_OTHER_VIEW`.

#### Scenario: A client reads an owner's run

- **WHEN** the owner relocates a page that a page withheld from a client links,
  and that client asks for the run's status, its preview or its undo
- **THEN** each call refuses with `CURATION_RUN_OTHER_VIEW` and returns no page
  path or text

#### Scenario: Two clients under one connector

- **WHEN** two clients share one connector ceiling under different audiences,
  and one applies or resumes the other's run
- **THEN** the call refuses with `CURATION_RUN_OTHER_VIEW`

#### Scenario: A caller that sees the whole vault undoes a client's run

- **WHEN** a caller that sees the whole vault reads a client's run and proposes
  its undo
- **THEN** it reads the status and applies the undo it proposed, and the client
  cannot apply that undo

### Requirement: A refusal for another view names the proposer only to a caller that sees the whole vault

A `CURATION_RUN_OTHER_VIEW` refusal SHALL name the proposing connector and
audience only to a caller that sees the whole vault. Any other caller SHALL be
told only that the run was proposed under another view.

#### Scenario: A client is refused an owner's run

- **WHEN** a client is refused a run that another view proposed
- **THEN** the refusal names no connector, audience or page

### Requirement: A run sealed without a key keeps its earlier rules

A plan with no sealed run key, hand-written or of the retired shape, SHALL keep
the rules it was sealed with.

#### Scenario: A hand-written plan applied by another caller

- **WHEN** a client seals a hand-written plan and the owner applies it
- **THEN** the plan applies as before this change

### Requirement: A relocation plan of an earlier shape is refused at apply

A plan that a relocation derives SHALL carry its shape version in `derived_by`.
`apply` SHALL refuse a derived plan without the current shape version with
`CURATION_PLAN_SHAPE_RETIRED` and the instruction to propose again. A run of an
earlier shape that was already applied SHALL resume and be undone under the
rules it was sealed with. A hand-written plan SHALL keep its sealed bindings
and its run-wide check.

#### Scenario: A plan derived before this shape is applied

- **WHEN** the owner applies a relocation plan derived without the current
  shape version
- **THEN** `apply` refuses with `CURATION_PLAN_SHAPE_RETIRED` and nothing is
  written

### Requirement: A step of a derived plan checks the pages it writes

A step of a derived plan SHALL read each page it writes once, with a guard, and
SHALL commit against those reads. A page whose guard fails before the commit
SHALL be read again, with any page that started linking, at most three times. A
step SHALL NOT check a page that only a later step writes, and SHALL NOT write
over bytes that it did not read.

#### Scenario: A save lands between a step's read and its commit

- **WHEN** another session saves a linking page after a move step read it and
  before the step commits
- **THEN** the step reads that page again and commits with the save kept
- **AND** every link to the moved page resolves

#### Scenario: A page starts linking during a step

- **WHEN** a page that links to the moved page is created while its move step
  runs
- **THEN** the step rewrites that page too, and its link resolves

### Requirement: A derived step never names, counts or writes a page its caller cannot see

A step of a derived plan SHALL treat a page that the caller's view withholds as
no linking page of the step. It SHALL NOT read that page again, rewrite it,
count it, or name it in a reply, a pending reason, a receipt or the report of
links left to an old path. Its old link resolves through the moved page's
lineage. A hidden page MAY cause a step to be `refused-kept` with nothing
written; it is never named, counted or written.

#### Scenario: A pause for a repair beside a withheld linker

- **WHEN** a page that the caller's connector withholds links a moved page, and
  a page that the vault cannot read pauses the step
- **THEN** no reply or receipt names or counts the withheld page, and no step is
  refused
- **AND** after the repair the move completes, and the withheld page keeps its
  bytes

#### Scenario: A busy vault beside a withheld linker

- **WHEN** a page that the caller's connector withholds links a moved page, and
  the vault is busy at the step's commit more times than the step retries a guard
- **THEN** no reply or receipt names or counts the withheld page, and the move
  completes without being refused

### Requirement: A derived step decides a passing cause before it compares its linking pages

A step SHALL decide a pause for a repair, a busy vault or run and every other
retryable cause before it compares the pages that link the moved page with
those it read. It SHALL read a new linking page again only after a guard
failure or a store commit refused for a changed linking set. A page that starts
linking during the step and that the caller cannot see SHALL NOT be read, named
or counted.

#### Scenario: A busy vault is not a new linking page

- **WHEN** the vault is busy at a step's commit and a page that the caller
  cannot see links the moved page
- **THEN** the step stays pending for the busy vault, and no page is read again
  as a new linking page

### Requirement: A derived move checks its page, its destination and its linking pages

A move step of a derived plan SHALL check, when it runs, that the page is at its
old path, that its title still gives the sealed name, that the destination is
free under the title-occupancy rule, that each append-only linking page's
rewrite matches its span digest and changes nothing outside those spans, and
that the applier may write each linking page that it can see and may give it
the new name.

#### Scenario: The destination was taken after the approval

- **WHEN** another session creates a page at one move's new path after the
  plan was approved
- **THEN** that move is `refused-kept` with `RELOCATE_DEST_EXISTS`, its page and
  its links keep their bytes, and the run completes with the other moves

### Requirement: A step held by pages its caller cannot see ends refused after 15 minutes

When a step's guard retries end with no page its caller can see changed, the
step SHALL be pending with `RELOCATE_VAULT_CHANGED`, a reason that names no
page, counted toward the 15 minutes. When an attempt 15 minutes or more after
the step first stopped for it stops for that cause again, the step SHALL be
`refused-kept` with the same reason.

#### Scenario: A hidden page keeps changing under a step

- **WHEN** a step's commit is refused at every read for pages its caller cannot
  see
- **THEN** the step is pending with `RELOCATE_VAULT_CHANGED`, and after 15
  minutes it is `refused-kept`, and no reply or receipt names a hidden page

### Requirement: A held derived step stays pending

A step of a derived plan SHALL be pending, with the run `executing` and
`retry_after` in the reply, when the request budget ran out before it
committed, when the vault or the run is busy, or when another retryable cause
held it. A busy vault SHALL never count against the step. After 15 minutes from
the step's first stop for a cause, the step SHALL be tried again, and SHALL be
`refused-kept` only when that attempt stops for the same cause. Another cause
SHALL start its own clock.

#### Scenario: A burst of busy stops

- **WHEN** the vault is busy at a step's commit more times than the step
  retries a guard
- **THEN** each stop leaves the run `executing`, and the step commits on a
  later `resume` without being refused

#### Scenario: A cause that cleared before a late resume

- **WHEN** a move's leaf fails once on a disk fault that then clears, and the
  run resumes more than 15 minutes later
- **THEN** the step is tried again and the page moves, and no step is refused

#### Scenario: Another cause after the limit

- **WHEN** a step held by one cause for more than 15 minutes stops for another
  cause
- **THEN** the step stays pending, and the new cause's clock starts then

### Requirement: A page elsewhere that the vault cannot read pauses a derived run

When the vault-wide read before a write refuses because of any page or names
none, or a page that the step reads is not text or fails its path guard, the
step SHALL be pending with that page to repair, and the run SHALL stay
`executing` with `resume`. The reply SHALL lead with the page and what is wrong
with it, and SHALL say that `resume` goes on after the repair. A pause SHALL
never count toward the 15 minutes.

#### Scenario: A page elsewhere is not text

- **WHEN** a page that no step touches is saved as bytes that are not UTF-8
  text during a relocation run
- **THEN** the run stays `executing`, its reply leads with that page, and no
  step is refused however long the pause lasts
- **AND** after the page is repaired, `resume` moves the pages and every link
  to them resolves

### Requirement: A page a step moves that cannot be read pauses the run

A moved page before its move, a page that an unmove moves back, and a moved
page at its new path that `resume` reads to finish a move SHALL pause the step
for a repair when it is not text or fails its path guard. Another read error
SHALL keep the step pending under the 15 minutes.

#### Scenario: A moved page is not text

- **WHEN** a page that a relocation moves is saved as bytes that are not UTF-8
  text, or is replaced by a filesystem link, before its step
- **THEN** the run pauses on that move and no move is refused
- **AND** after the repair, `resume` moves both pages

#### Scenario: A moved page at its new path is not text on resume

- **WHEN** a move landed, the run stopped before its receipt, and the page at
  its new path is not text when the run is resumed
- **THEN** the run pauses for that page instead of answering the step as
  uncertain

### Requirement: A pause names its page only to a caller that can see it

A pause for a repair SHALL name its page only to a caller whose view shows that
page. Any other caller SHALL be told that a page this connection cannot see
needs repair by the vault owner.

#### Scenario: A restricted caller's run pauses for a page it cannot see

- **WHEN** a run pauses for a page that its caller's view does not show
- **THEN** the reply leads with "A page this connection cannot see needs repair
  by the vault owner" and names no page

### Requirement: A derived step that fails its own check is refused and the run goes on

A step of a derived plan SHALL be `refused-kept`, with nothing written and a
reason, when its own check fails, when its guard fails three times, when a
linking page that the caller can see may not be written by it or may not take
the new name, or when an append-only page does not match its span digest or
started linking after the seal. The run SHALL go on with the next step. Any
other refusal SHALL stop the request, except the pauses and pending outcomes
that the requirements above name.

#### Scenario: A refused move is listed and skipped

- **WHEN** one move of a relocation is `refused-kept`
- **THEN** `status` lists it with its reason, the run completes with the other
  steps, and the undo and the summary skip it

#### Scenario: A linking page is not text

- **WHEN** a page that links the first moved page is saved as bytes that are
  not UTF-8 text after the seal
- **THEN** the run pauses on that move, its reply names the linking page to a
  caller that can see it, and no move is refused
- **AND** after the page is repaired, `resume` moves both pages

### Requirement: A derived move records its intent before it commits

Before its commit, a derived move step SHALL write an intent record, in both
vault modes, with each page it writes: path, before and after hash, and each
rewritten link or mention before and after with its surrounding text. `resume`,
a raised step and `status` SHALL decide from it by one rule. When the old path
holds the before hash, or the new path is empty and the old path holds a page,
the move never committed: the record SHALL be voided and the step SHALL run
again from fresh reads.

#### Scenario: A kill inside a store-mode move

- **WHEN** a store-mode move step is killed between its intent record and its
  commit, inside its store transaction, or right after that transaction
  committed, and the run is resumed
- **THEN** the run completes with the page moved once and every link to it
  resolving

#### Scenario: A crash before the commit and a page at the new path

- **WHEN** a move step was killed before its commit, and another session
  created a page at its new path before the run was resumed
- **THEN** the move is `refused-kept` and no link is written

#### Scenario: A save to the moved page before its rename

- **WHEN** another session saves the moved page after its step wrote the
  intent record and before the rename or the store commit
- **THEN** the step runs again, the page moves with the save kept, and the run
  completes

#### Scenario: Status after a kill inside a move

- **WHEN** a move step is killed after its intent record or after its rename,
  and the owner reads the run's status
- **THEN** the status offers `resume` and does not report the run blocked

### Requirement: A derived move's record marks a page its texts do not rebuild

Before the commit, the step SHALL rebuild each page's before bytes from its
after bytes and its recorded texts by position. When the result differs from
the before hash, the record SHALL mark that page not exact and SHALL NOT keep
its full bytes.

#### Scenario: A page whose recorded texts would not rebuild it

- **WHEN** a move rewrites a page whose recorded texts do not rebuild its bytes
  before the move, as a page that links the moved page above a link to its new
  name
- **THEN** the intent record marks that page not exact and holds no full copy
  of it
- **AND** the undo of the relocation, with nothing changed since, leaves that
  page's links resolving and names it as not restored

### Requirement: An undo restores a page by position only while that is exact

The undo SHALL put a page's recorded texts back by position only when the
page is exact and holds its after hash. Any other page SHALL take the
changed-page path: a recorded text is put back only where its after text occurs
exactly once; otherwise an ordinary page is named as not restored and an
append-only page's unmove is `refused-kept`.

#### Scenario: A changed page with one copy of a link

- **WHEN** a page that a move rewrote was changed after the move, and one of
  its rewritten link forms occurs once
- **THEN** the undo puts that link form back and keeps the change

#### Scenario: A changed page with a link text twice

- **WHEN** a page that a move rewrote was changed after the move, and a
  rewritten link text occurs twice
- **THEN** the undo leaves that link as the backward rewrite leaves it and
  names the page as not restored

#### Scenario: An append-only page changed its link

- **WHEN** an append-only page that a move rewrote changed the rewritten link
  after the move
- **THEN** that page's unmove is `refused-kept` and the other pages are moved
  back

### Requirement: A resumed derived move finishes what landed

A move landed only when the old path lacks the record's before hash and the new
path holds one of the record's hashes or the moved page's identity, and in a
store-mode vault the store records the move. A page at the old path then SHALL
be left alone. In a file-mode vault `resume` SHALL finish the link rewrites
from current bytes, and SHALL record the step committed only with the moved
page's lineage entry. Any other state SHALL raise `CURATION_OUTCOME_UNCERTAIN`
and write no link.

#### Scenario: A kill after the rename

- **WHEN** a file-mode move step is killed after its rename and before its link
  batch, and the run is resumed
- **THEN** every link to the moved page resolves and the moved page records its
  old path once

#### Scenario: A viewer created a page at the old path before the resume

- **WHEN** a file-mode move step was killed after its rename, and a page was
  created at the old path before the run was resumed
- **THEN** the new page keeps its bytes, the links follow the moved page, and
  the run completes

#### Scenario: A save at the new path before the resume

- **WHEN** a file-mode move step was killed after its rename, and an editor
  saved the moved page at its new path before the run was resumed
- **THEN** the page keeps the save and gains its lineage entry and its field
  change, and every link to it resolves

#### Scenario: A link batch that raised after its witness

- **WHEN** a file-mode link batch wrote the step's witness and then raised
  with a linking page rolled back
- **THEN** the step finishes that page's link before it is recorded committed

### Requirement: A finish rewrites by position only a page that holds its before hash

A file-mode finish SHALL apply a page's recorded texts by position only while
the page holds the record's before hash, and SHALL then check the after hash.
Any other page SHALL be decided by the move leaf's own classification and
admission, with the step's write-scope and visibility checks: a changed page
takes the live-link rewrite and each recorded text that occurs once, and an
append-only page takes the live-link rewrite and its span check only.

#### Scenario: A finish on a page changed since the crash

- **WHEN** a file-mode move step is killed after its rename, and a linking page
  gains a fenced copy of its link line before the run is resumed
- **THEN** the finish rewrites the live link, and every byte outside it,
  the fenced copy included, stays as it was

#### Scenario: A finish on a generated index changed since the crash

- **WHEN** a file-mode move step is killed after its rename, and a capture adds
  a line to the generated index of the Sources before the run is resumed
- **THEN** the finish rewrites the index's link as the move does

#### Scenario: A page the caller may not write starts linking before the finish

- **WHEN** after a client's move is killed past its rename, a page the client
  may not write and a page its connector withholds start linking the old path
- **THEN** the finish writes neither page, no reply or receipt names the
  withheld one, and both links resolve through the moved page's lineage

### Requirement: A correction of a derived plan is bound to the field it patches

A pointer `edit` and a Source project edit of a derived plan SHALL seal the
field they patch and its sealed value, not the page hash. Each SHALL read the
page when it runs, apply its patch only while the field holds the sealed value,
and record the field's value before and after in its receipt. The field's
source text before the patch SHALL stay in the step's pointer-write record. A
field that changed SHALL make the step `refused-kept`.

#### Scenario: A move rewrote the Source before its project edit

- **WHEN** a move rewrites a link in a Source, and a later step of the same
  plan edits that Source's project field
- **THEN** the edit applies, because it is bound to its field and not to the
  Source's bytes

### Requirement: The undo of a derived correction restores only its own value

The undo of a derived correction SHALL restore the field only while it holds
the value that the correction wrote, as the sealed operation gives it, by
putting back the source text in the correction's pointer-write record, read
when the undo runs. When that record holds no field text, or its text no longer
gives the old value, the undo SHALL write that value instead. Otherwise that
undo step SHALL be `refused-kept`, its receipt SHALL name the page, and the
undo SHALL go on.

#### Scenario: A field written in a style of its own

- **WHEN** a relocation corrects a Source's project field that is quoted or
  written as a block list, and the owner then undoes the relocation
- **THEN** the Source's bytes are those it had before the relocation

#### Scenario: A save between a correction and its receipt

- **WHEN** a correction commits, the process ends before its receipt, and
  another session saves the page before the run resumes
- **THEN** the run completes, and its undo can be proposed and restores the
  field with the save kept

#### Scenario: A field changed after the relocation

- **WHEN** another session changes a Source's project field after the
  relocation edited it, and the owner then undoes the relocation
- **THEN** that Source's undo step is `refused-kept` and the field keeps the
  other session's value
- **AND** the other pages are moved back

### Requirement: The undo of a derived move is a move back

`propose-compensation` of a derived run SHALL read the steps' intent records,
and SHALL seal its own proposer's run key and the inverse span digest
of each append-only page that a move rewrote. Each `unmove` SHALL call the move
leaf with `update_wikilinks` from the new path to the old path, so that every
live link to the new path follows the page back, links added after the move
included.

#### Scenario: The undo beside later saves

- **WHEN** after a relocation the moved page is edited, a new page links its new
  path, a line is inserted above a rewritten link, a cited Source gains a key,
  and another session saves a linking page while the undo runs
- **THEN** every page moves back with the edit and the saves kept, the new page
  links the old path, and the Source keeps its new key with its links and
  project restored

### Requirement: A run has one undo plan

A run SHALL have one undo plan. `propose-compensation` made again SHALL return
that plan to a caller with its key, and SHALL refuse any other caller with
`CURATION_RUN_OTHER_VIEW`, naming the proposer only to a caller that sees the
whole vault.

#### Scenario: A second undo proposal

- **WHEN** the owner proposes the undo of a run again, or proposes it after a
  client proposed it
- **THEN** the owner's second proposal returns the same plan, the proposal
  after the client's is refused with `CURATION_RUN_OTHER_VIEW` naming the
  client's connector, and `status` reports the undo as proposed

### Requirement: An undo proposal answers before its caller stops waiting

`propose-compensation` by a caller that stops waiting at a deadline SHALL stop
against the deadline that the collection store waits on: before it works out
the undo of the next committed step or prepares the next undo step when the
time left would not cover the slowest one so far, and before the seal. A wait
for the boundary SHALL end at that deadline. A call that stops SHALL seal
nothing and SHALL answer `next_action: propose-compensation` with `retry_after`
and its progress.

#### Scenario: An undo proposal stopped by its deadline goes on

- **WHEN** an undo proposal reaches its deadline after it worked out the undo
  of some of a run's committed steps
- **THEN** it answers `next_action: propose-compensation` with its progress and
  seals nothing
- **AND** the same call made again works out only the rest and seals

### Requirement: An undo proposal keeps its progress for the caller who made it

A stopped undo proposal SHALL keep what it worked out and prepared for 15
minutes, under its run and its caller's key, as a relocation preparation is
kept. The same call made again by that caller SHALL go on from it, and a caller
under another view SHALL work out its own. A caller whose view cannot be keyed
SHALL keep nothing and work out the whole undo in one call.

#### Scenario: Another caller works out its own undo

- **WHEN** an undo proposal stopped by its deadline kept what it worked out,
  and a caller under another view proposes the same undo
- **THEN** that caller works out the whole undo itself

### Requirement: An unmove restores what its move changed where it still stands

An `unmove` SHALL remove the move's lineage entry, revert the `fields` patch
where each field still holds the patched value, and put each recorded link back
to its form before the move by the rule above. It SHALL rewrite an
append-only page only by its undo span digest.

#### Scenario: A relocation undone with nothing changed since

- **WHEN** the owner undoes a relocation that nothing changed since
- **THEN** every moved page, linking page and Source returns to its bytes
  before the relocation, except a page with a bare-title link that existed
  before the move and that the rename made resolve: the backward rewrite changes
  that link, and the receipt names the page

### Requirement: An unmove that cannot run is refused and the undo goes on

An `unmove` whose old path is taken, past an append-only page that started
linking the new path after the move, or whose move's intent record cannot be
read, SHALL be `refused-kept`: the page SHALL stay at its new path, its links
SHALL resolve there, and the undo SHALL go on.

#### Scenario: An append-only page started linking the new path

- **WHEN** a Source written after the relocation links one moved page by its
  new path, and the owner undoes the relocation
- **THEN** that page's unmove is `refused-kept` and names the Source, the Source
  keeps its bytes, and the other pages are moved back

#### Scenario: A move's intent record cannot be read

- **WHEN** the intent record of one of a run's moves cannot be read, and the
  owner undoes the run
- **THEN** the undo is proposed, that move's unmove is `refused-kept` with
  `RELOCATE_RECORD_UNREADABLE`, and the other pages are moved back
