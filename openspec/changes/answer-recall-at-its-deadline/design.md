# Design

## 1. Where a recall ends

A middleware between the call trace and the save notice runs the rest of the call as a task of its own and waits for it until the request's deadline plus two seconds. The two seconds let the cooperative stops finish, because their reply says more. They fit in the reserve between the deadline and the time at which clients stop waiting. The deadline is the one that `mcp_request_context` bound, so an operator's setting moves both.

It stands inside authorization and the call trace. So the late reply passes the same checks after the call as any other, and the ledger gets its row at the time when the caller was answered. It stands outside the save notice, because that notice reads stored state and could wait for the same thing.

Only recall gets this. A write must report what it committed, and the other reads have their own refusals at the deadline.

## 2. Who wins at the end

The budget's request, which every child budget shares, gets one lock and two marks: `left` and `releasing`.

- The middleware asks to leave. When the leaf is already releasing, it waits for the leaf, which has only short local work left, for at most three more seconds. Otherwise the call is marked as left.
- The leaf asks to release before it gives out anything that is given once: the notices of upkeep and of new vocabulary, and the record of what the packet served. When the caller has left, it stops there with `ReadBudgetExhausted`.

The leaf's cooperative checks see a spent budget, so the work ends at its next check. The task keeps its worker thread until then, as it does today. The server holds the task, reads its outcome and logs a failure once.

The disclosure receipt of a recall that was left is still written when the leaf gets that far. It then lists pages that were read for a reply that nobody received. An audit record that names too much is the safe side.

## 3. What the late reply says

It is an ordinary abstained packet, built without a read of the vault:

- `abstained` with the reason `unavailable`, and `request_budget` with the stage `recall` as truncated;
- `user_summary`: memory was not checked in time, so it is not known what it holds on this;
- `limits`: nothing was checked in full;
- `next_action`: `search_memory` with the turn's own subject for the first cut. The reply does not advise to send the same recall at once, because the first one may still run;
- `continuity`: the caller's token as it came.

It takes the usual path to the compact form, so its shape is that of every other recall.

## 4. The record of an overrun

A small watch knows each recall that runs in a managed service, on every door, with its deadline. When one is still running five seconds after its deadline, it writes a thread dump with the prefix `late-recall-` to the log directory, and a second one ten seconds later when the recall still runs. Two dumps show whether the thread waits or works. After a pair it writes none for ten minutes. The newest ten files stay. They are counted apart from the dumps that a signal asks for.

A dump holds thread names, CPU times and source lines of the program. It holds no argument, no path of the vault and no text of the person. It never leaves the machine.

The watch is one daemon thread that starts with the first recall and sleeps until the nearest deadline. A recall adds and removes one entry.

## 5. A listing that was cut

`compile_listing` asks after its decisions whether the deadline passed while they ran. If so, an item that was not decided was refused like a withheld one. The listing then takes the state `behind`, with a note that time ran out and items may be missing. As every listing in that state, it is never `unchanged`, and its generation is not held. No count is given: a restricted caller could otherwise count what it may not see. Nothing that was decided at that moment is kept as a verdict of the page.

## 6. The order on an empty turn

On an empty turn the profiles run before the listing. They cost little, because an empty turn selects nothing and reads only the pages of the subjects that the caller named. With words in the turn the order stays: the listing does not depend on the turn, so it must not wait for stages that do.

The registers compile after the guard. Every stage asks for one full second before it starts, and the registers come last, so a recall that served a profile late never served its register. They cost a small part of that second. They now start when a quarter of a second is left, or a twentieth of a smaller budget. No other stage may start in that last second, so nothing takes it from them.

## 7. Way back

Each part is code without stored state. A release without it gives today's behaviour.
