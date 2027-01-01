## MODIFIED Requirements

### Requirement: A thing that ends is dated on the day to act by
For a thing that ends on a day, the shipped texts SHALL ask for a plan item that holds two days. The day to act by goes in `window_end`. The last day goes in the plan's due field, which is `last_day` where the plan names no other, and in the title. No shipped text SHALL put the day to act by of such a thing into a due field. An ordinary task with one date keeps it where its plan keeps due days. The day to act by is the last day when nothing has to be booked or asked first, else an earlier day.

#### Scenario: A booking is needed two weeks ahead
- **WHEN** a person shows a voucher that ends on 30 November and says to book two weeks ahead
- **THEN** the item has 16 November as `window_end` and 30 November as `last_day`, and its title says that the voucher ends on 30 November

#### Scenario: Nothing has to be done first
- **WHEN** a voucher for a shop names only its last day
- **THEN** both fields hold that day

#### Scenario: A ticket for one day
- **WHEN** the person shows a ticket for a train on one day
- **THEN** both fields hold that day, and the agent makes up no earlier one

#### Scenario: A plan with its own due field
- **GIVEN** a plan that declares `deadline` as its due field
- **WHEN** the person shows the voucher that ends on 30 November
- **THEN** `window_end` holds 16 November, `deadline` holds 30 November, and the title says when the voucher ends

#### Scenario: The second voucher of a plan
- **GIVEN** a plan that got `last_day` with its first voucher
- **WHEN** the person shows another
- **THEN** it is saved with both days, in the same two fields

### Requirement: An extension moves the last day and the day to act by
An extension that was asked for is a status that `awaits`. An extension that was given SHALL put the new last day in the title and in the plan's due field, also where the item had none there. It SHALL move the date to the new day to act by. That day is as long before the new last day as the text names, and without such a text as the old date was before the old last day. It SHALL open the item again and keep the old day in its text.

#### Scenario: Extended
- **WHEN** an item dated two weeks before its last day gets two more months
- **THEN** one update puts the new last day in the title and in the due field, dates the item two weeks before it, and opens it
- **AND** the text holds the old text and the old day
