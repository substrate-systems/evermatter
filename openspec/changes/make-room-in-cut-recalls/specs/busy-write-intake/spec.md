## MODIFIED Requirements

### Requirement: Save notices give way to a recall's answer

A compact recall that fits SHALL carry both notices whole and say that the review tells how to clear saves. `save_notice` SHALL give a save's title with reference and refusal, the block each other title. A settle step SHALL stand once for all its saves. A cut one SHALL carry one sentence instead. Only partial coverage without a notice keeps the block whole; then, for a find or owed line, refusals, redeem calls, settle steps and last titles SHALL yield. Counts and review route SHALL stay.

#### Scenario: Many new failures beside a question

- **WHEN** a login has five failed, five kept and five unconfirmed saves with long titles, all named by their rules, and recalls at the default size about something that its memory holds
- **THEN** the reply holds leads that answer the question and, where it is cut, one sentence with the failed count, the unconfirmed count and the review's call

#### Scenario: Old failures beside a question

- **WHEN** a login has only failures past their window and recalls about something else
- **THEN** the reply holds the count, the review route and the words that keep them out of the answer, and no gather offer

#### Scenario: A reply with room

- **WHEN** a login has one new failure and the reply has room for it
- **THEN** `user_summary` says nothing of a save whose input is kept, `save_notice` says that it was not saved and why, with its reference, and the block gives the redeem call for that reference without the title

#### Scenario: Three kept saves whose refusals yielded

- **WHEN** a cut recall keeps its block whole, and has room for the titles and redeem calls of three kept saves, and not for their refusals
- **THEN** each title stands beside the reference that its redeem call names

#### Scenario: Several saves that are not confirmed

- **WHEN** a recall names three saves whose outcome is not known, all with the same settle step, and has room for that step
- **THEN** the step stands once, before the three lines, and says first that it is to be done for each of these saves, one by one
- **AND** each line gives the save's title, that it may have landed, and its reference
- **AND** where one of the three has another step, each step stands once in the notice, before the lines of its own saves
- **AND** in the block, for saves that the notice does not name, one shared step stands once beside `saves`, says that it is for each save there with `committed: null`, and no failed, kept or queued save counts as one of them; where two steps stand, each of these saves keeps its own

#### Scenario: A wish beside a new failure

- **WHEN** a login has one new failure, a line of the stance's first half fits only beside a shorter form of the notices, and that form costs the reply no part that the cut keeps longer than such a line
- **THEN** the reply holds that line beside a shorter form, which "Forms that hold different parts of the answer" chooses

#### Scenario: Forms that hold different parts of the answer

- **WHEN** no form of the notices leaves room for every find and every owed line
- **THEN** the reply takes the form beside which it lacks least, and of equal ones the longest
- **AND** the part that goes last in "The complete order" of `context-activation` for the shortest status decides first, and so back to the stance lines beyond the first half, without the key `durable`; then the number of blocks that the turn reached, and of their items and rows
- **AND** no larger reply loses the first lead that a smaller one holds, except to a row found by its name

#### Scenario: The block cannot be read

- **WHEN** a login has a new failure and the block's read ends unknown
- **THEN** `save_notice` names the failure and the block says that earlier saves could not be checked

#### Scenario: Replies that keep the whole notices

- **WHEN** the same login saves something, opens the queued-write review or recalls in full detail
- **THEN** the notices keep the refusals, the redeem calls and the gather offer

### Requirement: Other owner logins see only a count of failed saves

The `unsettled_writes.diagnostics` of every verified owner login SHALL give the number of undismissed failed saves of the owner's other logins and, except beside a cut recall's sentence, name the local `evermatter intake list` as next step. A kept save of another login SHALL count as failed once its grace ends. The block SHALL carry no title, argument, reference or time of them, and `user_summary` SHALL NOT mention them. `name-every-failed-save` names them to a later sign-in of the same client.

#### Scenario: Another login of the owner sees only a count

