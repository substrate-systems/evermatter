## ADDED Requirements

### Requirement: An agent prepares one link for several saves

Through `decide_review_item` with the decision `dismiss`, an agent SHALL be able to name several kept or failed saves as a list in `review_item`, with one reason. The call SHALL return one confirmation link for all of them, single-use and valid for 24 hours, and SHALL change no save. The person's sentence SHALL say that the link replaces any earlier link for the same saves. A single reference, and a list of one, SHALL behave as a single dismissal.

#### Scenario: Five failed saves get one link

- **WHEN** the agent sends `decide_review_item` with `dismiss`, a reason and a list of five failed save references that it reaches
- **THEN** the reply leads with "Prepared: one link for 5 failed saves. Nothing is removed until the person confirms it."
- **AND** the reply gives the person one confirmation link and says that it replaces any earlier link for these saves
- **AND** every one of the five saves keeps its state, its arguments, its version and its pinned files

#### Scenario: A list of one is a single dismissal

- **WHEN** the agent sends a list that holds one reference
- **THEN** the reply and the link are the same as for that reference sent as a string

### Requirement: A shared dismissal covers at most 20 distinct saves

One shared link SHALL cover at most 20 distinct saves. The service, not the tool schema, SHALL enforce the limit. A reference that appears twice SHALL count once. A list with more than 20 distinct references SHALL prepare nothing and SHALL say to send the rest in a second call.

#### Scenario: A list longer than the limit is refused

- **WHEN** the list holds 21 distinct references
- **THEN** the call prepares nothing and says that one link covers at most 20 saves and to send the rest in a second call

#### Scenario: A repeated reference counts once

- **WHEN** the list holds 21 entries that name 20 distinct saves
- **THEN** the link covers those 20 saves

### Requirement: Every save of a shared dismissal is checked before anything is prepared

The service SHALL check every named save before it writes anything. Each SHALL be a kept-save reference that the caller reaches, in state `kept` or `failed`. A missing reference and a reference that the caller does not reach SHALL get the same answer. If any save fails a check, the call SHALL prepare nothing and SHALL name each save that cannot go in the link and what to change.

#### Scenario: A list with a save the caller cannot use prepares nothing

- **WHEN** the list holds a reference that the caller does not reach, a reference that names no save, or a reference that is not a kept save
- **THEN** the call prepares nothing
- **AND** the reply names each such reference and says to send the call again without it
- **AND** the unreachable reference and the reference that names no save get the same words

### Requirement: A save that may have landed unseen cannot share a link

A save that carries `MUTATION_OUTCOME_UNKNOWN`, in any state, SHALL NOT go in a shared link. A save whose commit was reached SHALL NOT go in one unless its cleanup was confirmed. A save whose follow-up failed after a confirmed commit MAY share the link. The refusal SHALL give each excluded save its own next step.

#### Scenario: A save that may have reached its commit keeps its own step

- **WHEN** the list holds a save whose outcome is not known, a read-first save that was settled as superseded, or a save whose commit was reached without a confirmed cleanup
- **THEN** the call prepares nothing
- **AND** the reply names that save and gives its own next step

#### Scenario: A save whose follow-up failed shares the link

- **WHEN** the list holds two failed saves and one save that saved but whose follow-up failed
- **THEN** the call returns one link for the three saves
- **AND** the person's sentence says that one of them saved but a follow-up step failed

### Requirement: A list of saves takes dismiss only, where the person can confirm

A list SHALL be refused for any decision other than `dismiss`, before it reaches any other command. A Cloud cell SHALL refuse a list while its switch for the person's decisions is off.

#### Scenario: A list takes dismiss only

- **WHEN** the agent sends a list with the decision `settle` or `accept`
- **THEN** the call is refused and says that a list of saves takes `dismiss` only
- **AND** no review item and no save changes

#### Scenario: A Cloud cell waits for its switch

- **WHEN** a Cloud cell with its switch for the person's decisions off receives a list
- **THEN** it refuses the call and changes no save

### Requirement: The person sees every save that a shared link covers

