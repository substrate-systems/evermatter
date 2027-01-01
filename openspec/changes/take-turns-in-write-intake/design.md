## Context

The intake keeps each queued save as a row of `.write-intake.sqlite`, with a sequence number `seq` and a receipt scope that the projection table `intake_scoped_receipts` derives from the stored principal. One drainer thread per vault claims the oldest open row (`queued` or `applying`) and replays it. A row in back-off holds every row behind it, whatever login sent it.

## Goals / Non-Goals

**Goals:**

- With the receipt-scope index ready, a login's oldest save waits for at most one claim per other login once it is ready to claim.
- A login's own saves keep their order, and no save runs before a save of another login that it could depend on or break.
- A claim's cost does not grow with the backlog.
- A failed queued save that a later save of its target answered says so, without leaving the reply or losing its content.

**Non-Goals:**

- A per-login cap or quota. Admission caps already apply in early receipts mode, and a cap would refuse every agent that shares a bulk job's login.
- Parallel replays. One save applies at a time, as today.
- Turning the synchronous answer on. Its default and gate belong to `keep-every-write-attempt`.
- Closing a failed save automatically. Only the owner's dismissal, or a redeem, closes it.

## Decisions

### 1. A login is a receipt scope

The turn key is the `receipt_scope` that the projection already stores and indexes. It separates an OAuth login from every other login, so the operator's own clients and each machine's agents take separate turns. Agents that share one login share one turn. An older access identifier that the issuer later aliases to a newer login keeps its own scope, so it takes a separate turn. Decision 3 still orders it against the newer scope's saves.

### 2. Turns go round the open logins in key order

After each claim the drainer remembers the scope of the save it claimed. The next claim visits the logins that have an open save in key order after that scope, wrapping round. It claims the first login head that is due and not held. A login head is the login's oldest open save. It is held while it is in back-off, while the request that its receipt answers still runs in this process, while its refusal lookup has not answered, or while decision 3 holds it.

Each visit is one seek on the existing partial index `intake_receipt_open_age` for the next open login, and one seek per open state on `intake_receipt_scope` for its head. A claim therefore reads a number of index entries proportional to the number of logins with open saves, never to the number of open saves. When every head is held, the claim returns the shortest wait among them.

A row that another live process is applying still holds every claim, as today, so two processes never replay at once.

### 3. Only appends are overtaken, and only by appends and creates

At acceptance the intake records `turn_effect`, the effect that the save's operation entry declares (`Custody.effect`: `create`, `append` or `update`). It reads the effect from the registry and the arguments, with no vault read. A save that may change a declaration (`may_change_declaration`, which the intake already records as `declaration_change`) counts as an update. An `add_record` that makes a new collection or adds a field is such a save: a later save of another login may name what it declares.

A row's privacy label is the exception. An append that declares only the label's field, with a list as its value, stays an append, also when the collection has the field already, which acceptance cannot see. Two such rows of two logins end the same in either order, because each declares the same optional list and no other row needs the field. An append that carries the label without declaring its field is saved only where the field exists, so it counts as an update. So does an append that resumes a held row, because its values cannot be read at acceptance.

An append that pins its container's version also counts as an update. The operation entry declares those arguments as `Custody.pins`, such as `expected_hash` on an observation add and `expected_container_hash` on a row append. Another login's append there first would make it refuse as stale.

A login head may run before the earlier open saves of other logins only when two conditions hold:

- The head's effect is `append` or `create`.
- Every earlier open save is an `append`.

Both checks are seeks: on `intake_state` for any earlier open save, and on the partial index `intake_open_effect (turn_effect, seq)` for an earlier open save whose effect is not `append`. A login head is the oldest open save of its login, so every earlier open save belongs to another login and neither check needs a scope.

A save can be hurt by reordering in two ways, and the rule closes both without reading names:

- A later save may depend on an earlier one. A create makes a thing that a later save could name, so no save runs before another login's earlier create. A Records or Planning append adds a row too. But an agent's edit through `edit_record` or `edit_plan_item` names a row by its versioned row id, or by its key where the sent fields have not changed since the add. Both are checked against a committed row before the edit queues, so such an edit cannot depend on another login's queued append.
- A later save may break an earlier one. An update can make an earlier guarded edit stale, change text that an earlier edit expects, or move a page that an earlier append names. So an update never runs before another login's earlier save. A create, or an append that changes no declaration, changes nothing that an earlier unpinned append expects.

