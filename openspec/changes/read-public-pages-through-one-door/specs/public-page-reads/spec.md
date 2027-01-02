## ADDED Requirements

### Requirement: One tool finds and does a read

The system SHALL offer one tool that finds reads of public pages from plain words and does one named read. Finding SHALL cost nothing and send nothing out.

#### Scenario: The person asks what people say under a post

- **WHEN** an agent passes the person's words and the link
- **THEN** it gets the reads that fit, with their options, allowed values and cost
- **AND** naming one of them returns the text of the comments

#### Scenario: An option is wrong

- **WHEN** a required option is missing, or a supplied value is empty after normalization or outside its type or bounds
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

#### Scenario: The person asks what people write online, without a link

- **WHEN** a client shows an assistant only the opening instructions and the names of the tools
- **THEN** the instructions name this tool for posts, on the condition that it is listed
- **AND** memory and the search for videos stay before it

### Requirement: A reviewed file decides which reads are open

A read or option SHALL be open only when the packaged file says so. A new read and an entry whose original pricing inputs changed SHALL stay closed until review. A read that costs more than one credit SHALL be closed. An option that costs more or has no upper limit SHALL be closed, while its read stays open without it.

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

#### Scenario: A read needs a value from an earlier reply

- **WHEN** replies to a comment need a token that came with the comment under another name
- **THEN** the reply holds a handle for it under the name of the option, and a call with the handle works while the reply is kept
- **AND** no open option makes the supplier leave that value out

#### Scenario: An agent asks for a free view after the reply expires

- **WHEN** a call names an item or any part, including part 1, and its reply is gone
- **THEN** the system refuses without sending or counting a read

### Requirement: Words can be found in a reply

A call with a read and words SHALL search page values, numbers and links included, and show matching passages, rarest matches first. A passage SHALL keep its transcript or item and name the free view that contains its words. The reply SHALL count passages with all the words, name missing words and point to the whole kept reply. A search of a kept reply SHALL cost nothing.

#### Scenario: One sentence in a long transcript

- **WHEN** the transcript fills many parts and one passage holds all of the words
- **THEN** that passage comes first, with its time where the reply has one

#### Scenario: A whole question instead of words

- **WHEN** the words are a question with one rare word and many common ones
- **THEN** the passages with the rare word come first

#### Scenario: One word stands there and another does not

- **WHEN** a name stands nowhere in the reply as written and the other word does
- **THEN** the first sentences say that no passage holds all of the words, name the name as not found and advise another spelling

#### Scenario: The words stand outside the list

- **WHEN** the words stand in an article and the list of the reply holds the comments under it
- **THEN** the reply shows the sentences of the article around the words

#### Scenario: The word is a price that the reply shows

- **WHEN** an item shows a number or a link that holds the word
- **THEN** the item is among the passages, and a number outside the list is shown with the name of its field

#### Scenario: The words stand late in a long text

- **WHEN** the list view would cut the text of an item before the words
- **THEN** the passage shows the stretch around the words, and marks what is left out

#### Scenario: The words do not stand in the reply

- **WHEN** no passage of the reply holds any of the words
- **THEN** the reply names the words, advises another spelling, says whether the site has a further page, and does not say that nobody said it

### Requirement: Replies stay with the person

A reply SHALL be kept only in the person's own cell or server, for the time that the settings give, and in no backup that the system makes. The broker SHALL keep no reply and no record of what was read.

#### Scenario: A cell is backed up while it keeps a reply

- **WHEN** the cell's backup runs within hours of a read
- **THEN** the backup holds nothing of the reply

#### Scenario: Two accounts ask the same

- **WHEN** a second account does a read that a first account did a minute ago
- **THEN** it gets its own reply from the supplier, and nothing tells it of the first

#### Scenario: Requests for the same page overlap

- **WHEN** requests for the same normalized read in one vault overlap in one process
- **THEN** one request goes out and each caller gets its outcome, including a failure

### Requirement: Spending is bounded

Each read SHALL reserve its charge before the request and settle the stated charge after it. An account SHALL have one monthly allowance and a brake against fast repetition, on a personal server too. A read that the supplier does not charge SHALL cost the account nothing.

#### Scenario: An agent runs in a loop

- **WHEN** it asks for reads faster than the brake allows
- **THEN** it is told how many seconds to wait, and nothing is charged

#### Scenario: Some accounts use up their allowance

- **WHEN** many accounts have used all of their reads of the month, and the balance is above its floor
- **THEN** every other account goes on reading

#### Scenario: A reply states more than was reserved

- **WHEN** one read costs more than its known price
- **THEN** that read closes and the operator is told, and other reads go on
- **AND** on a personal server, which has no operator, the read opens again with the next UTC month

#### Scenario: The operator buys credits

- **WHEN** the supplier reports a higher balance
- **THEN** paused reads go on without a step on the server

### Requirement: A person sees the own allowance, never the supplier account

Outside the words of the page itself, no reply, error, finding view, option text or tool description SHALL name the supplier, its hosts, the key or the balance of the supplier account. The reply of a read SHALL say how many reads of the monthly allowance the account has used. A refusal by the supplier SHALL be told in the system's own words.

#### Scenario: A person has used part of the allowance

- **WHEN** a read succeeds
- **THEN** the reply says how many of the current UTC month's reads the account has used, even for a kept reply or a read that counted as zero

#### Scenario: The use cannot be checked

- **WHEN** a kept reply is shown while the count of the month cannot be asked for
- **THEN** the page is shown, and the reply says that the use of this month could not be checked and that no read was counted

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

### Requirement: A skill teaches how to answer from public pages

Evermatter SHALL ship a skill that says which kind of read answers which question, when to stop, and how to report the sample. The skill SHALL send every read through `read_public_page` and SHALL name no key, no address of the supplier and no list of reads. Where `read_public_page` is not served, the instructions and the Cloud plugins SHALL leave the skill out, and an installed copy SHALL say that this service cannot read such pages.

#### Scenario: A server without a key

- **WHEN** a personal server has no key for public pages, or the service is Evermatter Cloud before it reads them
- **THEN** its instructions do not name the skill, and no Cloud plugin holds it

#### Scenario: An installed skill without the tool

- **WHEN** a skills folder or the Claude Code plugin holds the skill, and the connected server does not list `read_public_page`
- **THEN** the assistant says that this service cannot read such pages, and uses its own web search

#### Scenario: A question about an account

- **WHEN** a person asks which posts of an account did unusually well
- **THEN** the skill has the assistant compare recent posts with the usual level of that account, and say how many posts it read