After a fresh owner sign-in, the confirmation page for a shared link SHALL show the agent's reason and one entry for each save in the link. Each entry SHALL show the save's title, its command, the refusal that the save records, whether a later save of the same target landed, and its kept input or "Input not kept". The shared page SHALL NOT read each target's current state.

#### Scenario: The page lists each save with its later-save line

- **WHEN** the person opens a shared link for five failed saves, three of which a later save of the same target answered
- **AND** signs in as the owner
- **THEN** the page lists five entries
- **AND** three entries say that a later save of the same target landed

#### Scenario: An older store without the later-save column

- **WHEN** the intake store has no later-save column
- **THEN** the page lists every save and reads its later-save line from its superseded time alone

### Requirement: The shared page stays bounded and safe

The page SHALL cut each kept input at 4 KiB and say when it did, and SHALL cut every other shown value to a fixed bound. It SHALL show every stored and agent-written value as escaped text. The confirmation route SHALL refuse an MCP token, a REST key and a request without the owner's browser sign-in.

#### Scenario: A large input is shortened

- **WHEN** a save in the link holds a 1 MiB input
- **THEN** its entry shows the first 4 KiB of it
- **AND** says that the input is shortened and that the save can be prepared alone to show all of it

#### Scenario: Markup in a title shows as text

- **WHEN** a save's title or the agent's reason holds markup or a script
- **THEN** the page shows it as plain text and runs nothing

#### Scenario: An agent cannot confirm a shared link

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call and no save in the link changes

### Requirement: A shared link resolves through its first save

A shared link SHALL resolve through its first save's mark only, read by the row's id whatever the row's state. That mark SHALL hold the link's digest, the member list and an unexpired expiry. The first save's version and state SHALL NOT decide whether the link resolves. A member's own id with the link's secret SHALL NOT resolve.

#### Scenario: A changed first save does not stop the link

- **WHEN** a later save of the same target marks the first save of a shared link after the link was made
- **AND** the first save still holds its mark
- **AND** the person opens and confirms the link
- **THEN** the first save is left alone and named as changed
- **AND** the other saves of the link are removed

#### Scenario: A redeemed first save does not stop the link

- **WHEN** the first save of a shared link is redeemed after the link was made
- **AND** the person opens and confirms the link
- **THEN** the first save is named as no longer open and its row still exists
- **AND** the other saves of the link are removed

#### Scenario: A member's id does not open the link

- **WHEN** a request names a member's own id with the shared link's secret
- **THEN** the page refuses it and no save changes

#### Scenario: A stale first save stops the whole link

- **WHEN** the first save of a shared link was dismissed by another link or by the local command
- **AND** the person opens the shared link
- **THEN** the page says that the link is unavailable
- **AND** no other save of the link is removed

#### Scenario: An expired shared link does nothing

- **WHEN** the person opens a shared link 24 hours after it was made
- **THEN** the page refuses it and no save changes

### Requirement: Confirming a shared link dismisses only unchanged open saves

Confirming SHALL run in one intake write transaction. It SHALL dismiss each member whose mark holds this link, that is still `kept` or `failed`, and whose version is unchanged since the link was made. It SHALL leave every other member as it is, then clear this link's mark from every member it did not remove, so the link works once. No save SHALL be dismissed unless the person confirms a link that names it, or the owner runs the local command for it.

#### Scenario: One changed save is left alone

- **WHEN** the person confirms a shared link for five saves
- **AND** one of them changed after the link was made
- **THEN** the other four are removed and their pinned files are released
- **AND** the changed save still holds its arguments
- **AND** the result says "Removed 4 saves." and names the save that was left alone

#### Scenario: A newer link takes a save out of the shared link

- **WHEN** the agent prepares a single dismissal for one save of a shared link
- **AND** the person confirms the shared link
- **THEN** that save is left alone and named as no longer covered by this link
- **AND** the single link still removes it

#### Scenario: A shared link works once

- **WHEN** the person confirms a shared link and opens it again
- **THEN** the page refuses it and no save changes

