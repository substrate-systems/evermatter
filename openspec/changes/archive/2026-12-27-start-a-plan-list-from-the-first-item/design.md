# Design

Release A shipped in v0.262.0, except the rule that a finished item takes any commitment and horizon, which came after it. Release B is withdrawn: its design did not hold in review, and a simpler shape gets a change of its own. The text below keeps release B as the record of what was tried.

## Context

Planning refuses a committed item in the inbox, and a committed work item without a parent. The parent rule came with multi-horizon planning (archived change `2026-08-20-add-multi-horizon-planning`): accepted delivery work must name the goal it serves. The inbox was the place for what is not yet accepted. A personal promise is a third case. It is agreed the moment it is said, and it serves no goal.

The agenda reads agreed work from the registry attribute `agreed`, which the shipped `committed` carries. The part `agreed_undated` holds open, agreed, undated items that are the owner's.

## Decisions

### 1. A promise may be committed in the inbox (release A)

- A `candidate` is active, in the inbox, and `uncommitted` or `committed`. `considering` stays refused there.
- A committed, active item needs its parent only outside the inbox, whatever its status is. Triage that moves it out needs the parent, as today.
- A `completed` item may keep the horizon `inbox`. (`land-first-saves` later lets it keep any commitment too.) The agenda asks the assistant to record "done" with one status change. Today that write is refused until the item gets a horizon, and a parent unless it is archived too. Nobody named either, so the reminder would come back. This point can be dropped without the other two.

The word `committed` is the marker. The assistant writes it only for what the person promised, and the defaults stay as they are, so a loose idea stays out.

**Old inboxes.** Today no item can be `candidate`, `inbox` and `committed` at once. No stored item changes its place in the agenda on the day of the release.

**What a client sees in the agenda.** No key is added to the block. These values change once a promise is saved:

- `agenda.counts.agreed_undated` rises by one;
- `agenda.agreed_undated.rows` can hold `{title, in, state: "candidate", id}`, where `state` had other values until now;
- `more`, `read` and `move` of that part, and the counts line in `user_summary`, follow as for any agreed item;
- the census lists the row under the part `agreed_undated`.

**A second implementation.** The agenda's rule and its bytes stay the same for the same rows. A reader that checks stored plan rows, such as the Rust read path, must accept what Python accepts. It takes over this rule, not a list of rows:

- An item in the inbox never needs a parent, whatever its kind, status and commitment are.
- Every status that may stand in the inbox may be `committed` there. Only `planned`, `active` and `blocked` may not stand in the inbox.
- Every other check stays: a candidate is active and never `considering`, and a planned, active or blocked item keeps its rule.

The rule therefore also covers `waiting`, `cancelled` and a vault's own statuses. The owner of that read path hears of it before the merge of release A.

**Code.** `_validate_lifecycle`, `validate_hierarchy` and `new_item_parent_refusal` in `planning.py` share one test for "in the inbox". `_tightens` counts a committed item that leaves the inbox as a tightening write, so that a vault's own kinds are judged by the vault's registry. The module already compares the shipped names `committed` and `inbox` (old debt under the vocabulary rule). The change adds no list and no further name, and the hierarchy rule reads `inbox` only through that one test.

Three refusal texts become too strict: "candidate plans must be active, uncommitted, and inbox", "active, blocked, and completed plans require committed non-inbox intent", and the hint "once committed, … takes an active parent". An assistant that follows one of them still writes a valid item. They are served texts. `land-first-saves` corrects the first two, and release B the hint.

With `land-first-saves` an inbox item that is set to `completed` is no longer refused, whatever its commitment is.

Alternatives:

- **A new commitment value for "said by the person", with `agreed: true`** (runner-up). It reaches the same part of the agenda, and the parent rule does not see it. But it still needs the relaxed candidate rule, and a registry entry. It gives a promise two names, and triage must change it to `committed` before the item can be planned.
- **A plan-level key that counts its whole inbox as agreed.** It needs a new manifest key and a new agenda rule in both engines. It also shows every loose idea in that list.
- **A count of inbox items in the agenda.** A number does not remind the person of the call. It changes the reply shape in both engines, and it is large in an old vault.
- **No code: save the call as an `outcome` with a horizon.** An outcome needs no parent. The kind would be wrong and the period invented.

### 2. Whose promise it is (release B)

The agenda lists an agreed item only when its plan says that the item is the owner's. A plan that says nothing gets one question from the agenda (`declare`). The first list comes from the person's own promise, so the assistant declares `follow_up: {vault_owner_default: true}` when it creates the list. The planning reference says "Never decide it for them"; this is its one exception.

The key goes into the hint and the planning reference, and not into the shared planning example. A shared plan copied from the example would claim other people's work as the owner's.