A save whose operation declares no custody, such as a Records `discard`, and every row accepted before this change have no `turn_effect`. They keep strict order with every other login's saves.

The rule gives up fairness wherever another login's earlier save is a create or an update. One login's backlog of creates still holds another login's saves, as today.

Two outcomes can still change:

- When two logins add the same row key, the order decides which add makes the row. After the fuller add, a smaller add that sends only equal values is "already saved". After the smaller add, the fuller one is refused, with the fields named that the row does not have. Two adds with different values flip in the same way. No value is overwritten or dropped without an answer in either order.
- A grouped `record_memory` or `plan_memory` call that names a row by its key, not through the agent tools, can run before another login's queued append of that row. It then refuses as missing, with its input kept.

### 4. The head wait and the refusal-lookup limit count per save

`_HeadWait` keeps one entry per held save (id and generation). It drops the entry when the save leaves the drainer applied or failed, and it drops any entry older than twice the head wait. `_REFUSAL_LOOKUP_ERRORS` keeps one run of failures per save. A save that stays busy gives up after the head wait of its own attempts, whatever other logins' saves run between them.

### 5. A store without a ready scope index drains in order

The turns need `intake_scoped_receipts`. Until `write_intake_access.indexed` reports it ready, the claim reads the oldest open save of the store, exactly as before this change.

### 6. A failed queued create or update names a later save of its target

When a queued create or update fails with nothing committed, the drainer reads its exact target key with `write_intake_target.key`, the key that kept rows already use. The read has a one-second budget and runs on the drainer's own thread, before the intake's write lock. The drainer writes the key, with the save's scope, to the row in the same transaction as the failure. These failures get no key:

- a failure that may have committed;
- a partly stored batch;
- a confirmed cleanup;
- a Source batch with attached files;
- an append, whose key names its container (a page, a collection or an episode), so a later save there says nothing about this content.

When a covered save commits, inline or in the drainer's replay, `settle_resend` looks up failed rows of the same scope with that key on the partial index `intake_failed_target`. A replay runs under the login that sent it, so a corrected save that queued behind a backlog settles like one that ran at once. It marks each row with `later_save_at`. The row stays `failed`, keeps its arguments, and stays in `unsettled_writes` and in owner review. Its entry carries `later_save: true`.

The block reads the number of marked rows per scope from `intake_later_counts`, one row per scope that triggers on `intake` keep, as `intake_unknown_counts` does. So the read does not grow while marked rows wait for the owner's dismissal. It names them in their own sentence: a later save wrote the same target, so read this save's content through the queued-write review with its ref, check that the target holds it, and send only what is missing. The "not confirmed" sentence counts the other saves. The `failed` total, the owner's notice and the dismissal sentence still count every failed save. A reader that cannot read stored details, and a Cloud cell, cannot read the failed save's content, so for them the block keeps the "not confirmed" sentence; the entry still carries `later_save: true`. The queued-write list shows the mark too. `_requeue_at_tail` clears the mark, because a save that queues again is open, and a new failure decides its mark again.

A failed row that kept its input (`kept_custody = 1`, settled `not_landed`) is superseded and leaves the block, as `keep-every-write-attempt` specifies. Its custody keeps it redeemable in owner review. A failed queued row has no custody, so marking it, not superseding it, keeps it in front of the agent until the owner dismisses it.

## Risks / Trade-offs

- [A login with many scopes] One person with several logins gets several turns. → This matches the stated scope: separate clients and machines are separate logins.
- [Fairness behind creates and updates] One login's backlog of creates or updates still holds other logins. → This is today's behaviour. Loosening it needs a target identity that the intake cannot read at acceptance.
- [A vault-wide hold] During a long `MUTATION_BUSY` hold, each login's oldest save runs its own head wait. So one hold can end one save per login, where today it ends one save. → Each ended save keeps its input and can be redeemed or sent again. Turns gain nothing during such a hold.
- [Benefit] Updates, and appends that pin a version, from another login still wait for a backlog of appends, so the one-turn bound holds for appends and creates only.
- [Rollback] An earlier release ignores `turn_effect`, `later_save_at`, `intake_later_counts` and the new partial indexes. It drains in strict order and lists the marked rows as "not confirmed" again.
