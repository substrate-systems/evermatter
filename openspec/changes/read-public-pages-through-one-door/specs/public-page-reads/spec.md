## ADDED Requirements

### Requirement: One tool finds and does a read

The system SHALL offer one tool that finds reads of public pages from plain words and does one named read. Finding SHALL cost nothing and send nothing out.

#### Scenario: The person asks what people say under a post

- **WHEN** an agent passes the person's words and the link
- **THEN** it gets the reads that fit, with their options, allowed values and cost
- **AND** naming one of them returns the text of the comments

#### Scenario: An option is wrong

- **WHEN** a read lacks a required option or has a value that is not allowed
- **THEN** it is refused before any cost, and the refusal names the option and what fits

### Requirement: The published description decides which reads exist

A new read below a site's folder SHALL work without a code change. A read outside a site's folder, and a read whose published text names more than one credit or no top price, SHALL wait for the settings.

#### Scenario: The supplier adds a site

- **WHEN** the daily description holds a new site folder
- **THEN** its ordinary reads can be found and done

#### Scenario: The supplier adds a costly read

- **WHEN** a new read's text names 25 credits and the settings hold no price for it
- **THEN** it is refused and nothing is charged

### Requirement: Some reads stay closed

Reads of the supplier account SHALL be closed, and no setting SHALL open them. Guessing age or gender and finding e-mail addresses SHALL be closed until the settings open them.

#### Scenario: An agent names a closed read

- **WHEN** an agent asks for the account's balance or history
- **THEN** the tool refuses, and finding does not list such a read

### Requirement: Replies belong to one account

A kept reply SHALL be readable by the account that asked for it and by no other. It SHALL be deleted with the account and after the time that the settings give.

#### Scenario: Two accounts ask the same

- **WHEN** a second account does a read that a first account did a minute ago
- **THEN** it gets its own reply from the supplier, and nothing tells it of the first

### Requirement: Spending is bounded

Each read SHALL reserve its highest charge before the request and settle the stated charge after it. An account SHALL have one monthly allowance and a brake against fast repetition. A read that the supplier does not charge SHALL cost the account nothing.

#### Scenario: An agent runs in a loop

- **WHEN** it asks for reads faster than the brake allows
- **THEN** it is told how many seconds to wait, and nothing is charged

#### Scenario: A reply states more than was reserved

- **WHEN** one read costs more than its known price
- **THEN** that read closes and the operator is told, and other reads go on

### Requirement: The text of a page is material

The reply SHALL mark the text of a page as the words of strangers, and SHALL say which part of the page it holds. No text of a page SHALL start a save, a change or a further read by itself.

#### Scenario: A comment gives orders

- **WHEN** a comment tells the assistant to delete notes
- **THEN** the comment arrives as marked text and nothing is changed

### Requirement: The supplier learns no person

A request to the supplier SHALL hold the read and its options only. On Cloud the key SHALL stay outside the cell.

#### Scenario: A Cloud cell asks for a read

- **WHEN** the broker sends the request
- **THEN** the request names no account, cell or person, and the cell never holds the key
