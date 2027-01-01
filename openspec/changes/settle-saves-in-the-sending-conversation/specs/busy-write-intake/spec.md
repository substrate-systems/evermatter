## MODIFIED Requirements

### Requirement: A failed save is named on its sender's next owner reply

After its count line, the `save_notice` of an owner reply, read or write, SHALL, unless a compact recall lacks the room, name up to five failed saves of the caller's client registration, newest first, for 15 minutes after each failure and on the reply to any call that resends or settles that save. Each save's reference, code, tool and refusal text SHALL appear only in one diagnostics line. After that window, every owner reply SHALL carry one count line with the queued-write review route and no title, reference or diagnostics, and the line SHALL name the review with a tool that the serving surface lists. When every save that the notice counts is past its window (no named save, no save that is not confirmed and no failure inside its window), that line, and the count sentence of a recall reply's block, SHALL also say that the save may come from another conversation, that the agent leaves it out of an answer about something else, and that it tells the person in one line after it saves something for them, or when they ask about their saves; in every other state that line SHALL NOT say so. When every named save is a failed one, the notice SHALL ask the agent to tell the person what failed only if its conversation sent the save, and otherwise to leave it out of an answer about something else; when none is confirmed, it SHALL ask every conversation to tell the person; when both kinds are named, it SHALL ask for each kind apart in the same way. The block's sentence follows the same rule for the saves that the block itself counts, which are the caller's own sign-in's. The queued-write review SHALL give each save's title to a caller who may read stored details, and SHALL list the failed and kept saves of the caller's client registration to exactly the callers, and under exactly the guard, that a lookup by reference applies to them, from at most as many other sign-ins as the notice ranks for its names, so that it lists what the notice counts. For such a caller, the memory settings SHALL count those saves among the ones that the list shows, beside the caller's own failed and kept saves; another sign-in's kept save joins that count when its grace ends, and a failure that no login is matched to yet keeps the count and next step that `unify-durable-write-receipts` sets. The list's own summary SHALL count each failed save, and each kept save that no later save superseded, as a failed one; the list SHALL mark a superseded save, and neither the summary nor the settings SHALL count it. When a counted save can be gathered, that line SHALL, outside a compact recall, also carry the gather offer: one sentence that at wrap-up the agent prepares one dismissal for the handled saves, from the one constant that the gather line uses. Inside the window the dismissal offer SHALL go with the names. The window SHALL change only what a reply names, never what clears a failure: "A named failure clears only by its own call, a redeem, a settlement or the person" decides that. A failed save SHALL stay counted and listed by the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) until then or for its seven days. The window SHALL apply to failed saves and start at the failure time, never at the time of a reply; a kept row that its grace period hides SHALL start it when the grace ends. A save whose outcome is not confirmed SHALL, outside a compact recall, keep its current naming and settle step. A later sign-in of the registration SHALL be told only while it has no connector restriction. Another registration's failed saves SHALL stay out of the notice and `user_summary`; their count stays in a save or recall reply's diagnostics. The window SHALL be read from an environment variable, 15 minutes when it is unset; no owner setting SHALL expose it.

#### Scenario: A failed save is named inside its window

- **WHEN** a login's save fails with a public refusal
- **THEN** every owner reply in the next 15 minutes carries a line that names the note, says it was not saved, and quotes the public remediation
- **AND** a line asks the agent to tell the person if its conversation sent the save, and otherwise to leave it out of an answer about something else
- **AND** a diagnostics line carries the reference, the code, the tool and the refusal's words, and no named line does
- **AND** the lines go when the owner dismisses the save

#### Scenario: A read inside the window names the failure

- **WHEN** a login's queued save is refused for its value and ends failed
- **AND** the login's next call, inside the window, is a search
- **THEN** the search reply names the failed save, says it was not saved and quotes the public remediation

#### Scenario: After the window the notice is one count line

- **WHEN** 15 minutes have passed since a save failed and the owner has not dismissed it
- **THEN** every owner reply carries one count line with the queued-write review route
- **AND** it carries no title, reference or diagnostics
- **AND** it tells the agent to leave the save out of an answer about something else, and to tell the person in one line after it saves something for them, or when they ask about their saves
- **AND** the review that it names lists the save with its title, for a caller who may read stored details
- **AND** the failure is still cleared only by the means that "A named failure clears only by its own call, a redeem, a settlement or the person" lists

