## ADDED Requirements

### Requirement: Each part of a recall states why it is there
Each engine SHALL put a `because` object on every note lead, rule in force, position, profile, record row and
followed link that it sends. The object SHALL hold `reason`, one value of the closed set below, and `of` where the
table asks for it. The engine SHALL give the strongest reason that is true, in the order of the table, and SHALL NOT
give a reason that it did not establish.

| `reason` | True when | `of` |
| --- | --- | --- |
| `named` | The message holds the item's own title, alias, label or row label as whole words | The words of the message that name it |
| `close` | The item's text lies close to the message in meaning: at or above the floor stored with the encoder | Nothing |
| `belongs` | A link, a parent subject or a collection joins it to an item that is already in the reply with `named` or `close` | The reference of that item |
| `standing` | The owner declared it for every conversation, or for the act that the message asks for | The act, where it has one |
| `due` | Its date is today or past, or its plan asks that it is raised | The date |
| `words` | It shares words with the message, and no stronger reason is true | The shared words |
| `general` | It is part of a list of what exists | Nothing |

What each part SHALL send:
- **A note lead:** `named`, `close`, `belongs` or `words`. `match: named` stays as it is and SHALL NOT be read as the
  reason `named`, because it does not say that the message names the page.
- **A rule in force:** `named` where the message names the rule's page, `belongs` with the page that the rule stands
  on, `close` for the rule's own line, `standing` where it is declared for every conversation or for the act, else
  `words`. `shares_turn_terms` alone SHALL give `words`.
- **A position:** `named`, `close` for the position's own line, `belongs` with its page, else `words`.

Until an engine sends `because`, a reader SHALL treat the part as it does today and SHALL NOT guess a reason.

#### Scenario: A page that only shares a common word
- **WHEN** the message "how long does the blue glaze need to dry?" reaches a page on dry stone walls by the word "dry"
- **THEN** its lead says `words` with "dry", and not `named`

#### Scenario: A rule on a page that the message reached
- **WHEN** the message names the subject Pottery and a rule in force stands on a page that belongs to Pottery
- **THEN** the rule says `belongs` with the reference of Pottery

#### Scenario: Both engines give the same reason
- **WHEN** either engine answers the same message over the same vault
- **THEN** every part carries the same `because`

### Requirement: The message chooses what a recall holds of each general list
After the release decision and before delivery is recorded, the system SHALL choose what the reply holds of the skills,
the map and the agenda. The choice SHALL read only the released packet and the message, which is the `turn` with the
`focus` of its `conversation`. It SHALL be the same for both engines, for the compact and the full form, over MCP and
over REST, where a hook reads it. The CLI SHALL keep the whole packet.

- **Skills and collections:** the ones that fit the message SHALL come with the whole summary that the packet holds.
  The first reply of a conversation SHALL also name every other one. A later reply SHALL name none of them.
- **The map:** only a line that carries a found row SHALL stay.
- **Rules in force, notes and positions:** the choice SHALL leave them as they are.

One sentence, `not_shown`, SHALL name the kinds of lists that were left out, with the call that opens them. It SHALL
give no count and no name of an item.

#### Scenario: A question about a hobby
- **WHEN** a later message of a conversation asks how long a glaze dries, in a vault with 40 skills and 25 topics
- **THEN** the reply holds the skill on glazes with its summary, no other skill and no topic
- **AND** `not_shown` says that other skills and topics exist and names the call that opens them

#### Scenario: The first message of a conversation
- **WHEN** a caller sends no token of an earlier recall
- **THEN** the reply names each skill and each collection that the released packet names, once

#### Scenario: A withheld skill
- **WHEN** the release withheld a skill from the caller
- **THEN** the reply does not name it, and `not_shown` does not count it

### Requirement: A recall without a message opens every list
A recall without a turn and without a focus is the call that opens the lists. The system SHALL leave its skills, map
and agenda whole, SHALL NOT fold them for length, and SHALL add no `not_shown`.

#### Scenario: The rest is asked for
- **WHEN** a caller follows the call that `not_shown` names
- **THEN** the reply holds every skill, topic and agenda row of the released packet

### Requirement: The agenda comes as reminders
The first reply of a conversation SHALL hold the agenda's rows that are due today, overdue or marked to raise, and the
agreed follow-ups, whatever the message is about. Its `raise_rule` SHALL say that they are reminders for the person,
named once in one line apart from the answer, and never in a crisis turn or an autonomous session. A later reply SHALL
NOT repeat them.

Any reply SHALL hold an agenda row that is related to the message: its title shares a content word with the message, its
plan is a page that the message reached, or its title holds the whole name of such a page. Nothing else of the agenda
SHALL come, and the reply's counts SHALL count only the rows that it holds.

Where the message reached nothing of its own, it may ask about the day in words that no search can know. Then the first
reply SHALL hold the whole agenda. A later one SHALL hold the rows for today, the overdue ones and the counts of the
rest. An agenda that could not be read SHALL stay and say so. No list of words SHALL decide whether a message asks about
the day.

This replaces the sentence "The compact reply SHALL keep the agenda" of the requirement "The agenda is read first",
which then holds only for a recall without a message.

#### Scenario: An unrelated first message
- **WHEN** the first message of a conversation asks about a glaze, and the plan holds "Renew the permit" for today and
  "Order tiles" for next week
