## ADDED Requirements

### Requirement: A thing that ends is dated on the day to act by
For a thing that ends on a day, the shipped texts SHALL ask for a plan item dated on the day to act by, in the plan's due field when it declares one, else in `window_end` alone. That is the last day when nothing has to be booked or asked first, else an earlier day.

#### Scenario: A booking is needed two weeks ahead
- **WHEN** a person shows a voucher that ends on 30 November and says to book two weeks ahead
- **THEN** the item is dated 16 November, and its title says that the voucher ends on 30 November

#### Scenario: Nothing has to be done first
- **WHEN** a voucher for a shop names only its last day
- **THEN** the item is dated on that day

#### Scenario: A ticket for one day
- **WHEN** the person shows a ticket for a train on one day
- **THEN** the item is dated on that day, and the agent makes up no earlier one

### Requirement: A day that the agent chose is named as its own
When a thing has to be booked and does not say how early, the agent SHALL date the item at least two weeks before the end, or today when that day has passed. It SHALL say in its answer and in the item's text that it chose the day. Every shipped text that forbids an invented date SHALL name this one exception.

#### Scenario: A booking is needed, and the voucher does not say how early
- **WHEN** a person shows a voucher for an activity that has to be booked, and it names only its last day
- **THEN** the item is dated at least two weeks before that day
- **AND** the answer and the item's text say that the assistant chose the day

### Requirement: The item of a thing that ends is found and saved first
The shipped texts SHALL ask for the item before any picture or note of the thing. Its title SHALL name the thing in the person's words and its last day, and who gave it when it is a gift. Its text SHALL say how long before the end the person has to act, and where that comes from.

#### Scenario: A later question in the person's own words
- **WHEN** the person asks in a new conversation about "that climbing gift I got"
- **THEN** the answer names the voucher and its last day

### Requirement: The person settles a thing that ends
The shipped texts SHALL say what each answer of the person changes, in the turn where the person says it. Used is a status of class `done`, and not wanted is one of class `dropped`. The agent SHALL NOT settle an item from its date.

#### Scenario: Told in passing that it was used
- **WHEN** the person says in another conversation that they used the voucher yesterday
- **THEN** the item gets a status of class `done` in that turn, and no later conversation raises it

#### Scenario: Ended without a word
- **WHEN** the last day passed and the person said nothing
- **THEN** the item keeps its status and stays in the agenda

### Requirement: An extension moves the last day and the day to act by
An extension that was asked for is a status that `awaits`. An extension that was given SHALL put the new last day in the title, and move the date to the new day to act by. That day is as long before the new last day as the text names, and without such a text as the old date was before the old last day. It SHALL open the item again and keep the old day in its text.

#### Scenario: Extended
- **WHEN** an item dated two weeks before its last day gets two more months
- **THEN** one update puts the new last day in the title, dates the item two weeks before it, and opens it
- **AND** the text holds the old text and the old day

### Requirement: A dated item is put off without losing its day
To put a dated item off, the agent SHALL write the day to `deferred_until`, or to the field that the plan's `follow_up` names for it, and SHALL leave the item's own date as it is. The texts SHALL name no other way: a plan that names no such field gains it from that write. The agent SHALL NOT write a start date for such an item. "Not now" with no day SHALL write nothing.

#### Scenario: Put off to a day
- **WHEN** the person says "ask me again on Friday" about a dated item
- **THEN** the item keeps its date, and no conversation before Friday raises it

#### Scenario: A plan without the field
- **WHEN** an item dated on the 11th is put off to the 18th, in a plan that was made before the shipped example named a field for it
- **THEN** the write saves the 18th in `deferred_until`, the item stays dated on the 11th, and no conversation before the 18th raises it

### Requirement: A failed part of such a save is told in the same conversation
When the item is saved and the picture is not, the agent SHALL say so in its answer and in the item's text, and SHALL say that the person has to send the picture again. When the item is not saved, the agent SHALL correct and send it again in the same conversation. When it still fails, the answer SHALL say that nothing warns yet, and name the last day.

#### Scenario: The picture fails
- **WHEN** the item is saved and the picture's save fails
- **THEN** the answer and the item say that the picture is not kept, and the item still warns

#### Scenario: The item fails for good
- **WHEN** the item is refused again after its correction
- **THEN** the answer says that nothing warns yet and names the last day

### Requirement: A connected calendar gets an entry too
When the client has a calendar connected, the shipped texts SHALL ask the agent to make an entry on the item's date as well. The entry SHALL NOT take the place of the item, and an answer SHALL NOT name the calendar as the thing that warns.

#### Scenario: A calendar is connected
- **WHEN** the agent saves a thing that ends and can write to the person's calendar
- **THEN** both the item and the entry exist

#### Scenario: No calendar is connected
- **WHEN** no calendar is connected
- **THEN** the agent saves the item and asks for no calendar