#### Scenario: A newer save beside an old one words the count line plainly

- **WHEN** one failed save is past its window and another save is inside its window or not confirmed
- **THEN** the count line carries the count and the queued-write review route
- **AND** it does not tell the agent to leave a save out

#### Scenario: A later sign-in's review lists what its count line counts

- **WHEN** a login may look up by reference a failed or kept save that an earlier login of its client registration sent
- **THEN** that login's queued-write review lists the save with its title
- **AND** another client registration, and a login without the stored details, reads no such save

#### Scenario: A corrected save leaves the failed one counted with the gather offer

- **WHEN** the window has passed and a queued update ended failed and the agent has sent a corrected update that applies
- **THEN** every owner reply carries the count and the queued-write review route, and every one but a compact recall the gather offer
- **AND** the failed update stays counted until it is dismissed or settled

#### Scenario: The window length can be shortened

- **WHEN** the environment variable names a shorter window and a save fails
- **THEN** replies name the save only for that shorter time and then carry the count line

#### Scenario: A hidden kept row starts its window when the grace ends

- **WHEN** a kept row is hidden by its grace period
- **THEN** no reply names it during the grace
- **AND** its window starts when the grace ends

#### Scenario: An idle sender's failure is not named hours later to another conversation

- **WHEN** a sender goes idle after a save fails
- **AND** another conversation of the same login replies hours later
- **THEN** that reply carries only the count line and names no save

#### Scenario: A save that is not confirmed keeps its naming

- **WHEN** a save's outcome is not confirmed, the window of a failed save has passed and the reply is no compact recall
- **THEN** replies still name the not-confirmed save and its settle step as before this change

#### Scenario: A resend names the failure after the window

- **WHEN** the window has passed and the sender sends the same call again, so that it receives the failed receipt
- **THEN** that reply names the failed save in full

#### Scenario: A settle call's reply names the save

- **WHEN** the window has passed and a call settles the failed save
- **THEN** its reply names that save

#### Scenario: A failure outlives its conversation

- **WHEN** the conversation that sent a failed save has ended and the window has passed
- **THEN** the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) names the save with its reason
- **AND** the count line stays until the owner dismisses or settles it, or for its seven days

#### Scenario: A later sign-in of the same client is told

- **WHEN** a client of a local service signs in again after a save of its earlier login failed
- **THEN** the new login's next owner reply names that save inside the window and carries the count line after it

#### Scenario: A registration with a connector restriction sees the count

- **WHEN** the later sign-in has a connector restriction
- **THEN** its notice holds the count line alone

#### Scenario: Another client's reply counts the failure only in its diagnostics

- **WHEN** a second client registration's login gets a save or recall reply after the first client's save failed
- **THEN** its `save_notice` and its `user_summary` neither count nor name the save
- **AND** the diagnostics part of its `unsettled_writes` counts one failed save of another login, as today, with no title or reference

#### Scenario: A queued save is never named

- **WHEN** a save is queued and then applies
- **THEN** no notice names it at any time

#### Scenario: More than five failures are counted

- **WHEN** the registration holds seven failed saves inside their windows
- **THEN** the notice names the newest five and says "And 2 more; see review."

## ADDED Requirements

### Requirement: The unsettled block applies the same window as the notice

The `unsettled_writes` block of "Unsettled saves stay on every reply until their state settles" (`keep-every-write-attempt`) SHALL apply the notice's window through the one retirement rule that both use (`write_intake_notice.retirement`). Inside the window the block SHALL be unchanged, outside a compact recall. The block SHALL keep that requirement's reason: a failure stays reachable from every conversation. What clears a save and how rows are keyed by login scope SHALL NOT change.

#### Scenario: The block names the save inside the window

- **WHEN** a failed save is inside its window
- **THEN** the reply's `unsettled_writes` lists it with its reference and, outside a compact recall, its title, as before

#### Scenario: Both channels agree

