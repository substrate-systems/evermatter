## ADDED Requirements

### Requirement: A long message is read by meaning in a fixed number of pieces

Recall SHALL read a message that fits one reading once, whole, as it is written. It SHALL read a longer message in pieces. The number of readings SHALL have a fixed upper bound that does not depend on the length of the message, and each piece SHALL be encoded at most once in a request. The client's `conversation.focus`, when present beside a long message, SHALL count as one of the readings.

The pieces SHALL be read in this order: the end of the message, its start, then backwards from the end. A cut SHALL fall at a sentence end or a line break when the piece holds one. The cut SHALL use no vocabulary.

Each piece SHALL keep its own best finds. Recall SHALL take one find of each piece in turn, those of the last piece first. It SHALL NOT rank the finds by the best score over all pieces.

#### Scenario: The question comes after a pasted log

- **WHEN** a message holds a long error log and then the question "Where do I take the pressure meter?", which shares no word with the page that answers it
- **THEN** the page that is near the question by meaning is among the leads
- **AND** pages that are nearer to the log do not take its place

#### Scenario: A very long message

- **WHEN** a message is a hundred times longer than one reading
- **THEN** recall makes no more readings than the fixed bound

#### Scenario: A short message

- **WHEN** a message fits one reading
- **THEN** recall reads it whole, as often as it did before, with or without a `focus`

### Requirement: The end of a long message keeps its place among the words

The word search SHALL search the whole message. When a message that is read in pieces has more distinct words than the word search can ask for, one place in six SHALL be kept for the rarest words of its last piece. Every other place SHALL go to the rarest words of the message, wherever they stand. A name that the last piece states SHALL have a place among the named pages, and SHALL come before the names that only the text above it states.

#### Scenario: Rarer words above the question

- **WHEN** a pasted log holds more rare words than the word search can ask for, and the question below it uses ordinary words
- **THEN** two words of the question are among those asked for, which is what a page must share to be found by its words

#### Scenario: A page named in the middle

- **WHEN** a long message of ordinary words names a page in its middle by two rare words
- **THEN** both words are among those asked for, and the page leads the word search

### Requirement: A reply says when part of a message was not read by meaning

When recall read only part of a message by meaning, because the message is longer than the readings cover or because the encoder or the time ran out between two pieces, the reply SHALL state in `limits` that part of the message was matched by its words only. This sentence SHALL NOT take the place of another limit. On a server or for a caller where nothing is read by meaning, the reply SHALL NOT single out a part of the message.

#### Scenario: A message longer than the readings cover

- **WHEN** a message is longer than all readings together
- **THEN** `limits` states that part of it was matched by its words only, and how to ask about that part

#### Scenario: A message that the readings cover

- **WHEN** every piece of a long message was read
- **THEN** `limits` holds no such sentence
