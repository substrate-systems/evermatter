## ADDED Requirements

### Requirement: One tool finds and does a read

The system SHALL offer one tool that finds reads of public pages from plain words and does one named read. Finding SHALL cost nothing and send nothing out.

#### Scenario: The person asks what people say under a post

- **WHEN** an agent passes the person's words and the link
- **THEN** it gets the reads that fit, with their options, allowed values and cost
- **AND** naming one of them returns the text of the comments

#### Scenario: An option is wrong

- **WHEN** a read lacks an option that the file marks as required, or has a value that is not allowed
- **THEN** it is refused before any cost, and the refusal names the option and what fits

#### Scenario: A save could keep only the link

- **WHEN** an agent saved a shared link by the person's setting, the site's text could not be read, and an open read of this tool covers the site
- **THEN** the reply of the save names this tool, beside the advice that it gives today

#### Scenario: The supplier cannot read the site either

- **WHEN** the saved link leads to a news site that no open read covers
- **THEN** the reply does not name this tool

#### Scenario: The server cannot read public pages

- **WHEN** a personal server has no supplier key
- **THEN** the tool is not listed, and no reply names it

### Requirement: A reviewed file decides which reads are open

A read or option SHALL be open only when the packaged file says so. A new read and a changed price SHALL stay closed until a review has opened them. A read that costs more than one credit SHALL be closed. An option that costs more or has no upper limit SHALL be closed, while its read stays open.

#### Scenario: The supplier adds a site

- **WHEN** a release holds a reviewed entry for the new site
- **THEN** its reads can be found and done without a change to code

#### Scenario: The supplier adds a read of the paying account

- **WHEN** the script finds a read that nobody has reviewed
- **THEN** the read is closed, wherever its path lies

### Requirement: Some reads stay closed

Reads of the supplier account SHALL be closed, and no setting SHALL open them. Guessing age or gender and finding e-mail addresses SHALL be closed until the privacy page describes them.

#### Scenario: An agent names a closed read

- **WHEN** an agent asks for the account's balance or history
- **THEN** the tool refuses, and finding does not list such a read

### Requirement: A reply is complete, in order and bounded

A reply SHALL come in parts of a bounded size, in the order of the site, and SHALL say when it was read. Every text, public link and value for a further read that the supplier returned SHALL be in the list view or in the free view of one item, except the supplier's own fields about the request and the account, empty values, media and signed addresses, player data and second copies of a text. The reply SHALL end with the exact next call for the next part or page.

#### Scenario: A text is cut in the list

- **WHEN** the list view shows only the start of a long text
- **THEN** the cut is marked, and the item says how to get all of it

#### Scenario: The page has more comments

- **WHEN** the agent makes the next call that the reply names
- **THEN** it gets the next page, on Cloud and on a personal server alike
- **AND** the reply had said that the next page counts as a read, and that a further part does not

#### Scenario: The items of a list are large

- **WHEN** a search returns 30 posts with hundreds of fields each
- **THEN** the first part shows at least five posts with their text, author, date and link
- **AND** the view of one item returns all of its fields at no cost

#### Scenario: One sentence in a long transcript

- **WHEN** a call names a read and words, and the transcript fills many parts
- **THEN** the reply holds the passages with those words, each with its time, and says how many hold all of the words
- **AND** it costs nothing while the reply is kept

#### Scenario: The words do not stand in the reply

- **WHEN** no passage of the reply holds any of the words
- **THEN** the reply names the words, advises another spelling, and does not say that the page or the speaker never said it

#### Scenario: A read needs a value from an earlier reply

- **WHEN** replies to a comment need a token that came with the comment under another name
- **THEN** the reply holds a handle for it under the name of the option, and a call with the handle works while the reply is kept

### Requirement: Replies stay with the person

A reply SHALL be kept only in the person's own cell or server, for the time that the settings give, and in no backup. The broker SHALL keep no reply and no record of what was read.

#### Scenario: Two accounts ask the same

- **WHEN** a second account does a read that a first account did a minute ago
- **THEN** it gets its own reply from the supplier, and nothing tells it of the first

### Requirement: Spending is bounded

Each read SHALL reserve its charge before the request and settle the stated charge after it. An account SHALL have one monthly allowance and a brake against fast repetition, on a personal server too. A read that the supplier does not charge SHALL cost the account nothing.

#### Scenario: An agent runs in a loop

- **WHEN** it asks for reads faster than the brake allows
- **THEN** it is told how many seconds to wait, and nothing is charged

#### Scenario: A reply states more than was reserved

- **WHEN** one read costs more than its known price
- **THEN** that read closes and the operator is told, and other reads go on

#### Scenario: The operator buys credits

- **WHEN** the supplier reports a higher balance
- **THEN** paused reads go on without a step on the server

### Requirement: A person sees the own allowance, never the supplier account

Outside the words of the page itself, no reply, error, finding view, option text or tool description SHALL name the supplier, its hosts, the key or the balance of the supplier account. The reply of a read SHALL say how many reads of the monthly allowance the account has used. A refusal by the supplier SHALL be told in the system's own words.

#### Scenario: A person has used part of the allowance

- **WHEN** a read succeeds
- **THEN** the reply says how many of the month's reads the account has used, and nothing about credits or the supplier account

#### Scenario: A comment mentions the supplier

- **WHEN** a person wrote the supplier's name in a comment
- **THEN** the comment is shown as written

#### Scenario: The supplier refuses a read

- **WHEN** the supplier answers with an error that holds its name, its address or its balance
- **THEN** the reply says in the system's words what failed and holds none of the three
- **AND** it names an option to change only where an open option can fix the failure, and names a closed option as closed

#### Scenario: The balance reaches the floor

- **WHEN** reads on Cloud pause because the prepaid balance is low
- **THEN** the person is told that reading public pages is paused, and the balance is told to the operator only

#### Scenario: An agent reads the tool description

- **WHEN** an agent looks at the tool
- **THEN** the description says that a read goes through an outside service that the privacy page names

#### Scenario: Only the owner of a personal server can repair the access

- **WHEN** that owner has set no key, the supplier refuses the key, or its credits are used up
- **THEN** the message says which of the three it is, may name the setting that holds the key, and does not advise to try again later

#### Scenario: The supplier refuses the key on Cloud

- **WHEN** the supplier refuses the key or the account
- **THEN** the person is told that reading public pages is paused, and the operator is told the cause

### Requirement: The text of a page is material

The reply SHALL mark the text of a page as the words of strangers. No text of a page SHALL start a save, a change or a further read by itself.

#### Scenario: A comment gives orders

- **WHEN** a comment tells the assistant to delete notes
- **THEN** the comment arrives as marked text and nothing is changed

### Requirement: The supplier is not told who asks

A request to the supplier SHALL hold the read and its options only, and no account, cell or name of the person who asks. On Cloud the key SHALL stay outside the cell.

#### Scenario: A Cloud cell asks for a read

- **WHEN** the broker sends the request
- **THEN** the request names no account, cell or asker, and the cell never holds the key
