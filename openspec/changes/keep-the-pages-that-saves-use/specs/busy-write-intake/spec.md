## ADDED Requirements

### Requirement: An unexpected error before the commit keeps the input

When an error without a public code ends a covered save before any observed commit, the service SHALL answer `SAVE_FAILED`, say that nothing was saved, and keep the save's input, redeemable, as for any refused save. The service log SHALL hold the error, and the reply SHALL NOT. An error after an observed commit SHALL keep its uncertain or committed outcome. A call whose input the service may not keep SHALL answer as before.

#### Scenario: A write fails for an unexpected reason

- **WHEN** `save_source` or `save_episode` ends in an error without a code before its commit
- **THEN** the reply has the code `SAVE_FAILED`, gives the kept save to redeem, and names no disk path
- **AND** a redeem of the kept save saves it once the cause is gone

### Requirement: A save that is asked again is not ended by one fault

`SAVE_FAILED` SHALL NOT end a save that runs again under the same identity: the save of a background job, a step of an account refresh, and a save whose receipt stays open for a replay. Such a save SHALL answer as before, so that the job asks again and no redeem stands beside a replay.

#### Scenario: A short fault while a link is saved

- **WHEN** the first try of a link's save ends in an error without a code before its commit, and the next try works
- **THEN** the link is saved once, and its reply says that it is saved

### Requirement: The reply says what became of the text

The reply to a kept save that ended in `SAVE_FAILED` or in a failed safety check of a vault file SHALL carry one plain sentence for the person: that the save, named by its title or by the file name of its target, is not saved, that its whole text is kept, and that it stands in the list of failed saves. The next step for the agent SHALL hold the call that reads the kept text, and that call SHALL return the save's whole input. When the input could not be kept, the sentence SHALL say so instead.

#### Scenario: The person asks for the text

- **WHEN** an unexpected error ends a `save_source` or a `save_episode`, and the agent makes the call that the reply names
- **THEN** the answer holds the whole text of that save
- **AND** the list of failed saves shows it under the name in the sentence