- **THEN** the reply holds "Renew the permit" with the rule on reminders, and not "Order tiles"

#### Scenario: The same conversation goes on
- **WHEN** the next message of that conversation asks about the glaze again
- **THEN** the reply holds no agenda

#### Scenario: A related item
- **WHEN** a later message asks which tiles fit the kitchen
- **THEN** the reply holds "Order tiles"

#### Scenario: What do I have on today?
- **WHEN** a first message asks about the day, in any language, and reaches nothing in memory
- **THEN** the reply holds the whole agenda

### Requirement: Save notices come once beside an answer
A recall whose message reached something of its own SHALL tell of failed and unconfirmed saves once in a conversation,
and again when they change. Its token SHALL carry which ones it told of. Failures that are past their window SHALL NOT
come beside an answer. A notice that a save was found wrong, that the saves could not be read, or that the list of saves
is full SHALL come every time. A message that reached nothing may ask about the saves, so its reply SHALL hold the
notices as they are. A reply that had no room for the notices SHALL NOT claim in its token that it told of them.

#### Scenario: An old failure beside a question on a hobby
- **WHEN** the only unsettled saves failed longer ago than their window, and the message reached a note
- **THEN** the reply says nothing of them

#### Scenario: A question about the saves
- **WHEN** a message reaches nothing in memory and old failures exist
- **THEN** the reply holds their notice

#### Scenario: A wrong save
- **WHEN** a save was found wrong
- **THEN** every reply says so

### Requirement: A reply above its size folds by reason
A compact reply to a message SHALL be at most 20,000 characters, or the smaller `max_chars` that the caller names. A
longer one SHALL fold part by part: the part with the weakest reason becomes its one line first, in the order `general`,
`words`, `standing` and `due`, `belongs`, `close`, `named`, and within one reason the part that was found last goes
first. A general part SHALL leave before a stronger part folds. Lines of the other parts SHALL leave only when every part
below `named` is one line. The order SHALL NOT depend on the size, so that a larger size never holds less than a smaller
one. A part whose engine sends no reason SHALL take the one of its block: an ambiguous choice `named`, a row entry and a
position `belongs`, a rule, a preference and a profile `standing`, a due item `due`, a lead and a fitting skill `words`.

The first thing that the message found, and the saving policy in its shortest form, SHALL never leave. No recall SHALL
be refused for lack of room: where a size does not hold these, the reply is longer. The service SHALL count each block
that it folds.

Where the requirements "What the turn reached outlives what rides on every call", "The day's items shorten for an owed
line", "Owed lines arrive before the later leads" or "A profile that the message selected is kept before the rows of the
day" name another order, this requirement decides.

#### Scenario: A larger size holds no less
- **WHEN** the same packet is answered at two sizes
- **THEN** each lead, rule, line and row of the smaller reply is in the larger one

#### Scenario: A reply above the ceiling
- **WHEN** the chosen parts take 30,000 characters
- **THEN** the reply is at most 20,000 characters, its first lead is whole, and `omitted` names each folded block

### Requirement: The token claims only what the reply holds
The continuity token SHALL NOT attest the skills or the map where the choice or the fold left any of them out, and the
reply's `generation` SHALL then not name the map's.

#### Scenario: A list was chosen down
- **WHEN** a reply leaves the map out and the caller sends its token with the next recall
- **THEN** the engine does not call the map unchanged

### Requirement: A recall carries no proposal on upkeep
A recall SHALL NOT carry an upkeep proposal, in either engine, and an open proposal SHALL NOT keep the native engine from
answering. The review queue `upkeep` SHALL still list every open proposal to the owner.

#### Scenario: The first recall with an open proposal
- **WHEN** a proposal is open and a conversation sends its first recall
- **THEN** the native engine answers it, and the reply holds no proposal
- **AND** the queue `upkeep` lists the proposal

## MODIFIED Requirements

### Requirement: The default connector reply fits the size asked for

The JSON text that the connector returns for a default `activate_context` call with a message SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, also one that the transport adds after the tool returns. This bound comes after each block's own bound. A chosen reply that already fits SHALL NOT be folded. REST, the CLI, `response_detail="full"` and a call without a message SHALL NOT be cut.

#### Scenario: A short reply from a memory with many skills

- **WHEN** a caller asks for 2,500 characters and the skills list alone is longer
- **THEN** the whole returned text is at most 2,500 characters long

#### Scenario: Escaped and non-Latin text

- **WHEN** the leads hold quotes, tabs, newlines and non-Latin text
- **THEN** the returned text, with its escapes, is at most `max_chars` long

#### Scenario: A notice arrives after the packet

- **WHEN** a service notice, a disk warning or a save notice joins the reply
- **THEN** the reply with that notice is at most `max_chars` long

#### Scenario: A small memory

- **WHEN** the whole reply is shorter than `max_chars` and the caller holds the saving policy
- **THEN** the reply holds every note, rule, position and row of the released packet

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds every note, rule, position and row of the released packet

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `not_shown`, `store`, the abstention, the continuity token, the caller's unsettled saves and an order to discard held skills. It SHALL shorten `user_summary`, `limits` and `next_action` to a short sentence each only after every other fold. An update notice then waits for a later reply.

#### Scenario: The agenda gives up its rows

- **WHEN** every row of the agenda has left a reply that was too long
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part
