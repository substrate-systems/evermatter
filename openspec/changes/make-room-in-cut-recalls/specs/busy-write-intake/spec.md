## MODIFIED Requirements

### Requirement: Save notices give way to a recall's answer

For the gather offer, a compact recall SHALL say that the review tells how to clear saves. `save_notice` SHALL give a save's title with its reference and refusal, the block each other listed title. A settle step SHALL stand once, with the title or before all saves that share it. For a find or first-half stance line without room, refusals, then redeem calls and settle steps, then titles SHALL yield. Counts, review route, unknown state and one sentence each on unconfirmed and old saves SHALL stay.

#### Scenario: Many new failures beside a question

- **WHEN** a login has five failed, five kept and five unconfirmed saves with long titles, all named by their rules, and recalls at the default size about something that its memory holds
- **THEN** the reply holds leads that answer the question, the exact counts and the review route, and says how many saves it does not name

#### Scenario: Old failures beside a question

- **WHEN** a login has only failures past their window and recalls about something else
- **THEN** the reply holds the counts, the review route and the sentence that keeps them out of the answer, and no gather offer

#### Scenario: A reply with room

- **WHEN** a login has one new failure and the reply has room for it
- **THEN** `user_summary` names the save, `save_notice` says that it was not saved and why, with its reference, and the block gives the redeem call for that reference without the title

#### Scenario: Three kept saves whose refusals yielded

- **WHEN** a recall has room for the titles and redeem calls of three kept saves, and not for their refusals
- **THEN** each title stands beside the reference that its redeem call names

#### Scenario: Several saves that are not confirmed

- **WHEN** a recall names three saves whose outcome is not known, all with the same settle step, and has room for that step
- **THEN** the step stands once, before the three lines, and each line gives the save's title, that it may have landed, and its reference
- **AND** where one of the three has another step, each step stands once, before the lines of its own saves

#### Scenario: A wish beside a new failure

- **WHEN** a login has one new failure, and a line of the stance's first half fits only beside a shorter form of the notices
- **THEN** the reply holds that line beside the longest form that leaves it room
- **AND** the shorter form costs the reply no rule in force and neither of the first two leads

#### Scenario: The block cannot be read

- **WHEN** a login has a new failure and the block's read ends unknown
- **THEN** `save_notice` names the failure and the block says that earlier saves could not be checked

#### Scenario: Replies that keep the whole notices

- **WHEN** the same login saves something, opens the queued-write review or recalls in full detail
- **THEN** the notices keep the refusals, the redeem calls and the gather offer

### Requirement: Every owner reply carries a save notice

An owner command's served reply SHALL carry `save_notice` for unresolved saves failed within seven days, a full kept cap or unreadable counts, except beside a cut recall's short field. Closed schemas, MCP text projections, refusals before dispatch and exact receipt replies SHALL keep their shape. It SHALL count its registration's saves only, unknown outcomes apart, record no delivery and name saves as `name-every-failed-save` says. Delegated sessions, stdio, CLI and disabled Cloud get none.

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
- **THEN** each eligible owner reply carries "3 saves failed; see review." until the owner dismisses them or they pass seven days

### Requirement: Other owner logins see only a count of failed saves

The `unsettled_writes.diagnostics` of every verified owner login SHALL give the number of undismissed failed saves of the owner's other logins and, except in a cut recall's short field, name the local `evermatter intake list` as next step. A kept save of another login SHALL count as failed once its grace ends. The block SHALL carry no title, argument, reference or time of them, and `user_summary` SHALL NOT mention them. `name-every-failed-save` names them to a later sign-in of the same client.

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

## ADDED Requirements

### Requirement: Old failures take one short field in a cut recall

When a compact recall is cut beside its whole notices, and these, read in full, hold nothing but failures past their window, one sentence SHALL replace both: in `unsettled_writes`, or in `save_notice` where the block counts none. It SHALL say how many failed in the last seven days ("at least" where coverage is partial), maybe in another conversation, to mention them only beside a save or if asked, and the review's call. `diagnostics` SHALL keep the other logins' count. Other states keep both.

#### Scenario: Old failures beside a question

- **WHEN** three saves failed days ago, and the login recalls about something else in a reply that is cut
- **THEN** `unsettled_writes` holds one sentence with the number three, the seven days and the review's call, and the reply has no `save_notice`
- **AND** the number is the block's own count, as before
- **AND** `user_summary` says nothing of saves

#### Scenario: Other logins and older access identifiers

- **WHEN** other logins of the owner also have failed saves, and the caller's list may leave out saves of older access identifiers
- **THEN** the sentence says that at least three saves failed, and `diagnostics` beside it gives the number for the other logins without a next step

#### Scenario: A later sign-in counts the failures of an earlier one

- **WHEN** the old failures came from an earlier sign-in of the same client, so that the notice counts them and the block counts them for another login only
- **THEN** `save_notice` holds the sentence with the notice's number, and `unsettled_writes` holds only the number for the other logins

#### Scenario: Another save beside the old failures

- **WHEN** the login also has a failure inside its window, a save whose outcome is not known, a landed save whose follow-up failed, a queued save that waited too long, a failure that no login owns yet or a full kept cap, or a read did not end
- **THEN** both notices stand in the forms of "Save notices give way to a recall's answer"

#### Scenario: The short field makes the reply fit

- **WHEN** a reply is cut beside the whole notices, and nothing is cut beside the short field
- **THEN** the reply holds the short field and names nothing in `omitted`
- **AND** a reply that is not cut beside the whole notices keeps them

#### Scenario: The last login check withholds the block

- **WHEN** the final login check of a signed login cannot confirm the login
- **THEN** `save_notice` holds the same sentence with the notice's number, and the reply is no longer than with the block

#### Scenario: Two processes answer one recall

- **WHEN** the short fields of two processes give different numbers
- **THEN** the comparison of their replies says that they differ
- **AND** a short field beside whole notices with the same number leaves it undecided
