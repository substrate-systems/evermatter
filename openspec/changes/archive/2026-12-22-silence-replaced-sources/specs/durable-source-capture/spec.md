## ADDED Requirements

### Requirement: A replaced Source speaks in no reply

A Source that has a correction receipt SHALL supply no word, title or path to a reply, for any caller, the owner included, outside the exact looks named below. Its current successor SHALL answer instead, on its own words.
This covers every read operation: search, related pages, suggestions, graph reads, briefs, review lists, audit findings, and recall's map, leads and recent work.
The rule SHALL apply before a result limit, so a limit never drops the successor.

#### Scenario: A person asks about the thing that was left out

- **WHEN** a Source was replaced by one that leaves a fact out, and a caller searches for that fact or for the Source's subject
- **THEN** no reply names or quotes the replaced page
- **AND** a search for the subject returns the successor, also with a limit of one result

#### Scenario: Recall meets a replaced recap

- **WHEN** a conversation recap was replaced and recall is asked about its subject
- **THEN** neither the map, the leads nor the recent work names the replaced recap or its summary

#### Scenario: The caller may read only the replaced page

- **WHEN** a caller may read a replaced Source but not its successor
- **THEN** a search returns neither page
- **AND** a read of the replaced page is refused, and the refusal holds no word of either page

### Requirement: The receipt alone decides that a Source is replaced

The existence of a correction receipt, named after the memory id of the Source it replaces, SHALL decide. A receipt whose content cannot be read SHALL still silence its Source.
The replaced Source, its original and the receipt SHALL stay byte-identical. An exact unit read or a read with `follow_corrections=false` SHALL still return the replaced page.
A replaced Source SHALL count as no live Source for payload or URL reuse.

#### Scenario: A receipt is damaged

- **WHEN** a receipt's file is empty or is not valid JSON
- **THEN** no reply names or quotes the Source that its file name identifies

#### Scenario: The same text is saved again

- **WHEN** a caller saves text that only a replaced Source holds
- **THEN** the save writes a new Source and reports no reuse

### Requirement: A reader leaves replaced Sources out unless it says otherwise

A shared walk or view of the stored pages SHALL leave replaced Sources out by itself. Code that writes, indexes, moves or checks every stored page SHALL opt out by name.
While no index can say which page holds a replaced Source's id, a reply SHALL judge each page by the id that the page itself states.

#### Scenario: No index can place the replaced Source

- **WHEN** the id index and the reference records are both behind
- **THEN** no reply names or quotes the replaced Source

#### Scenario: A read operation is added

- **WHEN** the registry publishes a read operation whose reply names a replaced Source, and the specification does not except it
- **THEN** the test of every read operation fails

### Requirement: The replaced file stays visible to an exact look

Until its content is removed for good, a replaced Source SHALL still show in these places: a read of the exact old version, the folder overview, the file list, the generated index, the log, a vault export, and a status or preview that lists stored files.
A reply that repeats an argument of the caller, or the link text that another page stores, MAY hold the replaced page's path.

#### Scenario: A person lists the folder

- **WHEN** a caller lists the folder that holds a replaced Source
- **THEN** the list holds the file name of the replaced Source

### Requirement: The audit reports a correction that nothing answers

The audit SHALL report each correction receipt that cannot be read, and each whose replacement page is gone. The finding SHALL name the receipt and SHALL NOT name the replaced page. The finding SHALL change no other reply.

#### Scenario: The replacement is gone

- **WHEN** the page that replaced a Source no longer exists
- **THEN** the audit names the receipt, and no reply names or quotes the replaced Source

### Requirement: A link to a replaced Source shows no title

A page that links to a replaced Source SHALL keep its own stored text, and a reply SHALL NOT show the replaced Source's title for that link.

#### Scenario: Another page links to the replaced Source

- **WHEN** a caller reads a page whose body links to a replaced Source
- **THEN** the body shows the link as the page stores it, without the replaced Source's title
- **AND** a topic brief of that page serves the line without the link and does not list the Source

### Requirement: A correction leaves every other answer unchanged

A correction receipt SHALL NOT make a caller a restricted caller.
A reply to a question that the replaced Source has no part in SHALL equal the reply of the same vault without the receipt, its use of the result cache included.
In a running service, deciding which Sources are replaced SHALL cost one file-status read in a vault without receipts, and otherwise work that follows the number of receipts, never the number of pages or results.

#### Scenario: An owner asks about something else

- **WHEN** a vault holds one receipt and its owner asks a question about other pages
- **THEN** the reply equals the reply of that vault without the receipt
- **AND** the same question asked twice is answered from the result cache the second time

### Requirement: The replacement of a recap is that conversation's recap

A correction whose predecessor is a conversation recap SHALL file its successor as a recap of the same conversation, whatever kind, domain or file name the call gave, and SHALL say so in a warning when the call gave one.
The next recap of that conversation SHALL go to the successor and SHALL leave the replaced recap unchanged.
A correction that hands over a file, or that asks for raw protection, SHALL keep the kind that the call gave.

#### Scenario: A person has part of a recap forgotten

- **WHEN** a caller replaces a conversation recap with text that leaves a part out
- **THEN** the successor is filed beside the recap it replaces, under the same conversation
- **AND** the conversation stays in recall's recent work

#### Scenario: The conversation goes on

- **WHEN** the conversation records another recap after the correction
- **THEN** the successor holds it, and the replaced recap is byte-identical to before

## REMOVED Requirements

### Requirement: Search marks a corrected Source

**Reason**: A replaced Source is no longer a search result, so there is nothing to mark. Listing it kept what a person had asked to forget in every search.

**Migration**: Search returns the successor itself. A caller that needs the replaced page reads it with `follow_corrections=false`.
