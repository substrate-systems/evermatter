## ADDED Requirements

### Requirement: Search preview trims preserve matching words

For an unrestricted owner, a search preview SHALL serve a link trim only when it preserves every literal and stem match in the plain window, contains a Unicode letter or number, and leaves no half of a recognised link. Otherwise it SHALL serve the plain preview byte for byte. Python and the read engine SHALL use the same rule.

#### Scenario: A link target supplies a second match

- **WHEN** a plain preview contains two query matches and trimming a cut link target removes one
- **THEN** the preview returns the original plain bytes

#### Scenario: A trim leaves only punctuation or marks

- **WHEN** removing a cut link would leave no letter or number
- **THEN** the preview returns the original plain bytes

#### Scenario: A readable trim preserves the matches

- **WHEN** trimming leaves readable text with every match and leaves no recognised link in pieces
- **THEN** the preview serves the trim

#### Scenario: A row preview folds whitespace

- **WHEN** a preview of dataset rows or of a transcript passage folds a gap across lines
- **THEN** links are read in the text before the fold, with its line breaks

#### Scenario: A compact preview cuts a finished excerpt

- **WHEN** the compact cut falls inside a recognised link of the excerpt that full detail releases
- **THEN** links are read in that excerpt as it arrives, which a search has usually folded already
- **AND** the compact preview follows the same rule as every other preview

#### Scenario: The engine cannot weigh a trim

- **WHEN** the read engine meets a trim whose window holds words of a script that it does not read
- **THEN** the engine serves no preview of that page and the worker answers the search

### Requirement: A recognised link closes in one paragraph outside code

A recognised link SHALL be a wikilink or embed (`[[target]]`, `[[target|label]]`, `![[target]]`) or a Markdown link or image (`[label](target)`, `![label](target)`) that closes in the paragraph where it opens and stands outside inline and fenced code. Anything else SHALL be text, and a cut in it SHALL stay as it is: a link that never closes, a link in code, a reference-style link and a bare address.

#### Scenario: A cut falls inside a bare address

- **WHEN** the edge of a preview falls inside an address that no brackets enclose, in prose, in a table or in writing without spaces
- **THEN** the preview returns the original plain bytes

#### Scenario: An address is the target of a Markdown link

- **WHEN** the edge of a preview falls inside the target of `[label](https://a.example/page)`
- **THEN** the trim leaves the half target out and keeps the label

#### Scenario: A link stands in code

- **WHEN** the edge of a preview falls inside link syntax in inline code or in a fenced block
- **THEN** the preview returns the original plain bytes

### Requirement: A restricted caller's preview keeps the plain cut

A search preview SHALL be trimmed only for the vault's owner whom no connector boundary limits. For a guest, an owner whom a connector boundary limits, any caller while that boundary cannot be read, and a caller that no surface bound, every preview SHALL be the plain cut byte for byte, which the release gate reads. The read engine SHALL trim only for a caller that it admitted as that owner.

#### Scenario: A guest searches a page with a cut link

- **WHEN** the edge of a guest's preview falls inside a recognised link
- **THEN** the preview is the plain cut, and the release gate marks a withheld link in it as before

#### Scenario: A connector limits the owner

- **WHEN** the owner searches through a connector whose boundary limits what it reads, or whose boundary cannot be read
- **THEN** every preview is the plain cut

#### Scenario: The engine did not admit the caller

- **WHEN** the read engine makes a preview for a query whose caller it did not admit as the unrestricted owner
- **THEN** every lane returns the plain cut