- **WHEN** a save that one owner client sent fails
- **AND** a second owner client recalls or saves
- **THEN** the second client's `unsettled_writes.diagnostics` counts one failed save of another login and names `evermatter intake list`
- **AND** its `user_summary` says nothing of that save
- **AND** the reply carries no title, argument, reference or time of that save

#### Scenario: Another login's kept save past its grace counts

- **WHEN** the grace of a save that the intake kept for one owner client ends and the save is still open
- **AND** a second owner client recalls or saves
- **THEN** the second client's `unsettled_writes.diagnostics` counts that save with the failed saves of other logins

### Requirement: The unsettled block keeps the way to every counted failure

After the window, the `unsettled_writes` block, or `save_notice` where a cut recall's short sentence stands there, SHALL keep the queued-write review route and, outside a compact recall, the gather offer when a counted save can be gathered, so a fresh conversation reaches every name in one call. An unreadable count SHALL be a visible unknown, never 0.

#### Scenario: A fresh conversation reaches every failure

- **WHEN** a cloud login's recall comes after the window
- **THEN** its block, or the short sentence in `save_notice`, carries the count and the queued-write review route
- **AND** the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) names every counted failure

#### Scenario: An unreadable count is unknown

- **WHEN** the count cannot be read
- **THEN** the block says the count is unknown and does not show 0

### Requirement: A reply's summary speaks only of saves inside their window

An agent repeats `user_summary` as it stands, so a recall or save reply SHALL add to it only the block's sentences about saves that are not past their window. When the block holds only failures past their window, the reply SHALL add nothing to `user_summary`; the block keeps its own summary, except beside a cut recall's sentence in `save_notice`. A signed login's reply, whose block the transport adds after its final login check, SHALL follow the same rule.

#### Scenario: A recall reply with only old failures leaves its summary as it was

- **WHEN** every failure that the block counts is past its window
- **THEN** the reply's `user_summary` is unchanged
- **AND** the block's `summary`, or that sentence, carries the count, the queued-write review route and the sentence about another conversation

#### Scenario: A mixed recall reply speaks of the newer save alone

- **WHEN** the block holds a failure past its window and a save inside its window or not confirmed
- **THEN** `user_summary` takes the sentences about the newer save and none about the older one

### Requirement: After the window the unsettled block keeps an exact count

After the window the `unsettled_writes` block SHALL drop the titles and references of failed and kept rows past their window, and keep an exact count of them per login scope. The count SHALL never show 0, and the block SHALL never be dropped, while a failure is open and still counted. The lead sentence SHALL be dropped when no named row remains. The seven-day retirement that `land-every-valid-save` sets still ends the counting.

#### Scenario: The block keeps counts after the window

- **WHEN** a failed save is past its window
- **THEN** a recall or save reply's `unsettled_writes` carries the count per login scope and no title, reference or lead sentence
- **AND** it, or a cut recall's short sentence in `save_notice`, carries the queued-write review route and, outside a compact recall, the gather offer when a counted save can be gathered

#### Scenario: Rows that stay named keep their lead

- **WHEN** the block of a reply that is no compact recall holds a failure past its window and a save whose outcome is not confirmed
- **THEN** the failure is counted without its title or reference
- **AND** the unconfirmed save keeps its reference, next step and the lead sentence

#### Scenario: An open failure never shows zero

- **WHEN** a failure is open, past its window and within its seven days
- **THEN** the block is present and its count is at least one

### Requirement: Two states limit the window

A login that holds a receipt under an older access identifier outside the scope index SHALL have no retirement in its `unsettled_writes` block. Its block SHALL name saves inside their window only, and count as past it each save that is older than seven days or whose age it does not read. A registration whose failed or kept saves fill the bounded age read SHALL have neither, in the block and in the notice: a reply names saves up to its usual limit whatever their age.

#### Scenario: One older receipt leaves an old save as a count