#### Scenario: The notice no longer counts the removed saves

- **WHEN** the person confirms a shared link that removed every save it named
- **THEN** the agent's next reply counts none of them in its save notice

### Requirement: Each save that a shared link leaves is named with its reason

The page and the result SHALL say why each save that is not removed stays: changed after the link was made, no longer covered by this link, no longer open, or already removed. A save SHALL be called already removed only when no row with its id exists, and no longer open when its row exists but is no longer `kept` or `failed`. The result SHALL lead with the number of saves removed.

#### Scenario: A save that left the open set is not called removed

- **WHEN** a save of a shared link is redeemed after the link was made
- **AND** the person confirms the link
- **THEN** that save is named as no longer open
- **AND** its row still exists

### Requirement: A prepare without a page prints commands that run as printed

Where no confirmation page serves a link, a prepare for several saves SHALL reply with one `evermatter intake dismiss` command for the saves without a confirmed cleanup, and a second one with `--effect-checked` for the saves whose follow-up failed after a confirmed commit. Each printed command SHALL run as printed.

#### Scenario: One command removes several saves

- **WHEN** the agent prepares a dismissal for three saves on a service without a confirmation page
- **THEN** the reply gives one command that names the three references
- **AND** running it on the vault's host removes the three saves and reports each

#### Scenario: A confirmed-cleanup save gets its own command

- **WHEN** the agent prepares a dismissal for two failed saves and one save whose follow-up failed, on a service without a confirmation page
- **THEN** the reply gives one command for the two failed saves and a second command with `--effect-checked` for the third
- **AND** running both as printed removes the three saves

### Requirement: The local command dismisses several saves

`evermatter intake dismiss` SHALL take one or more references, handle each as a single dismissal, report each result, and exit with a failure status when any reference was not removed. `--effect-checked` SHALL keep its meaning for every reference.

#### Scenario: One reference that cannot go does not block the others

- **WHEN** the owner runs the command with three references and one of them is applied already
- **THEN** the other two are removed
- **AND** the command reports the applied one as not removed and exits with a failure status

### Requirement: The notice offers one gathered dismissal, once

A notice or unsettled block that names a save that can take a dismissal SHALL say once, not on each line, that the agent prepares no dismissal after each correction. A save notice that names a failed save SHALL thereby still say that the agent can prepare its dismissal for the person to confirm.

#### Scenario: Three named failed saves carry the guidance once

- **WHEN** a reply's notice names three failed saves
- **THEN** the guidance on gathering dismissals appears once in the notice
- **AND** no named line asks for a dismissal

### Requirement: The agent gathers handled saves at one moment

The gathering sentence SHALL say that, when the person asks or at the end of the task, the agent prepares one dismissal naming every listed save that a landed save replaced, that the person no longer wants, or that saved but whose follow-up failed and that the agent has told the person about. It SHALL say to leave out a failed save that still needs its correction.

#### Scenario: A failure that still needs its correction stays listed

- **WHEN** one listed failed save has a landed correction and another has none and the person has not given it up
- **AND** the agent prepares the dismissal at the end of the task
- **THEN** the link names the corrected save only
- **AND** the other save stays listed

#### Scenario: A save whose follow-up failed is gathered once the person knows

- **WHEN** a listed save saved but its follow-up failed, and the agent has told the person
- **AND** the agent prepares the dismissal at the end of the task
- **THEN** the link names that save

#### Scenario: The review tool's help follows the same capability

- **WHEN** the agent reads the help of the review tool
- **THEN** on a vault where the person can confirm, the help gives the same gathering sentence as the notice
- **AND** on a vault that cannot take the person's confirmation, such as a Cloud cell without its switch, the help says that this memory cannot dismiss a save or settle one as not landed, and that a landed or superseded settlement still works

## MODIFIED Requirements

### Requirement: Only the person completes a settlement or dismissal

