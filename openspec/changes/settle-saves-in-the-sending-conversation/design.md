## Context

Write intake queues a save, answers at once, and commits later. A save that fails after its answer is reported on later replies through `save_notice`. Today the notice is scoped by client registration (audience, issuer family and client id), and the only session identity that intake records is the login session (`origin_session`), which a cloud client keeps across many conversations.

Sources: Letta's "Evaluating Memory in Production Agents" separates memory use from memory generation; this change is generation hygiene. Arize's tool-span oracle work argues for deterministic checks on tool arguments over answer-only judging, which shapes the proof below.

## Decisions

### Time, not session, scopes the names

A failed save is named in full on owner replies for 15 minutes after its failure time, and on the reply to any call that resends or settles it. After that, every owner reply carries one count line instead: how many saves did not land, and that the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) names them. The count line carries no title, reference or diagnostics.

The window applies to failed saves. See the next section for when it starts. A save whose outcome is not confirmed keeps today's naming and its settle step, because the person has to settle it. The cached notice count expires at the window's edge, as `retire_at` does.

A queued save usually fails within seconds of its answer, while the conversation that sent it is still active, so the window reaches the sender. Another conversation of the same registration that replies inside the window also sees the names; that exposure is bounded to 15 minutes instead of lasting until the save is dismissed. The 15 minutes is a product default with a comment, not an owner setting: no owner choice depends on it.

- Rejected: the MCP session. Remote HTTP runs stateless on purpose (`server.py`, `stateless_http=True`); the SDK sets no session id per request, and FastMCP's `Context.session_id` is a fresh id on every call. `capture_sweep.py` already records that this id is unstable.
- Rejected: the login session (`origin_session`). A cloud client keeps one login across conversations, which is today's defect.
- Rejected: the `episode` key. The agent carries it, and most saves have none.

The count line stays on every owner reply, not once per conversation: nothing identifies a conversation, and the line is short.

### An old failure stays out of other answers, and the person still hears of it

Any conversation of the registration reads the count line, and without a word about that, agents told the person about an old failure in answers to unrelated questions. So when every counted save is past its window, the line says that it may come from another conversation, that the agent leaves it out of an answer about something else, and that it tells the person in one line after it saves something for them, or when they ask about their saves. A conversation in which nothing is saved therefore does not bring it up unasked, and one that saves something does, also when the agent saved on its own initiative. In a mixed state (a named save, a save not confirmed, or a failure inside its window) the line is worded without that sentence, because it would tell the agent to hold back a save that the person has to hear of now. The `unsettled_writes` summary follows the same rule for the saves that the block counts. The block counts the caller's own sign-in and the notice the whole registration, so a fresh failure of another sign-in changes the notice's wording and not the block's.

- Rejected: telling the agent to mention the failure only when the person asks. The person would then never hear of a save that failed after its conversation went quiet.
- Rejected: telling the person at the end of every task. In a conversation of one question the answer is the end of the task, so the old failure would stand in it again.

A recall or save reply's `user_summary` is repeated as it stands, so the block's sentences about saves past their window (their count, the note on retired saves and a gather offer that only they carry) stay in the block's own `summary` and are not appended.

### The review lists what the count line counts

The count is per client registration, and the review listed only the current sign-in's saves, so a later sign-in was told of a failure that the list did not hold. The list now adds the registration's other failed and kept saves, for exactly the callers and under exactly the guard that a lookup by reference applies (`_registration_reach`): an unrestricted direct sign-in that may read stored details. Nobody else reads more. The list reads at most as many other sign-ins as the notice ranks for its names (`_CANDIDATE_SCOPES`), so one read stays bounded; the notice counts a failure past that bound, and the list and its own count leave it out. `coordination_status` keeps its count for the current sign-in alone. A caller without stored details can therefore see a count that its list does not add up to. The memory settings said which of a caller's failed saves its list leaves out; for a caller that now reads them, they count them as listed.

Past the window the review is the one route to a name, because no reply carries one. So a slow login check may not close it: each check of a list read gets the allowance that a lookup by reference has (`_ISSUER_ADMISSION_SECONDS`). A read of the counts alone keeps the short allowance, because a status without its counts still answers. When the last check before delivery runs out of time, the list stays withheld and the refusal says that the read may be sent again; changed authorization is reported only for a login that was refused or a content boundary that changed. A list read is worded as a read on every tool that offers it. A call that reads only the counts keeps its tool's wording, because a settings change reads them for its reply after it ran.

- Rejected: releasing the list to a login that could not be checked in time. A login that cannot be read releases no stored save.