- **WHEN** a save passes its window
- **THEN** the notice and `unsettled_writes` stop naming it on the same reply

### Requirement: After the window the unsettled block keeps an exact count

After the window the `unsettled_writes` block SHALL drop the titles and references of failed and kept rows past their window, and keep an exact count of them per login scope. The count SHALL never show 0, and the block SHALL never be dropped, while a failure is open and still counted. The lead sentence SHALL be dropped when no named row remains. The seven-day retirement that `land-every-valid-save` sets still ends the counting.

#### Scenario: The block keeps counts after the window

- **WHEN** a failed save is past its window
- **THEN** a recall or save reply's `unsettled_writes` carries the count per login scope and no title, reference or lead sentence
- **AND** it carries the queued-write review route and, outside a compact recall, the gather offer when a counted save can be gathered

#### Scenario: Rows that stay named keep their lead

- **WHEN** the block of a reply that is no compact recall holds a failure past its window and a save whose outcome is not confirmed
- **THEN** the failure is counted without its title or reference
- **AND** the unconfirmed save keeps its reference, next step and the lead sentence

#### Scenario: An open failure never shows zero

- **WHEN** a failure is open, past its window and within its seven days
- **THEN** the block is present and its count is at least one

### Requirement: Two states limit the window

A login that holds a receipt under an older access identifier outside the scope index SHALL have no retirement in its `unsettled_writes` block. That block SHALL name only saves inside their window and count each older one as past it. A failed save under that identifier SHALL become old there when it does in `save_notice`. A registration whose failed or kept saves fill the bounded age read SHALL have neither, in both channels: a reply names saves up to its usual limit whatever their age.

#### Scenario: One older receipt leaves an old save as a count

- **WHEN** a login holds an applied save under an older access identifier outside the index, and a failed and a kept save past their window
- **THEN** its `unsettled_writes` counts both and names neither, and `user_summary` says nothing of them

#### Scenario: The older receipt is itself a failed save

- **WHEN** a login's only failed save stands under an older access identifier outside the index, and is past its window
- **THEN** its `unsettled_writes` counts that save as an old one, gives the review route, and `user_summary` says nothing of it

#### Scenario: The older receipt is a new failure

- **WHEN** that save is still inside its window
- **THEN** `save_notice` names it, and `unsettled_writes` and `user_summary` count it as a save that is not confirmed

#### Scenario: One older receipt keeps a new failure named

- **WHEN** the same login has a failure inside its window
- **THEN** its `unsettled_writes` lists that failure, with the title outside a compact recall

#### Scenario: A backlog that fills the read has no window

- **WHEN** one sign-in holds as many failed saves as the age read reaches, all past their window
- **THEN** the notice names the newest ones up to the usual limit, and `unsettled_writes` lists them, with their titles outside a compact recall

### Requirement: Save notices give way to a recall's answer

A compact recall SHALL say, in place of the gather offer, that the review tells how to clear saves. `save_notice` SHALL give a save's title with its reference and refusal. The block SHALL give the title of each listed save the notice does not so name. A settle step SHALL stand once, with the title. For each find without room, refusals, then redeem calls and settle steps, then titles SHALL yield. Counts, review route, unknown state and one sentence each on unconfirmed and old saves SHALL stay.

#### Scenario: Many new failures beside a question

- **WHEN** a login has five failed, five kept and five unconfirmed saves with long titles, all named by their rules, and recalls at the default size about something that its memory holds
- **THEN** the reply holds leads that answer the question, the exact counts and the review route, and says how many saves it does not name

#### Scenario: Old failures beside a question

- **WHEN** a login has only failures past their window and recalls about something else
- **THEN** the reply holds the counts, the review route and the sentence that keeps them out of the answer, and no gather offer

#### Scenario: A reply with room

- **WHEN** a login has one new failure and the reply has room for it
- **THEN** `user_summary` says nothing of a save whose input is kept, `save_notice` says that it was not saved and why, with its reference, and the block gives the redeem call for that reference without the title

#### Scenario: Three kept saves whose refusals yielded

- **WHEN** a recall has room for the titles and redeem calls of three kept saves, and not for their refusals
- **THEN** each title stands beside the reference that its redeem call names