No MCP tool, REST command or bearer credential SHALL complete a decision, except the agent's `landed` and `superseded` settlements. A personal service SHALL complete it on a page that needs a fresh owner browser sign-in and a form post bound to it, and the page SHALL show agent-written and stored values as escaped text. A Cloud cell SHALL complete it only with a gateway confirmation assertion for that row, version and decision. A local install SHALL also offer the `evermatter intake` commands.

#### Scenario: An agent cannot complete a decision

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call
- **AND** the row is unchanged

#### Scenario: The person confirms that the save did not land

- **WHEN** the person signs in on the confirmation page and confirms `not_landed` for a row that holds its arguments
- **THEN** the row is `failed` with `committed: false`
- **AND** `review.redeem_save` on its reference runs the save

#### Scenario: The owner settles a save as landed on the local install

- **WHEN** the owner runs `evermatter intake settle <ref> --landed` for a row marked outcome unknown
- **THEN** the row closes as applied and holds no arguments

#### Scenario: The person confirms a dismissal

- **WHEN** the person confirms a prepared `dismiss` for a row that pins a file
- **THEN** the row is gone and the pinned file is released

#### Scenario: Agent-written text shows as text

- **WHEN** the agent's reason or a stored argument holds markup or a script
- **THEN** the confirmation page shows it as plain text and runs nothing

#### Scenario: A stale link does nothing

- **WHEN** the person opens a link after it was used or expired, or opens a single-save link after its row changed
- **THEN** the page refuses it and keeps every row unchanged

#### Scenario: A Cloud cell waits for the gateway's assertion

- **WHEN** a Cloud cell receives a completion without a gateway confirmation assertion for that row
- **THEN** the cell refuses it

### Requirement: A named line says only what the agent can do with that save

The first sentence of a named line SHALL be what the agent tells the person. What follows SHALL address the agent and may name a tool. The public remediation SHALL be quoted as written. No error code or raw refusal text SHALL appear. When a later save wrote the same target, the line SHALL carry the read-and-check step instead of "correct it and send it again". A not-confirmed line SHALL give one read of the target, then a `landed` settlement or the same call; a read-first one, no resend. A failed line SHALL say that the save stays listed until the person dismisses it, and SHALL NOT ask the agent to prepare its dismissal; the notice's one gathering sentence offers the dismissal.

#### Scenario: A failed save says to correct it and how it is dismissed

- **WHEN** a save failed with a public refusal
- **THEN** its line says to correct it and send it again
- **AND** it says that the save stays listed until the person dismisses it
- **AND** the notice that names it says once that the agent can gather the handled failed saves into one dismissal for the person to confirm

#### Scenario: A refused row that the collection held names its release

- **WHEN** a queued record add ends failed because a value had the wrong type and the collection kept the row as a held candidate
- **THEN** its line says to send it again with the held candidate's identifier and the corrected value

#### Scenario: A later save changes the next step

- **WHEN** a later save wrote the same target as a failed save
- **THEN** its line carries the read-and-check step
- **AND** it does not say to correct it and send it again

#### Scenario: Several unconfirmed saves have the same step

- **WHEN** a notice outside a compact recall names several unconfirmed saves whose step is the same, such as the files of one send
- **THEN** one line names them all by title, with a count for a title that they share, and gives the step once
- **AND** the diagnostics line holds the reference of each

#### Scenario: A not-confirmed save names one check

- **WHEN** a queued or kept save is not confirmed and is not read-first
- **THEN** its line says to read its target once, to settle it as `landed` when the target holds it, and to send the same call again, unchanged, when it does not
- **AND** it names no command
- **AND** a prepared dismissal still says that the outcome is not known, not that the save did not save

#### Scenario: A read-first save names the person's route

- **WHEN** a not-confirmed save is read-first
- **THEN** its line says not to send it again on the agent's own and to tell the person what the target holds now
- **AND** it says to settle it as `landed` if the target holds it
- **AND** if the change is absent, it says to wait for the person's next message
- **AND** the agent supersedes the earlier save when the person asks again or says to drop it, and sends the change once only if asked again

#### Scenario: An untitled save is named by its file name

- **WHEN** a save with no title targets a note in a folder
- **THEN** its line names the note by its file name, not by its vault path