- **WHEN** a login holds an applied save under an older access identifier outside the index, and a failed and a kept save past their window
- **THEN** its `unsettled_writes` counts both and names neither, and `user_summary` says nothing of them

#### Scenario: The older receipt is itself a failed save

- **WHEN** a login's only failed save stands under an older access identifier outside the index
- **THEN** its `unsettled_writes` counts that save as an old one, it or a cut recall's short sentence in `save_notice` gives the review route, and `user_summary` says nothing of it

#### Scenario: One older receipt keeps a new failure named

- **WHEN** the same login has a failure inside its window
- **THEN** its `unsettled_writes` lists that failure, with the title outside a compact recall

#### Scenario: A backlog that fills the read has no window

- **WHEN** one sign-in holds as many failed saves as the age read reaches, all past their window
- **THEN** the notice names the newest ones up to the usual limit, and `unsettled_writes` lists them, with their titles outside a compact recall

### Requirement: A failure stops being announced a week after it failed

The save notice SHALL stop counting and naming a failed or kept save seven days after it failed, and a count that leaves saves out SHALL say "in the last 7 days", or in a cut recall's short sentence "in 7 days". The `unsettled_writes` block SHALL follow the same rule. Only the announcement ends: the save's row, input and review entry stay. A save whose outcome is unknown SHALL stay in the notice. When the notice's bounded read does not reach every save of the registration, it SHALL retire none.

#### Scenario: A failure a week old is no longer announced

- **WHEN** a login's save failed eight days ago and another failed two days ago
- **THEN** the login's next owner reply counts and names only the newer one

#### Scenario: A retired failure stays in review

- **WHEN** the notice has stopped announcing a failed save
- **THEN** the save is still listed in review with its input kept
- **AND** the owner can redeem or dismiss it

#### Scenario: A failure leaves the notice without a store change

- **WHEN** a failed save turns seven days old while no save is written
- **THEN** the next owner reply no longer counts or names it

#### Scenario: A count that leaves out retired saves says so

- **WHEN** a login holds one failed save two days old and one eight days old
- **THEN** the notice reads "1 save failed in the last 7 days; see review."

#### Scenario: A backlog beyond the read retires nothing

- **WHEN** one scope of a registration holds more failed saves than the notice's bounded read covers, all older than seven days
- **AND** another scope of the registration holds one failed save two days old and one eight days old
- **THEN** the notice counts every one of them and carries no "in the last 7 days"

#### Scenario: An unconfirmed save is never retired

- **WHEN** a save whose outcome is unknown failed thirty days ago
- **THEN** the notice still counts it as not confirmed

#### Scenario: The short sentence of a cut recall names the seven days in fewer words

- **WHEN** a login holds one failed save two days old and one eight days old, and its recall takes the one short sentence
- **THEN** the sentence counts one save and says "in 7 days"

### Requirement: Every owner reply carries a save notice

An owner command's reply object from the serving process SHALL carry `save_notice` for unresolved saves that failed within seven days (see "A failure stops being announced a week after it failed"), a full kept cap or unreadable counts. Closed schemas, MCP replies with a separate text projection, authorization refusals before dispatch and exact receipt replies SHALL keep their wire shape. It SHALL count its registration's saves only, unknown outcomes apart, record no delivery and name saves only as `name-every-failed-save` says. Delegated sessions, stdio, CLI and disabled Cloud get none.

#### Scenario: A read carries the notice

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **AND** the login has a connector restriction
- **THEN** that login's next `search_memory` reply carries "1 save failed; see review."
- **AND** the notice names no title, reference or argument

#### Scenario: An unrestricted login's read names its failed save

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **AND** the login has no connector restriction
- **THEN** that login's next `search_memory` reply carries the count line and names the failed save

#### Scenario: Another registration's failure stays off a read

- **WHEN** a save of one client registration failed
- **AND** a login of another client registration of the owner searches
- **THEN** its reply carries no `save_notice` for that save

