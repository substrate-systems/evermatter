## ADDED Requirements

### Requirement: Search preview trims preserve matching words

For an unrestricted owner, a preview of a page, a chunk or a dataset's rows and the compact cut SHALL serve a link trim only when each query word, quoted phrase and stem that the plain window holds still stands in it, contains a Unicode letter or number, and leaves no half of a recognised link. Otherwise it SHALL serve the plain preview byte for byte. Python and the read engine SHALL use the same rule.

#### Scenario: Only a cut link target holds a word of the query

- **WHEN** trimming a cut link target would remove the only place of the preview where a query word stands
- **THEN** the preview returns the original plain bytes

#### Scenario: A cut link repeats a word of the query

- **WHEN** a cut link holds a query word that also stands elsewhere in the preview, or, in a script with spaces between words, holds a word of up to three characters only inside another word
- **AND** the trim removes no other word, phrase or stem of the query from the preview, and restoring the first match brings no punctuation back
- **THEN** the preview serves the trim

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
- **AND** a paragraph break or a fenced block that the fold removed is not seen, so a link there can be trimmed
- **AND** the compact preview otherwise follows the same rule as every other preview

#### Scenario: The engine cannot weigh a trim

- **WHEN** the read engine meets a trim whose window holds words of a script that it does not read
- **THEN** the engine serves no preview of that page and the worker answers the search

#### Scenario: A lane offers no trim

- **WHEN** the excerpt is a semantic unit's, or the search is served from an authorization projection
- **THEN** the cut that makes the excerpt is the plain cut for every caller

### Requirement: A recognised link closes in one paragraph outside code

A recognised link SHALL be a wikilink or embed (`[[target]]`, `[[target|label]]`, `![[target]]`) or a Markdown link or image (`[label](target)`, `![label](target)`) that closes in the paragraph where it opens, within 2,048 characters of the cut, outside inline and fenced code. The target of a Markdown link SHALL stand on one line with at most one level of its own parentheses. Anything else SHALL be text, and a cut in it SHALL stay as it is.

#### Scenario: A cut falls inside a bare address

- **WHEN** the edge of a preview falls inside an address that no brackets enclose, in prose, in a table or in writing without spaces
- **THEN** the preview returns the original plain bytes

#### Scenario: An address is the target of a Markdown link

- **WHEN** the edge of a preview falls inside the target of `[label](https://a.example/page)`
- **THEN** the trim leaves the half target out and keeps the label

#### Scenario: A link stands in code

- **WHEN** the edge of a preview falls inside link syntax in inline code, or in a fenced block whose lines the lane still has
- **THEN** the preview returns the original plain bytes

#### Scenario: A link never closes

- **WHEN** the edge of a preview falls behind a `[[` or a `[` that never closes in its paragraph, and inside no recognised link
- **THEN** the preview returns the original plain bytes

### Requirement: A reply that shows links by title keeps a trimmed preview

A search reply that shows links by title SHALL remove an open `[[` and the text after it from an excerpt only for a caller whose previews keep the plain cut. Where the search offers the unrestricted owner a trim, it SHALL show the preview's text as it is, apart from the titles.

#### Scenario: A match stands behind an open link

- **WHEN** the owner's preview holds a matching word behind a `[[` that does not close in the preview
- **THEN** the reply shows that word

#### Scenario: A guest reads the same page

- **WHEN** a guest's preview ends inside a wikilink
- **THEN** the reply removes the half link as before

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
