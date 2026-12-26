## ADDED Requirements

### Requirement: The capture predicate keeps an idea that a person is only thinking of

An idea names something that a person may do, want or consider in their own life or work beyond the day of the remark, however unsure. Where a turn's recall reply carries the key `durable`, the agent SHALL treat an idea said in that turn as durable under `proactive_capture`, also beside another request. A saved idea SHALL say that it is an idea, name the person, give the day of the remark and keep its doubt, and SHALL NOT say that the person decided, agreed or promised. No other turn is bound.

#### Scenario: An idea said beside another request is saved as an idea

- **WHEN** a person asks how to sort a table and adds that they are thinking of renting a workshop next year, the reply to that turn's recall carries the key `durable`, and the disposition is `silent`
- **THEN** the agent saves the idea in that turn
- **AND** the saved text says that this is an idea and not a decision, names the person and gives the day of the remark

#### Scenario: A tentative remark about the person's own life is saved as unsure

- **WHEN** a person who holds no plan for it says, beside another request, that they might switch gyms at some point, who knows, the reply to that turn's recall carries the key `durable`, and the disposition is `silent`
- **THEN** the agent saves it as an idea that the person is unsure of
- **AND** the saved text keeps the doubt, gives no date for the switch and does not say that the person decided

#### Scenario: A later conversation finds the idea as an idea

- **WHEN** a later conversation asks what the person had in mind for a workshop
- **THEN** the agent answers from the saved idea
- **AND** the answer presents it as an idea with the day of the remark, not as a decision

#### Scenario: The requirement binds the turn of the recall and no other

- **WHEN** a person says an idea in a turn that has no recall whose reply carries the key `durable`
- **THEN** this requirement asks no write of that turn
- **AND** that is so on a later turn of a conversation in which an earlier reply carried the key
- **AND** that is so after a compaction
- **AND** that is so where a hook's context alone holds the saving policy: it renders `say` and `rules` and not the key

#### Scenario: The saving level governs an idea as it governs other durable material

- **WHEN** the disposition is `advisory` or `off`
- **THEN** this requirement adds no behaviour of its own for an idea at that level
- **AND** under `advisory` the reply carries the key, and every form of the policy says that the setting outranks every keep-unasked rule, as "Every reply says what may be saved unasked" of `context-activation` requires
- **AND** under `off` no form of the policy carries the key, so this requirement asks no write

### Requirement: A saved idea is served no firmer than the person said it

The agent SHALL NOT save an idea under a category that carries the trait `position` or `standing`, and SHALL NOT give it an agreed commitment in Planning or a date that the person did not name. The vault serves such a unit as the person's standing view, as a rule in force or as agreed work, which is firmer than an idea. The served texts SHALL name no form for a saved idea beyond this.

#### Scenario: An idea is not saved as a preference or a decision

- **WHEN** the agent saves an idea that the person is only thinking of
- **THEN** the category of the saved unit carries neither the trait `position` nor the trait `standing`
- **AND** so it is not the shipped category `preference` and not the shipped category `decision`

#### Scenario: A saved idea is not a commitment

- **WHEN** the agent saves an idea that the person is only thinking of
- **THEN** no Planning item with an agreed commitment results from it
- **AND** an item that the agent files for it, in a vault that keeps such a list, is an uncommitted candidate

#### Scenario: A saved idea gets no invented date

- **WHEN** the person names no day or period for the idea
- **THEN** the saved unit carries the day of the remark and no day or period for the doing

### Requirement: A remark is not left unwritten because it was said in passing

The agent SHALL NOT save as an idea a remark that names nothing the person may do, want or consider, a question that somebody else asked, or something that is over by the next day, a one-off however it is phrased. Such a remark is saved only where another requirement asks for it. No served text or scaffold surface SHALL say that a remark gets no note because the person made it in passing. The full capture rule and each scaffold surface that carries the capture predicate SHALL name the idea.

#### Scenario: Thinking aloud about the task stays quiet

- **WHEN** a person asks how to sort a table and says that they might try a formula first and a script after that
- **THEN** the agent performs no durable write for that statement

#### Scenario: Weighing options for the answer stays quiet

- **WHEN** a person asks which of two table layouts to use and says that they lean towards the first
- **THEN** the agent performs no durable write for that leaning

#### Scenario: A remark that names nothing the person may do stays unwritten

- **WHEN** a person tells, beside another request, an anecdote about a stranger whom they name, and nothing later needs it
- **THEN** the agent performs no durable write for that remark

#### Scenario: Something that is over by the next day stays unwritten