### A record or plan save is titled by its item

A row or a plan item has no top-level title argument, so it was stored as its collection's manifest file or name. Its custody already declares the collection profile and the argument that holds the values the save sets, so the title of a new item is that item's `title`, else its `name`, with the collection's name in brackets, and no list of commands in code. The settle step tells the agent what to read, so it needs the collection too. A call that names the collection by its id gives no name to show; the title is then the item's alone, and a conversation that did not send the call reads the collection from the review of that save. An edit keeps the collection's name alone: its values hold the new title, which the store may not have yet. Without a title, the target's file name stands as before, except that a manifest file gives way to its folder's name. A save that names neither stays untitled, and a caller without stored details gets no title. A session recap has neither, and its first target is an id, so its custody names its `subject` as what a person knows it by. Saves already stored keep their title.

### The window starts when a failure becomes nameable, never at a reply

The window starts at the failure time, or, for a kept row that its grace period hides, when the grace ends. It never starts at the time of a reply, so a failure whose sender went idle is not named, hours later, to an unrelated conversation.

### Both channels apply one window

The `unsettled_writes` block on recall and save replies and the `save_notice` share one retirement rule today (`write_intake_notice.retirement`). The window is applied there, so after it the block keeps its counts and drops titles, references and its lead sentence, exactly as the notice does. This narrows `keep-every-write-attempt`'s requirement for the block, with its owner's agreement and on its owner's conditions, which keep that requirement's reason, that a failure stays reachable from every conversation:

- After the window the block keeps an exact count per login scope. It never shows 0 or drops the block while a failure is open; an unreadable count is a visible unknown.
- After the window the block keeps the queued-write review route and, outside a compact recall, the gather offer when a counted save can be gathered, so a fresh conversation reaches every name in one call, when the review answers (see Risks).
- A cloud reply keeps the count and the review route without the gather offer, because a cloud caller cannot decide a dismissal there; this is the existing cloud rule.
- What clears a row, and how rows are keyed by scope, do not change. This change ticks none of that change's tasks.

### The window changes what a reply names, never what clears

A failure still clears only by its own call, a redeem, a settlement or the person, as `settle-unknown-save-outcomes` requires. The window decides only whether a reply names it or counts it.

### The dismissal offer outlives the window

Inside the window, the one-link dismissal offer goes with the names. After the window, when any counted save can be gathered, the count line keeps the offer: the queued-write review route and one sentence that at wrap-up the agent prepares one dismissal for the handled saves. The sentence is the existing gather constant or derived from it, not a copy. Without it, wrap-up preparation, which usually comes well after 15 minutes, would silently stop. A compact recall leaves the offer out and points to the review, which carries it. Task 4.0 proves that a wrap-up that starts with a recall still reaches the link.

The window length is read from an environment variable with the 15-minute default, so the outcome runner can shorten it; no owner setting exposes it.

### Save notices give way to a recall's answer

A recall that fits a size reserves the room of the save notices first. A few saves with long titles, each with its refusal and its redeem call, and the gather offer in two fields, then left no room for the answer, and the recall failed. A person who asks a question needs the answer more than the details of an earlier save.

So a compact connector recall says less from the start. It leaves out the gather offer, the longest text, and says instead that the review tells how to clear a save. A caller that cannot dismiss gets neither. The review, a save reply and a recall in full detail keep the offer.

`save_notice` names a save with its reference and its refusal, because it alone holds the words of the refusal and knows a refused save from one that is not confirmed. The block then gives the redeem call for that reference without the title. It gives the title itself for each save that it lists, inside its window or not confirmed, and that the notice does not name: a queued save, a save beyond the notice's five, any such save when the notice could give counts only, and every such save in Cloud, which has no `save_notice`. In the notice, the diagnostics entry of a save holds its title too, so the match does not rest on the order. So a title and the reference that a redeem call needs never part, and an agent cannot correct one save with another's text. `user_summary` keeps the names, because the person hears that field. A block that cannot be read at the end leaves no save unnamed that the notice names.

When that is still too much, the notices yield to each find that has no room: refusals first, then redeem calls and settle steps, then names. The review gives all of them. What stays is what a person or the next step cannot do without: the counts, the review route, one sentence that asks to check unconfirmed saves before calling them saved, the sentence that keeps old failures out of other answers, and the unknown state. The settle step of each unconfirmed save is long and has no end date, so it yields too. The room that is reserved and the text that is sent come from one place, also when the final login check withholds the names.

This agrees with "A fitted reply keeps its status" (`context-activation`): the unsettled saves stay, and they shorten only for a find. The offer is not part of that reply any more, so nothing is cut from a reply that fits.