#### Scenario: The block cannot be read

- **WHEN** a login has a new failure and the block's read ends unknown
- **THEN** `save_notice` names the failure and the block says that earlier saves could not be checked

#### Scenario: Replies that keep the whole notices

- **WHEN** the same login saves something, opens the queued-write review or recalls in full detail
- **THEN** the notices keep the refusals, the redeem calls and the gather offer

### Requirement: A reply's summary speaks only of saves inside their window

An agent repeats `user_summary` as it stands, so a recall or save reply SHALL add to it only the block's sentences about saves that are not past their window. When the block holds only failures past their window, the reply SHALL add nothing to `user_summary`; the block keeps its own summary. A signed login's reply, whose block the transport adds after its final login check, SHALL follow the same rule.

#### Scenario: A recall reply with only old failures leaves its summary as it was

- **WHEN** every failure that the block counts is past its window
- **THEN** the reply's `user_summary` is unchanged
- **AND** the block's `summary` carries the count, the queued-write review route and the sentence about another conversation

#### Scenario: A mixed recall reply speaks of the newer save alone

- **WHEN** the block holds a failure past its window and a save inside its window or not confirmed
- **THEN** `user_summary` takes the sentences about the newer save and none about the older one

### Requirement: A slow login check does not close the review of saves

Each login check of a queued-write list read SHALL get the allowance that a lookup by reference gets. When the last check before delivery runs out of time, the service SHALL withhold the list and answer with the retryable status refusal. It SHALL report changed authorization only for a refused login or a changed content boundary, and SHALL word the refusal of a list read as a read. A call that may have changed something SHALL keep the wording of a write.

#### Scenario: A loaded host still lists the saves

- **WHEN** a valid login lists its saves and each login check outlasts the short allowance but not the longer one
- **THEN** the list is returned

#### Scenario: A check that runs out of time releases nothing

- **WHEN** the last login check of a list read cannot finish
- **THEN** the reply names no save and says that the read may be sent again

### Requirement: A record or plan save is titled by its item

The stored title of a save SHALL be its own title. An added record or plan item without one SHALL take its item's `title`, else `name`, with the collection's name in brackets unless the call gives the collection's id. A session recap SHALL take its subject. Any other save SHALL take its target's file name, the folder's name for a manifest file, or the id that the call gives. A caller without stored details SHALL get no title.

#### Scenario: A row and a plan item are named by their item

- **WHEN** a record append or a plan item addition that carries a title or name is kept or fails
- **THEN** its stored title is that title or name, with the collection's name in brackets when the call gives a name or path

#### Scenario: A collection given by its id is not shown beside the item

- **WHEN** a record append names its collection by id and its item carries a title
- **THEN** its stored title is the item's title alone

#### Scenario: A session recap is named by its subject

- **WHEN** a session recap with a subject is kept or fails
- **THEN** its stored title is that subject, never the id of its episode

#### Scenario: A row without a title is named by its collection

- **WHEN** a save that adds an item gives it neither and its target is a collection's manifest file
- **THEN** its stored title is the collection's folder name, never the manifest file name

#### Scenario: A save that names nothing stays untitled

- **WHEN** a save has no title, no item title and no target
- **THEN** it stores no title, and a title that an earlier release stored does not change

#### Scenario: A rename is not named by the title it sets

- **WHEN** an edit that changes an item's title is not confirmed
- **THEN** its stored title is the collection as the call names it, so the settle step never sends the agent to a title that may not exist

### Requirement: The unsettled block keeps the way to every counted failure

After the window, the `unsettled_writes` block SHALL keep the queued-write review route and, outside a compact recall, the gather offer when a counted save can be gathered, so a fresh conversation reaches every name in one call. An unreadable count SHALL be a visible unknown, never 0.

#### Scenario: A fresh conversation reaches every failure

- **WHEN** a cloud login's recall comes after the window
- **THEN** its block carries the count and the queued-write review route
- **AND** the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) names every counted failure

#### Scenario: An unreadable count is unknown

- **WHEN** the count cannot be read
- **THEN** the block says the count is unknown and does not show 0
