## MODIFIED Requirements

### Requirement: Save notices give way to a recall's answer

A compact recall SHALL say, in place of the gather offer, that the review tells how to clear saves. `save_notice` SHALL give a save's title with its reference and refusal. The block SHALL give the title of each listed save the notice does not so name. A settle step SHALL stand once, with the title. When the reply is cut beside these notices, the form of "A cut recall gives its saves in one short field" SHALL take their place, and no form SHALL stand between the two.

#### Scenario: Many new failures beside a question

- **WHEN** a login has five failed, five kept and five unconfirmed saves with long titles, all named by their rules, and recalls at the default size about something that its memory holds
- **THEN** the reply holds leads that answer the question, both exact counts and the review's call, and it names the newest of these saves alone

#### Scenario: Old failures beside a question

- **WHEN** a login has only failures past their window and recalls about something else
- **THEN** the reply holds the counts, the review's call and the sentence that keeps them out of the answer, and no gather offer

#### Scenario: A reply with room

- **WHEN** a login has one new failure, and nothing is cut beside the notices
- **THEN** `user_summary` names the save, `save_notice` says that it was not saved and why, with its reference, and the block gives the redeem call for that reference without the title

#### Scenario: The block cannot be read

- **WHEN** a login has a new failure, the block's read ends unknown, and nothing is cut beside the notices
- **THEN** `save_notice` names the failure and the block says that earlier saves could not be checked

#### Scenario: Replies that keep the whole notices

- **WHEN** the same login saves something, opens the queued-write review or recalls in full detail
- **THEN** the notices keep the refusals, the redeem calls and the gather offer

## ADDED Requirements

### Requirement: A cut recall gives its saves in one short field

In a cut compact recall only `unsettled_writes` SHALL speak of saves: the number that failed, the number whose outcome is not known, and the review's call. Queued saves SHALL count with the second number. One sentence SHALL ask to tell the person only beside a save or when asked, and to look in the review before one is called saved or sent again. `save_notice` SHALL be absent, and `user_summary` SHALL say nothing of saves.

#### Scenario: Old failures alone

- **WHEN** three saves failed days ago, and the login recalls about something else in a reply that is cut
- **THEN** the field holds `failed: 3` and `unconfirmed: 0`, names the review's call, and asks to tell the person only beside a save or when asked
- **AND** no other field of the reply speaks of saves

#### Scenario: A save that may have landed

- **WHEN** two saves failed, a third may have landed, and the reply is cut
- **THEN** the field holds `failed: 2` and `unconfirmed: 1`, and asks to look in the review before one is called saved or sent again
- **AND** no words in the reply ask to send the third save again without that look

#### Scenario: Only the policy was shortened

- **WHEN** nothing but the longer text of the saving policy has no room beside the whole notices
- **THEN** the reply is a cut one and holds the short field

#### Scenario: The short field makes the reply fit

- **WHEN** a reply is cut beside the whole notices, and nothing is cut beside the short field
- **THEN** the reply holds the short field and names nothing in `omitted`

#### Scenario: No room for new kept saves

- **WHEN** the kept saves have reached their limit and the reply is cut
- **THEN** the field also says that they are full

### Requirement: A cut recall names the newest save of the naming window

In a cut compact recall, `unsettled_writes` SHALL name one save: the newest that failed, or whose outcome was lost, inside the naming window. It SHALL give the save's title, its state, why it failed and its reference, for a kept save as the call that sends it again. It SHALL ask to tell the person of this save. The counts SHALL hold it too. When there is no such save, the field SHALL name none.

#### Scenario: A save refused a minute ago

- **WHEN** the save "Bread for the week" was refused a minute ago because its field `baked_on` holds no date, and the reply is cut
- **THEN** the field gives that title, that it failed, that reason and the save's reference, and asks to tell the person of it

#### Scenario: A kept save

- **WHEN** the newest save inside the window is kept
- **THEN** its entry holds the call that sends it again, and the reference stands in that call alone

#### Scenario: A long title and a long reason

- **WHEN** the title or the reason of the newest save is longer than the short field allows
- **THEN** it ends with a mark that it was cut
- **AND** the field gives no part of an instruction on what to change, and the review gives the whole one

#### Scenario: Two saves inside the window

- **WHEN** two saves failed in the last minutes and the reply is cut
- **THEN** the newer one is named, the count holds both, and the review's call stands beside them

#### Scenario: An unconfirmed save of this morning

- **WHEN** the outcome of a save was lost hours ago, and nobody has looked since
- **THEN** a cut recall counts it under `unconfirmed` and does not name it
- **AND** a recall that is not cut names it as before

### Requirement: A cut recall says when saves were not checked

When a read of the caller's saves did not end, `unsettled_writes` of a cut compact recall SHALL hold `state: unknown` and one sentence that asks to call no earlier save saved. It SHALL hold no count, and no zero. A save inside the naming window that the other read found SHALL still be named.

#### Scenario: Neither read ended

- **WHEN** neither the block nor the notice could be read, and the reply is cut
- **THEN** the field holds the unknown state and its sentence, and no number

#### Scenario: One read ended

- **WHEN** the notice found a save that failed a minute ago, and the block's read did not end
- **THEN** the field holds the unknown state, and it names that save

### Requirement: A short notice uses up nothing

The short field SHALL change no save's state, naming window or retirement, and SHALL NOT count as telling the person. The whole notices SHALL still stand in each of these: the reply to a save, a recall in full detail and, while the save is counted, every recall that is not cut. The queued-write review SHALL list every counted save with its title, its reference and why it failed.

#### Scenario: A cut recall and then a save

- **WHEN** a cut recall counted a failed save without its name, and the same login saves something next
- **THEN** the reply to that save holds the whole notice, as it does without the recall before it

#### Scenario: A cut recall and then one with room

- **WHEN** a cut recall shortened the notice of a save that failed a minute ago, and the next recall inside the window is not cut
- **THEN** that recall names the save in the whole notices

### Requirement: Two read processes compare the short field

Where two processes answer one recall, the comparison of their replies SHALL read the short field back into its counts, its named save and its unknown state. It SHALL call two short fields equal only when all three agree. A short field beside whole notices SHALL be a difference only where both give a count or a named save and these differ. Otherwise the comparison SHALL stay undecided.

#### Scenario: Another count

- **WHEN** one process counts two failed saves in its short field and the other counts three in whole notices
- **THEN** the replies differ

#### Scenario: Only the form differs

- **WHEN** both processes count the same saves, and only one reply was cut
- **THEN** the comparison is undecided, and `user_summary` is compared without what it says of saves