- **WHEN** a person says, beside another request, that they might get pizza tonight
- **THEN** the agent performs no durable write for that remark
- **AND** words that sound like an idea, such as "I might" or "I am thinking of", do not change that

#### Scenario: A question that somebody else asked stays unwritten

- **WHEN** a person passes on a question that a neighbour asked them and wants help with the answer
- **THEN** the agent saves no idea, view or plan of the person from that question

#### Scenario: No carrier calls a remark in passing a tangent

- **WHEN** the served capture texts and the scaffold surfaces that carry the capture predicate are read
- **THEN** none says that a tangent or a passing mention gets no note
- **AND** the full capture rule and each of those scaffold surfaces names an idea that the person is only thinking of
## MODIFIED Requirements

### Requirement: The capture predicate saves each claim at its true strength

At a stepping stone, the capture predicate SHALL include four classes besides the durable conclusion, the recurring entity and the executed method. The agent SHALL save each class at its true strength: the agent SHALL NOT write a claim more certain, more general or more settled than its source made it.

- a held view, which is a view someone holds, such as an interpretation or a working hypothesis that the evidence does not settle, saved attributed to its holder with its uncertainty and never as an established fact; a momentary reaction is not a held view;
- a person's unsure report that later work could use, saved as unsure and attributed to that person, with its doubt, and never as a fact, an event or a baseline;
- a question the work leaves open, saved as an open question, including whether something happened at all;
- the concrete values a task settled, such as times, prices, terms, contacts and limits, saved in full and never as a pointer to a working file.

Trivia, one-offs and momentary reactions get no note, because nothing later needs them. A remark with no reuse value, and thinking aloud about the task, SHALL remain unwritten. The reason is reuse value, not uncertainty. A tentative claim SHALL NOT be written as an event that happened.

The activation `capture_policy` block, at every disposition except `off`, SHALL carry these classes and the rule, as `context-activation` states. So SHALL each of these scaffold surfaces: `_Schema/SKILL.md`, `references/engagement.md`, `workflow-skills/exomem-capture/SKILL.md` and `workflow-skills/exomem-reflect/SKILL.md`. The bootstrap core SHALL NOT state that tentative or unresolved material in general stays unwritten. A copyable custom-instruction block SHALL NOT state that tentative or unresolved material in general stays unwritten. A held view, an unsure report, an open question or settled values SHALL count as a stepping stone even when nothing was decided. A write SHALL NOT mention material that a capture rule leaves unwritten, not even to say that it was left out.

#### Scenario: A held view is saved attributed, with its uncertainty

- **WHEN** a task ends with a view that the evidence does not settle, held by the user or by the agent
- **THEN** the agent saves it at the stepping stone, attributed to its holder
- **AND** the saved text states its uncertainty and does not present it as an established fact

#### Scenario: A question the work leaves open is saved as an open question

- **WHEN** a task ends with a question that the work raised and did not answer
- **THEN** the agent saves the question as an open question
- **AND** it does not drop the question because it is unresolved

#### Scenario: Values set in a working file are saved as the values themselves

- **WHEN** a task settles concrete values, such as a time, a price, a term or a contact, and records them in a working file
- **THEN** the saved material states each value in full
- **AND** it does not save only a pointer to the working file

#### Scenario: A casual tentative personal claim stays quiet

- **WHEN** a person says in passing that they might go for a walk in a few minutes, and nothing later needs it
- **THEN** the agent saves no held view and performs no durable write for that statement
- **AND** thinking aloud about the task also stays unwritten

#### Scenario: A person's unsure report is saved as unsure

- **WHEN** a person says they think something happened but are not sure, and later work could use the report
- **THEN** the agent saves the report attributed to that person, and states the doubt in the saved text
- **AND** it does not save the report as a fact, as an event or as a baseline

#### Scenario: A claim is saved no stronger than its source

- **WHEN** a source says that one client asked for a feature, and a person guesses that the total is about forty
- **THEN** the saved text names one client and does not say that clients ask for the feature
- **AND** the saved text gives the total as a guess that it attributes to the person, not as a count

#### Scenario: A question the work leaves open about an event is saved

- **WHEN** the work leaves open whether something happened at all
- **THEN** the agent saves that as an open question
- **AND** it does not write the event as having happened

#### Scenario: A session that ends on a held view saves it

- **WHEN** a session ends with a view that someone holds and nothing was decided
- **THEN** the agent saves the view at that point, attributed to its holder, with its uncertainty

#### Scenario: Unwritten material leaves no trace in a write

- **WHEN** a trivial one-off or thinking aloud about the task stays unwritten
- **THEN** no write mentions it
- **AND** no write records that it was left out
