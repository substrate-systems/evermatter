## MODIFIED Requirements

### Requirement: A save-bound call issues one ticket bound to the save

An `upload` reply SHALL issue one single-use ticket with no declared size, bound to the call's validated save arguments and the issuing session. The one-request send route SHALL accept it, and so SHALL the resumable session route; it SHALL spend once across both. It SHALL count against the per-login live-ticket limit. Its reply SHALL carry `send` with the `url` and the ticket as values and SHALL carry no line, command or script text.

#### Scenario: One call and one run

- **WHEN** an agent calls `save_source` with `upload` and runs the packaged block once with the reply's `send` values and the file's name
- **THEN** the block prints the save's body, which carries the outcome
- **AND** the agent makes no second call

#### Scenario: The ticket spends once across both routes

- **WHEN** a save-bound ticket has been spent on one route
- **THEN** a send or a session that presents it on either route is refused

#### Scenario: The reply holds values only

- **WHEN** an agent calls `save_source` with `upload`
- **THEN** the reply's `send` holds `url` and `ticket`, and no field holds a command

### Requirement: An upload call's reply leads with one plain sentence

The reply to an `upload` call SHALL lead with the outcome sentence "The file is not kept yet." The `send` values SHALL sit in their own field. The ticket, the `status` read and other details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The call's reply stays plain

- **WHEN** an `upload` call issues its reply
- **THEN** its leading sentence is "The file is not kept yet."
- **AND** the `send` values sit in their own field

### Requirement: An arrival save of a file already saved names the earlier page

When an arrival save finds the file's exact bytes kept by an earlier save, the send SHALL answer 201 "Already saved as <title>; this save's title and details were not added.", naming the earlier page by its own title. Its diagnostics SHALL name that page and ref with `state: already_stored`, and `uploads.status` SHALL read `saved` with that receipt. A withheld or unreadable reply SHALL take that page from the save's own stored result, never from a lookup by the file's bytes.

#### Scenario: A second save of the same file

- **WHEN** a second `save_source` sends bytes that an earlier Source keeps
- **THEN** the block prints the answer's body, whose `outcome` names the earlier page, and exits 0
- **AND** no page carries the second save's title

#### Scenario: Its reply is withheld

- **WHEN** that save's reply is withheld or cannot be read
- **THEN** the send answers the same with 201, and `uploads.status` reads `saved` naming the earlier page, never `held` or `failed`
