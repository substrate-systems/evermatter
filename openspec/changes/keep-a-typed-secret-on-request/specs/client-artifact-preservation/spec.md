## RENAMED Requirements

- FROM: `### Requirement: Kept text never holds a card number`
- TO: `### Requirement: Kept text holds a card number only on request`
- FROM: `### Requirement: Kept text never holds a labelled credential`
- TO: `### Requirement: Kept text holds a labelled credential only on request`

## ADDED Requirements

### Requirement: A keep-secret save is one defined kind of call

A keep-secret save SHALL be a `save_source` call with `keep_secret: true`, or a correction of a marked page that does not send `keep_secret: false`. No other call SHALL be one. Every rule on what is cut, refused or marked SHALL use this definition.

#### Scenario: A correction leaves the option out

- **WHEN** an agent corrects a marked page and leaves the option out
- **THEN** the call is a keep-secret save

### Requirement: A typed secret is kept whole when the person asked

`save_source` SHALL take `keep_secret` in `options` for its typed `content`. A keep-secret save SHALL store that text whole, except an authorization-session bearer, and mark the page with `kept_on_request: true`. The reply SHALL name the kinds that it kept, who can read them, and that no assistant can remove the page. Every other field of the call SHALL be cut as before.

#### Scenario: A card number is kept on request

- **WHEN** a person asks to keep a typed card number and the agent saves it with `keep_secret`
- **THEN** the page holds the whole number, and the reply names one card number and who can read it

#### Scenario: The agent tries another tool

- **WHEN** an agent sends the option to another save, or a save cuts a value out of typed text
- **THEN** the reply names `save_source` with the option as the call that keeps it
- **AND** a call that was refused for the option keeps no copy of the text

#### Scenario: The secret stands in the title too

- **WHEN** the same call carries the number in its title or its reason
- **THEN** it is cut there

#### Scenario: The option is absent

- **WHEN** the same text is saved without the option
- **THEN** the number is cut, and the warning says so

#### Scenario: A digest-bound text with the option

- **WHEN** a caller saves Source text that holds a secret, with its digest and the option
- **THEN** the stored bytes match the digest

#### Scenario: A digest-bound text holds a sign-in token of Evermatter

- **WHEN** such a text holds an authorization-session bearer
- **THEN** the save is refused, also with the option

### Requirement: No other text brings the mark along

A Markdown file whose front matter sets `kept_on_request` SHALL be refused as Evidence, typed or uploaded. The refusal SHALL name the line, and nothing SHALL be stored. A saved text or a title that quotes the line of the mark SHALL mark no page.

#### Scenario: An article quotes the line

- **WHEN** a save without the option, also a correction, stores a text or a title that holds the line that the server writes
- **THEN** the page is an ordinary one: a search finds it, and every read filters it as before

#### Scenario: Evidence text sets the mark

- **WHEN** an agent saves Evidence named `a.md` whose text starts with front matter that sets the mark
- **THEN** the save is refused, and the refusal names `save_source` with the option

### Requirement: Only the owner's read of the page shows a kept secret

Every command except `read_page` SHALL show a marked page by its title and reference, and no text from it. A `read_page` by a restricted caller SHALL do the same. A page that a keep-secret save makes SHALL hold a random value that no reply shows, and no digest of its text, so that no hash tells its text. No reply SHALL show a digest that was made from the page without that value.

#### Scenario: A search finds the page

- **WHEN** a search or a recall returns a page with a kept card number, a short password or a login code
- **THEN** the result leads to the page and holds no text from it

#### Scenario: Another command takes text from pages

- **WHEN** a fetch or a proposal for a compilation covers the page
- **THEN** the reply names the page and holds no text from it

#### Scenario: A caller with restricted access reads the page

- **WHEN** a restricted caller may read the page
- **THEN** the reply holds the title and the reference, and no body

#### Scenario: A reply carries the hash of the page

- **WHEN** a graph or a review reply gives the hash of a kept page that holds a code of four digits
- **THEN** a reader who tries every code finds no match

### Requirement: A file corrects no marked page

A correction of a marked page that sends a file SHALL be refused unless it sends `keep_secret: false`, because a file cannot keep the mark.

#### Scenario: A file corrects a marked page

- **WHEN** a correction of a marked page sends a file and leaves `keep_secret` out
- **THEN** the call is refused, nothing is stored, and the refusal names both ways on: the text as `content`, or `keep_secret: false`

### Requirement: An import takes no marked page

An import of records SHALL refuse a marked page as its file, in a preview and in a start, from every client. The refusal SHALL say why and show no text of the page.

#### Scenario: A kept table is previewed

- **WHEN** an app asks for a preview of an import and names a marked page that holds a table
- **THEN** the call is refused, and the refusal holds no cell of the table

#### Scenario: The front matter of a kept table cannot be read

- **WHEN** the named page holds the mark in front matter that is damaged, very long or in another encoding
- **THEN** the call is refused as for any marked page