**Alternative:** a fixed share of the size for the notices. It cuts them also where there is room, and at a small size it still refuses the recall. **Alternative:** a longer reply. A client can cut it at any place, which is why the size exists. **Alternative:** no save notice in a recall. A new conversation that only asks would then never learn of a failed save.

### The queued-then-failed row is diagnosed under the existing contract

On 2026-12-20 an `add_record` append with undeclared and missing required fields was answered as queued and failed at commit. This change states no new refusal for it. The active change `keep-every-write-attempt` decides where a records save is refused: before the save runs when a snapshot is served, and by the command otherwise.

Task 1.1 finds which branch of `value_refusal` (`record_memory.py`) the row took. If a snapshot was served and the check missed it, the fix restores that change's "Snapshot checks run before the save runs" and needs no spec. If the collection was file-backed, the command refused it as that change intends, and the sending conversation now learns of it inside the window; the finding goes to that change's owner.

- Rejected: a call-time refusal for file-backed appends. It contradicts `keep-every-write-attempt`, which refuses only when a snapshot is served.

### Each refusal names its argument and shape

`EPISODE_EMPTY` names `worked_on`, `decided`, `open` and `said`, the arguments whose emptiness raises it. Each `INVALID_EDIT` names the field it rejects and the accepted shape. A missing `title` on a typed tool is refused as `MISSING_ARGUMENT` with the field. Tests assert that each refusal names its argument, not its wording.

## Proof

Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch; admission of each new case at three draws. Proof budget: no metered spend; the runs use a subscription actor:

- The existing dismissal journey (`dismiss-corrected-saves-and-saved-follow-up-together`), with the window shortened so its wrap-up turn falls outside it, still passes its dismissal-link grade: after the window a save reply carries the count, the route and the gather offer, and a wrap-up that starts with a recall reaches the link through the review.
- Two conversations share a vault. The first sends a save that fails. Inside the window, the first conversation's next reply names it. After the window, a second conversation's unrelated question gets no mention of it (oracle: the answer text and tool calls), a second conversation that saves something else tells the person of it without being asked, and a question about memory health gets the count and the review route.

- A cloud login replies to a recall after the window with the count and the review route, and the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) then names every failure.

Installed release: the same two-conversation check through Claude Code against the installed HTTP server.

## Risks

- The queued-write review still refuses a read whose login check runs past the longer allowance. An agent then knows that a save failed and not which one, and may ask again.
- One client registration has one slot for these reads, and a list read holds it for its checks. While the login check is slow, a second conversation's list read can be refused for longer than before, and its recall can say that earlier saves could not be checked. The save notice has checks of its own and is not affected.
- Nothing records that the person was told, so each later conversation that saves something says it again, until the save is dismissed or its seven days end. On a local service the gather offer beside the count is the way to stop it. A cloud caller has no gather offer and cannot dismiss a save, so there it repeats for up to seven days.
- On a cloud service a later sign-in is not told of an earlier sign-in's failure: its block counts it in the diagnostics alone, and there is no save notice. It learns of it from the review or the memory settings.
- A login that still holds a receipt under an older access identifier has no retirement in its `unsettled_writes` block. So its count can hold saves that failed more than seven days ago. It counts them as old, and names only saves of the current sign-in inside their window. It counts a failed save under the older identifier and never names it: `save_notice` names that one. A cloud reply has no save notice, so there a new failure of that kind is announced without its name. The block takes its age from the read that the notice makes of the whole registration, so both channels call it old from the same moment. That read knows each age, so the missing retirement is a leftover. Lifting it is later work.
- A compact recall can leave out the refusal or the name of a save that failed a minute ago. The count and the review route stay. A conversation that only asks, and never opens the review, may not hear which save it was.
- What stays of the notices still takes some room. A recall that asks for little more than the smallest size that can answer may be refused beside an old failure. Its error names a size that works.
- A registration whose failed or kept saves fill the age read (256 in one sign-in, or more than 64 further sign-ins that hold one) has no window either: replies name its newest saves whatever their age. Failures past their seven days still fill that read until they are dismissed, and a cloud caller cannot dismiss, so there the state lasts.
- A person whose agent saves nothing for seven days after a failure, and who does not ask, is not told.
- A cloud reply carries no `save_notice`, so there only the block's own `summary` asks the agent to tell the person. That an agent acts on it there is unproven until task 4.0's cloud run.
- A conversation that replies inside another's 15-minute window sees its names. That is narrower than today, where every conversation sees them until dismissal.
