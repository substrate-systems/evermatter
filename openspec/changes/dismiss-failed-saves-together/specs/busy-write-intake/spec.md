## ADDED Requirements

### Requirement: An agent prepares one dismissal for several saves

Through `decide_review_item` with the decision `dismiss`, an agent SHALL be able to name up to 20 distinct kept or failed saves as a list in `review_item`, with one reason. The call SHALL return one confirmation link for all of them, single-use and valid for 24 hours. The person's sentence SHALL say that the link replaces any earlier link for the same saves. Preparing SHALL change no save. The service SHALL check every named save before it writes anything: each SHALL be a kept-save reference that the caller reaches, in state `kept` or `failed`, with a known outcome and no reached commit. If any save fails a check, or the list holds more than 20 distinct references, the call SHALL prepare nothing and SHALL name each save that cannot go in the link and what to change. The service, not the tool schema, SHALL enforce the limit. A reference that appears twice SHALL count once. A list SHALL be refused for any decision other than `dismiss`, before it reaches any other command. A single reference, and a list of one, SHALL behave as a single dismissal. A Cloud cell SHALL refuse the call while its switch for the person's decisions is off.

#### Scenario: Five failed saves get one link

- **WHEN** the agent sends `decide_review_item` with `dismiss`, a reason and a list of five failed save references that it reaches
- **THEN** the reply leads with "Prepared: one link for 5 failed saves. Nothing is removed until the person confirms it."
- **AND** the reply gives the person one confirmation link and says that it replaces any earlier link for these saves
- **AND** every one of the five saves keeps its state, its arguments, its version and its pinned files

#### Scenario: A save that may have reached its commit keeps its own step

- **WHEN** the list holds a save whose outcome is not known, or a save whose commit was reached
- **THEN** the call prepares nothing
- **AND** the reply names that save and gives its own next step

#### Scenario: A list with a save the caller cannot use prepares nothing

- **WHEN** the list holds a reference that the caller does not reach, or a reference that is not a kept save
- **THEN** the call prepares nothing
- **AND** the reply names each such reference and says to send the call again without it

#### Scenario: A list longer than the limit is refused

- **WHEN** the list holds 21 distinct references
- **THEN** the call prepares nothing and says that one link covers at most 20 saves and to send the rest in a second call

#### Scenario: A repeated reference counts once

- **WHEN** the list holds 21 entries that name 20 distinct saves
- **THEN** the link covers those 20 saves

#### Scenario: A list takes dismiss only

- **WHEN** the agent sends a list with the decision `settle` or `accept`
- **THEN** the call is refused and says that a list of saves takes `dismiss` only
- **AND** no review item and no save changes

#### Scenario: A list of one is a single dismissal

- **WHEN** the agent sends a list that holds one reference
- **THEN** the reply and the link are the same as for that reference sent as a string

#### Scenario: A Cloud cell waits for its switch

- **WHEN** a Cloud cell with its switch for the person's decisions off receives a list
- **THEN** it refuses the call and changes no save

### Requirement: The person sees every save that a shared link covers

After a fresh owner sign-in, the confirmation page for a shared link SHALL show the agent's reason and one entry for each save in the link. Each entry SHALL show the save's title, its command, the refusal that the save records, whether a later save of the same target landed, and its kept input or "Input not kept". The page SHALL cut each kept input at 4 KiB and say when it did, and SHALL cut every other shown value to a fixed bound. An entry for a save that will not be removed SHALL say why: changed after the link was made, no longer covered by this link, no longer open, or already removed. The shared page SHALL NOT read each target's current state. The page SHALL show every stored and agent-written value as escaped text. The confirmation route SHALL refuse an MCP token, a REST key and a request without the owner's browser sign-in.

#### Scenario: The page lists each save with its later-save line

- **WHEN** the person opens a shared link for five failed saves, three of which a later save of the same target answered
- **AND** signs in as the owner
- **THEN** the page lists five entries
- **AND** three entries say that a later save of the same target landed

#### Scenario: A large input is shortened

- **WHEN** a save in the link holds a 1 MiB input
- **THEN** its entry shows the first 4 KiB of it
- **AND** says that the input is shortened and that the save can be prepared alone to show all of it

#### Scenario: An older store without the later-save column

- **WHEN** the intake store has no later-save column
- **THEN** the page lists every save and reads its later-save line from its superseded time alone

#### Scenario: Markup in a title shows as text

- **WHEN** a save's title or the agent's reason holds markup or a script
- **THEN** the page shows it as plain text and runs nothing

#### Scenario: An agent cannot confirm a shared link

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call and no save in the link changes