#### Scenario: Saves not confirmed are counted apart

- **WHEN** a scope holds two failed rows and one row marked outcome unknown
- **THEN** each eligible owner reply carries "2 saves failed, 1 save not confirmed; see review."

#### Scenario: A reply that does not arrive loses no notice

- **WHEN** a reply that carries the notice times out before it reaches the caller
- **THEN** the caller's next reply carries the same notice

#### Scenario: Failed rows from an earlier release count

- **WHEN** a scope holds three failed rows written by an earlier release, each failed within seven days
- **THEN** each eligible owner reply, except a cut recall with the one short sentence, carries "3 saves failed; see review." until the owner dismisses them or they pass seven days
- **AND** that short sentence gives the same number, as "A cut recall tells of saves in one sentence" says

## ADDED Requirements

### Requirement: A cut recall tells of saves in one sentence

In a cut compact recall one sentence SHALL replace both notices, in `save_notice` or, without one, in `unsettled_writes`; the block keeps numbers. It counts unconfirmed saves apart from failed ones and names the review's call. Only an unconfirmed save is every chat's to tell of; the others only if this chat sent them, or if asked. A full cap adds its line. An unknown state is said. Partial coverage without a notice keeps the block whole.

#### Scenario: Old failures beside a question

- **WHEN** three saves failed days ago, and the login recalls about something else in a reply that is cut
- **THEN** `save_notice` is one sentence with the number three, the seven days and the review's call
- **AND** `unsettled_writes` holds its number of failed saves and no sentence
- **AND** `user_summary` says nothing of saves

#### Scenario: A reply without a notice

- **WHEN** the same login gets no `save_notice`, as on Evermatter Cloud, and its list of saves is complete
- **THEN** `unsettled_writes` holds the sentence with the block's own number

#### Scenario: Saves older than seven days are not in the number

- **WHEN** two saves failed days ago and three a month ago, and the block counts all five because the login also holds a save under an older access identifier
- **THEN** the sentence says that two saves failed in seven days, and the block keeps its number five and its coverage mark
- **AND** a reply without a notice keeps the whole block, also where all its failures are older than seven days, because its number holds saves whose age was not read

#### Scenario: A later sign-in counts the failures of an earlier one

- **WHEN** one old failure came from this sign-in and three from an earlier sign-in of the same client
- **THEN** the sentence says four, `unsettled_writes` keeps the number one, and `diagnostics` gives three for the other logins without a next step

#### Scenario: A save whose outcome is not known

- **WHEN** the login has one save not confirmed and three that failed, and the reply is cut
- **THEN** one sentence says one not confirmed and three failed, that none is called saved or sent again before a look, and the review's call
- **AND** `user_summary` says nothing of saves

#### Scenario: A full cap

- **WHEN** a cap refuses new saves and the reply is cut
- **THEN** the sentence on the counted saves stands with the line on the full cap, and no other words on saves

#### Scenario: More unconfirmed saves than the block lists

- **WHEN** a login without a notice has seven saves that are not confirmed and the reply is cut
- **THEN** the sentence says seven not confirmed and none failed

#### Scenario: The short sentence makes the reply fit

- **WHEN** a reply is cut beside the whole notices, and nothing is cut beside the short sentence
- **THEN** the reply holds the short sentence and names nothing in `omitted`
- **AND** a reply that is not cut beside the whole notices keeps them

#### Scenario: The last login check withholds the block

- **WHEN** the final login check of a signed login cannot confirm the login
- **THEN** `save_notice` still holds the sentence, without the number of queued saves, and the block says that earlier saves could not be checked
- **AND** the reply stays within its size, because the room for that block was kept free

#### Scenario: Two processes answer one recall

- **WHEN** the short sentences of two processes, of the same kind, give different numbers
- **THEN** the comparison of their replies says that they differ
- **AND** a short sentence beside whole notices leaves it undecided, where the whole notices count the saves another way