### Requirement: The mark stays with the text

A correction of a marked page SHALL carry the mark to its successor and keep the new text whole. A save with the option SHALL make a page of its own, also when the same text is stored already.

#### Scenario: A marked page is corrected

- **WHEN** an agent corrects the title of a marked page that holds a login code, sends its text again, and leaves the option out
- **THEN** the successor holds the text whole and carries the mark, and a search shows its title only

#### Scenario: The text is stored already

- **WHEN** the same text is stored without the mark and the person now asks to keep it
- **THEN** a marked page is made, and the stored page stays as it was

### Requirement: Damage to the page file does not open the text

Each line of a marked page's front matter that sets the mark SHALL count, in any spelling of YAML. It SHALL count also when the front matter cannot be read, or is no longer recognised as front matter. Rows that an older release made of a page whose stored front matter holds the mark SHALL be derived again before those of other pages.

#### Scenario: A person damages the page by hand

- **WHEN** a marked page gets a line above its front matter, loses a dash of the fence, or gets a second value for the mark
- **THEN** every reader but the owner's read still shows its title alone

#### Scenario: An upgrade after an older release

- **WHEN** an older release has derived a marked page and this release then opens the memory
- **THEN** the first batch of the pass derives that page, and no link, embed or search shows its text afterwards

### Requirement: The owner can drop the mark

With `keep_secret: false` a correction of a marked page SHALL cut the known shapes and leave the mark out. The reply SHALL say that a short password or a login code is not cut, and that the earlier page keeps the whole text. A file sent with that value SHALL be stored as it came, and the reply SHALL say that any password, code or card number is still in it.

#### Scenario: The owner drops the mark

- **WHEN** a correction sends `keep_secret: false`
- **THEN** the new page has them cut and carries no mark, and the reply says what the server does not know and that the earlier page keeps the text

#### Scenario: A file takes the place of the text

- **WHEN** a correction of a marked page sends a file and `keep_secret: false`
- **THEN** the reply says that the file is stored as it came with any card number in it, and does not say that anything was cut

### Requirement: ChatGPT keeps and reads no typed secret

A keep-secret save from a client that names itself as ChatGPT SHALL be refused before it can wait in a queue, also when it is a correction. The refusal SHALL say that OpenAI does not allow it and that another app can keep it, and nothing SHALL be stored. A read of a marked page by such a client SHALL hold the title and no body. The same SHALL hold on Evermatter Cloud for each app that gets the tool list for OpenAI's directory, except that Codex reads the text.

#### Scenario: The option arrives from ChatGPT

- **WHEN** such a client sends the option, or corrects a marked page
- **THEN** the call is refused with that reason, and no page and no waiting save exists

#### Scenario: Codex on the list for OpenAI's directory

- **WHEN** Codex on Evermatter Cloud sends the option, or corrects a marked page
- **THEN** the call is refused, nothing of it is kept, and no reply offers the option

## MODIFIED Requirements

### Requirement: Kept text holds a card number only on request

Except in the typed text of a keep-secret save, these captures SHALL remove each payment card number before the text is hashed or written: Evidence text, captions, transcriptions, Source text and observation text. A card number has 14 to 19 digits, unbroken or in a grouping that card schemes print. Its issuer prefix and length belong to a card scheme, and its Luhn check digit holds. The kept text SHALL show where the number was, keeping its last four digits.

#### Scenario: A card number in a text original is removed

- **WHEN** an agent saves a text original and a caption that each contain a card number
- **THEN** neither the stored text nor the page holds the number
- **AND** the result's warnings say a card number was removed

#### Scenario: Punctuation after the number does not hide it

- **WHEN** a kept text ends a sentence with a card number followed by a full stop
- **THEN** the number is removed

#### Scenario: Identifiers are kept

- **WHEN** a kept text contains an IMEI, an EAN-13 barcode, a grouped order number and a SHA-256 digest
- **THEN** all are stored unchanged

### Requirement: Digest-bound Source text with a secret is refused

Source text sent with `expected_sha256` promises those exact bytes. When it holds a card number or a credential and the call is no keep-secret save, the capture SHALL refuse with a code that names the secret, and SHALL NOT store altered bytes.

#### Scenario: A digest-bound Source text holds a card number

- **WHEN** a caller saves Source text holding a card number, with the digest of that text
- **THEN** the capture is refused, the refusal names the card number or credential, and nothing is stored

### Requirement: Kept text holds a labelled credential only on request

Except in the typed text of a keep-secret save, the same captures SHALL remove each credential shape that the egress scrubber names explicitly, without the scrubber's high-entropy heuristic. The result SHALL carry a warning that names the field and what was removed. A short human password, PIN or security code has no such shape and stays the agent's judgement.

#### Scenario: A labelled key in a caption is removed

- **WHEN** a caption contains a labelled API key
- **THEN** the page holds a removal marker in its place, and the result's warnings say so
