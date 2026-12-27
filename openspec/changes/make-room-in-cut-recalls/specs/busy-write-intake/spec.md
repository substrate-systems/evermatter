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
- **THEN** the step stands once, before the three lines, and says first that it is to be done for each of these saves, one by one
- **AND** each line gives the save's title, that it may have landed, and its reference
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

## ADDED Requirements

### Requirement: Old failures take one short sentence in a cut recall

When a compact recall is cut beside its whole notices, and these, both read, hold only failures past their window, one sentence SHALL replace both: in `save_notice` with its count, or for a caller without a notice in `unsettled_writes`. It SHALL say how many failed in the last seven days, maybe in another chat, to mention them only beside a save or if asked, and the review's call. The block SHALL keep only numbers and coverage mark. Other states, and partial coverage without a notice, keep both.

#### Scenario: Old failures beside a question

- **WHEN** three saves failed days ago, and the login recalls about something else in a reply that is cut
- **THEN** `save_notice` is one sentence with the number three, the seven days and the review's call
- **AND** `unsettled_writes` holds its number of failed saves and no sentence
- **AND** `user_summary` says nothing of saves

#### Scenario: A caller without a notice

- **WHEN** the same login gets no `save_notice`, as on Evermatter Cloud, and its list of saves is complete
- **THEN** `unsettled_writes` holds the sentence with the block's own number

#### Scenario: Saves older than seven days are not in the number

- **WHEN** two saves failed days ago and three a month ago, and the block counts all five because the login also holds a save under an older access identifier
- **THEN** the sentence says that two saves failed in seven days, and the block keeps its number five and its coverage mark
- **AND** a caller without a notice gets the whole block, because its number holds saves whose age was not read

#### Scenario: A later sign-in counts the failures of an earlier one

- **WHEN** one old failure came from this sign-in and three from an earlier sign-in of the same client
- **THEN** the sentence says four, `unsettled_writes` keeps the number one, and `diagnostics` gives three for the other logins without a next step

#### Scenario: Another save beside the old failures

- **WHEN** the login also has a failure inside its window, a save whose outcome is not known, a landed save inside its window whose follow-up failed, a queued save that waited too long, a failure that no login owns yet or a full kept cap, or a read did not end
- **THEN** both notices stand in the forms of "Save notices give way to a recall's answer"

#### Scenario: The short sentence makes the reply fit

- **WHEN** a reply is cut beside the whole notices, and nothing is cut beside the short sentence
- **THEN** the reply holds the short sentence and names nothing in `omitted`
- **AND** a reply that is not cut beside the whole notices keeps them

#### Scenario: The last login check withholds the block

- **WHEN** the final login check of a signed login cannot confirm the login
- **THEN** `save_notice` still holds the sentence, and the block says that earlier saves could not be checked
- **AND** the reply stays within its size, because the room for that block was kept free

#### Scenario: Two processes answer one recall

- **WHEN** the short sentences of two processes give different numbers
- **THEN** the comparison of their replies says that they differ
- **AND** a short sentence beside whole notices with the same number leaves it undecided
