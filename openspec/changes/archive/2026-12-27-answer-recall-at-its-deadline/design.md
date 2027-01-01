# Design

## 1. Where a recall ends

A middleware between the call trace and the save notice runs the rest of the call as a task of its own and waits for it until the request's deadline plus two seconds. The two seconds let the cooperative stops finish, because their reply says more. They fit in the reserve between the deadline and the time at which clients stop waiting. The deadline is the one that `mcp_request_context` bound, so an operator's setting moves both.

It stands inside authorization and the call trace. So the late reply passes the same checks after the call as any other, and the ledger gets its row at the time when the caller was answered. It stands outside the save notice, because that notice reads stored state and could wait for the same thing.

Only recall gets this. A write must report what it committed, and the other reads have their own refusals at the deadline.

## 2. Who wins at the end

The budget's request, which every child budget shares, gets one lock and two marks: `left` and `releasing`.

- The middleware asks to leave. When the call is already releasing, it waits for at most three more seconds. Otherwise the call is marked as left. A client that disconnects marks it too.
- The call asks to release once, at the MCP seam (`command_surface`), after the dispatcher has returned: the terminal filter, the fresh proofs and the disclosure receipt are then done, and what is left is to fit the reply. When the caller has left, it stops there with `ReadBudgetExhausted`.

Today the things that are given once are spent in different places, some of them while the packet is compiled. The seam already holds back the record of the vocabulary notice for a compact recall (`vocabulary_delta.held`). That hold becomes the one queue for every MCP recall, compact or full, by either engine. It has two steps, because the fit may leave a notice out:

1. After the release and before the fit, the seam puts into the packet what must be in it to be fitted: the advice to save the conversation and the id of what the packet served.
2. After the fit, it records only what the reply still holds: the upkeep item, the vocabulary notice, the advice, the correction advice of the older packet form, what was served, and the recall itself, which opens a session for upkeep. What the fit left out stays owed, and a recall that is refused for its size delivers nothing, as today.

The outcome for the activation log waits for the same place. When the dispatcher fails before the seam, the queue is dropped and the log still gets its error line. The update notice and the notice of failed saves are read after that already. A door without the seam gives them out where it does today.

When a releasing call needs more than the three seconds, its caller gets the late reply, and what that one recall gave out is lost for the conversation: an upkeep item, a notice or an advice, never stored content. The alternative is a recall that hangs.

The leaf's cooperative checks see a spent budget, so the work ends at its next check. The task keeps its worker thread until then, as it does today. The server holds the task, reads its outcome and logs a failure once.

The disclosure receipt of a recall that was left is still written when the leaf gets that far. It then lists pages that were read for a reply that nobody received. An audit record that names too much is the safe side.

## 3. What the late reply says

It is an abstained packet, built without a read of the vault, of saves, of policy or of notices:

- `abstained` with the reason `unavailable`, and `request_budget` with the stage `recall` as truncated;
- `user_summary` and `limits` with fixed words of their own: memory was not checked in time, and it is not known what it holds. The usual words for a cut recall say that a part was not searched, which would suggest that the rest was;
- `next_action`: one `search_memory` call with the names or key words of the message. The reply does not advise the same recall, because the first one may still run. The search keeps its own deadline by the usual means. An empty turn has nothing to search for and gets no next step;
- `continuity`: the caller's token as it came.

`recall_summary.project` gives it the shape of every other recall. It does not pass `fitted_recall`, which reads more. The call trace records it as an abstained recall that the budget cut.

The check that authorization makes after a call uses the same worker threads that stuck recalls hold. For a late reply it gets threads of its own, so that it cannot wait for them.

## 4. The record of an overrun

A small watch knows each recall that runs in a managed service, on every door, with its deadline. When one is still running five seconds after its deadline, it writes a thread dump with the prefix `late-recall-` to the log directory, and a second one ten seconds later when the recall still runs. Two dumps show whether the thread waits or works. After a pair it writes none for ten minutes. The newest ten files stay. They are counted apart from the dumps that a signal asks for.

A dump holds thread names, CPU times and source lines of the program. It holds no argument, no path of the vault and no text of the person. It never leaves the machine.

The watch is one daemon thread that starts with the first recall and sleeps until the nearest deadline. A recall adds and removes one entry.

## 5. A listing that was cut

`compile_listing` asks after its decisions whether the deadline passed while they ran. If so, an item that was not decided was refused like a withheld one. The listing then takes the state `behind`, with a note that time ran out and items may be missing. As every listing in that state, it is never `unchanged`, and its generation is not held. No count is given: a restricted caller could otherwise count what it may not see. Nothing that was decided at that moment is kept as a verdict of the page.

## 6. The order on an empty turn

A turn is empty here when it has no words and the caller names no focus. On an empty turn the profiles run before the listing. They cost little, because an empty turn selects nothing and reads only the pages of the subjects that the caller named. It reaches no task page either, so no position is lost by the order. With words in the turn the order stays: the listing does not depend on the turn, so it must not wait for stages that do.

The registers compile after the guard. Every stage asks for one full second before it starts, and the registers come last among the stages, so a recall that served a profile late never served its register. They cost a small part of that second. They now start when half a second is left, or a twelfth of a smaller budget. The rest stays for the terminal filter, which comes after them and refuses pages of the store once the deadline has passed.

## 7. Way back

Each part is code without stored state. A release without it gives today's behaviour.