### Requirement: Confirming a shared link dismisses only unchanged saves

A shared link SHALL resolve through its first save's mark only: that mark SHALL hold the link's digest, the member list and an unexpired expiry. The first save's version SHALL NOT decide whether the link resolves. A member's own id with the link's secret SHALL NOT resolve. Confirming SHALL run in one intake write transaction. It SHALL dismiss each member whose mark holds this link, that is still `kept` or `failed`, and whose version is unchanged since the link was made. It SHALL leave every other member as it is. It SHALL report a member as already removed only when no row with its id exists, and as no longer open when the row exists but is no longer `kept` or `failed`. It SHALL then clear this link's mark from every member that it did not remove, so the link works once. The result SHALL lead with the number of saves removed and SHALL name each save that was not removed and why. No save SHALL be dismissed unless the person confirms a link that names it, or the owner runs the local command for it.

#### Scenario: One changed save is left alone

- **WHEN** the person confirms a shared link for five saves
- **AND** one of them changed after the link was made
- **THEN** the other four are removed and their pinned files are released
- **AND** the changed save still holds its arguments
- **AND** the result says "Removed 4 saves." and names the save that was left alone

#### Scenario: A changed first save does not stop the link

- **WHEN** a later save of the same target marks the first save of a shared link after the link was made
- **AND** the first save still holds its mark
- **AND** the person opens and confirms the link
- **THEN** the first save is left alone and named as changed
- **AND** the other saves of the link are removed

#### Scenario: A member's id does not open the link

- **WHEN** a request names a member's own id with the shared link's secret
- **THEN** the page refuses it and no save changes

#### Scenario: A newer link takes a save out of the shared link

- **WHEN** the agent prepares a single dismissal for one save of a shared link
- **AND** the person confirms the shared link
- **THEN** that save is left alone and named as no longer covered by this link
- **AND** the single link still removes it

#### Scenario: A save that left the open set is not called removed

- **WHEN** a save of a shared link is redeemed after the link was made
- **AND** the person confirms the link
- **THEN** that save is named as no longer open
- **AND** its row still exists

#### Scenario: A stale first save stops the whole link

- **WHEN** the first save of a shared link was dismissed by another link or by the local command
- **AND** the person opens the shared link
- **THEN** the page says that the link is unavailable
- **AND** no other save of the link is removed

#### Scenario: A shared link works once

- **WHEN** the person confirms a shared link and opens it again
- **THEN** the page refuses it and no save changes

#### Scenario: An expired shared link does nothing

- **WHEN** the person opens a shared link 24 hours after it was made
- **THEN** the page refuses it and no save changes

#### Scenario: The notice no longer counts the removed saves

- **WHEN** the person confirms a shared link that removed every save it named
- **THEN** the agent's next reply counts none of them in its save notice

### Requirement: The local command dismisses several saves

Where no confirmation page serves a link, a prepare for several saves SHALL reply with one `evermatter intake dismiss` command that names every save and needs no `--effect-checked`. The command SHALL take one or more references, handle each as a single dismissal, report each result, and exit with a failure status when any reference was not removed. `--effect-checked` SHALL keep its meaning for every reference.

#### Scenario: One command removes several saves

- **WHEN** the agent prepares a dismissal for three saves on a service without a confirmation page
- **THEN** the reply gives one command that names the three references
- **AND** running it on the vault's host removes the three saves and reports each

#### Scenario: One reference that cannot go does not block the others

- **WHEN** the owner runs the command with three references and one of them is applied already
- **THEN** the other two are removed
- **AND** the command reports the applied one as not removed and exits with a failure status

### Requirement: The agent gathers handled failed saves before it prepares a dismissal

The per-save line of a failed save SHALL NOT ask the agent to prepare its dismissal. A notice or unsettled block that names a failed save that can take a dismissal SHALL say once, not on each line, that the agent prepares no dismissal after each correction. It SHALL say that, when the person asks or at the end of the task, the agent prepares one dismissal naming every listed failed save that a landed save replaced or that the person no longer wants. It SHALL say to leave out a failed save that still needs its correction.

#### Scenario: Three named failed saves carry the guidance once

- **WHEN** a reply's notice names three failed saves
- **THEN** the guidance on gathering dismissals appears once in the notice
- **AND** no named line asks for a dismissal

#### Scenario: A failure that still needs its correction stays listed

- **WHEN** one listed failed save has a landed correction and another has none and the person has not given it up
- **AND** the agent prepares the dismissal at the end of the task
- **THEN** the link names the corrected save only
- **AND** the other save stays listed