### 3. What the assistant reads (release B)

**The capture rule** gives the order: list the plans, then create, then add. Draft of `_PLANNING_CAPTURE`:

> A stated commitment goes in Planning, even without a date: commitment "committed", no invented date, horizon or parent. List the plans; use one that fits, else ask. If the reply says no_planning_collection, start one per proactive_capture (advisory: offer, stop): plans.create as it says, then add_plan_item. On any other empty reply, create none and ask. A booked event goes to a dated Records collection when one fits. Put a stated day or period in window_start and window_end; put a deadline in the plan's due field if it declares one, otherwise in window_end alone. Put items awaited from others in waiting. When one is reported done, dropped or moved, update its item.

Installed hooks leave out the whole capture rule when it is longer than 1,700 characters (`_CAPTURE_RULES_MAX_CHARS`). With this draft of 673 characters the whole rule has 1,697. The details of the create therefore go into the hint.

**The hint** of an empty plan inventory (`_first_planning_collection_route`) keeps its shape. Its `say` adds three things:

- put `follow_up: {vault_owner_default: true}` in the planning example;
- add the fields `window_start` and `window_end` of the type `date`;
- save the item with commitment `committed`.

The planning example has no date fields. Without them every agenda would say "Not fully checked: 1 no dates" because of the new list.

**Who gets the hint.** The inventory leaves out a withheld plan, so today a restricted caller reads "No plan collection exists yet" when one exists. The hint therefore goes only to a caller who passes the agenda's owner gate (`agenda.withheld`), and only when every manifest was read. The state `no_planning_collection` is then a fact.

Every other caller gets one fixed text with the state `not_known`:

> This connection cannot tell whether a plan collection exists. Do not create one unasked. Ask the person where to keep the item.

The text is the same when a plan is withheld and when none exists, so it tells nothing about the vault. A restricted caller in an empty vault gets a question where a create would have been right. If the person then asks for a new list, one confirmation is enough, as for any other plan collection. The owner with an unreadable manifest keeps today's reply: the manifest is named, and there is no hint. An empty reply without `no_planning_collection` is never a reason to create.

**The envelope text** puts "out-of-bounds collection creation, any Planning collection after the vault's first" under confirm-required. It puts the first Planning collection beside bounded collection creation under `proactive_capture`.

### 4. Two releases, and the floor between them

Every query of a plan checks all of its stored rows. A release without decision 1 refuses a committed candidate as `INVALID_PLAN`, and one such row fails its whole plan. Queries fail, and so does the update that would complete or cancel the item. In a file vault adds fail too. The agenda does not check rows that way, so it would still raise the item.

So the rows must be readable before any text asks for them.

- **Release A** holds decision 1. It asks for no such row in a rule, hint or envelope line. `land-first-saves` ships with it or after it, and changes the refusal texts of a plan item.
- **Release B** holds decisions 2 and 3 and the corrected refusals. It ships only when A has been live, never together with A.
- **A together with `land-first-saves` is the rollback floor.** That change also saves completed rows with any commitment and horizon, which A alone cannot read. The floor reads, completes and cancels every such row. From its first day A also accepts these rows from any caller, before B asks for them. Once a plan holds one, no rollback goes below the floor. The remedy for a service below it is to upgrade it again. The stored rows are unharmed, and no release rewrites them.

A cell or an installation can skip A and go straight to B. Its rollback would then return below the floor. Before B goes to a service that the project runs, that service has run the floor. `docs/release.md` names the floor for everyone else.

Alternatives:

- **One release.** Its first rollback goes to a release that cannot read the plan.
- **Rewrite the rows before a rollback.** It changes what the person said, and the item leaves the agenda. A `completed` item would also need an invented horizon.
- **A recorded format that makes a downgrade refuse.** One saved promise would block every rollback of the vault, for a fault that stops one plan and loses nothing.

## Risks

- **A list the person did not ask for.** It needs their own silent setting, happens once, and is reported in the same reply.
- **A wish saved as a promise.** The agenda then shows it, and "dropped" is one status change. The real-model check has a case for it.
- **An older plan without date fields.** The agenda goes on saying that such a plan has no dates. The assistant does not change a plan that exists.
- **Many agreed items.** The part shows three rows and rotates them by day. In a full vault a new promise is counted, and waits for its turn as a row.
- **A rollback below the floor.** Every query of a plan with a committed inbox item, or with a completed item that is not committed, fails there until the service is upgraded again. Decision 4 orders the releases so that the ordinary rollback of B ends at the floor.
- **Two conversations at once.** Both can see no plan. The hint gives one fixed manifest path, so the second create is refused, and the assistant lists the plans again.
- **Plans kept in files.** Such a vault has no agenda. The item is saved, and nothing shows it.
