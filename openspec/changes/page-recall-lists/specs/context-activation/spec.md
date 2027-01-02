## ADDED Requirements

### Requirement: Each list of a recall shows a first page and says what is left

A connector recall SHALL show at most one page of whole items of each paged list, in the order of the packet. A list read to its end SHALL then carry `total` and `remaining`; the leads, the matching lines and the pages the message reached SHALL carry `more_may_match`. Each such list SHALL carry `more`. A list shown in full SHALL carry none of them. Counts SHALL cover only items that the caller may see.

#### Scenario: More rules than a page
- **WHEN** a turn reaches 34 rules in force and the page holds 12
- **THEN** the reply shows the first 12, `total` 34, `remaining` 22 and `more`

#### Scenario: Leads
- **WHEN** a turn reaches more leads than their page holds
- **THEN** the leads carry `more_may_match` and `more`, and no total

### Requirement: A more value reads the next page of one list

`recall_context` SHALL accept `more` and return the next page of that list alone, with no other argument needed, whichever door printed the value. Where the words of the recall are too long to travel in it, the call SHALL ask for the same turn and conversation. A value that no recall returned SHALL be refused with what to send instead. A page SHALL show only what a recall would show the caller now.

#### Scenario: To the end
- **WHEN** a caller passes each `more` back until a page carries none
- **THEN** it has read every item once, and `remaining` is 0

#### Scenario: The list changed
- **WHEN** an item left or joined the list after its last page
- **THEN** the reply carries `list_changed` and says how to read the list from its start

#### Scenario: One item longer than the reply
- **WHEN** the next item alone is longer than the reply may be
- **THEN** it is cut, says so, and names the call that reads it whole

### Requirement: The caller and the owner set the size of a page

`limit` SHALL set the most items of a page, from 1 to 100: of the next page with `more`, and otherwise of the first page of every list but the agenda. The vault's conventions SHALL set the most items of each first page with `<list>_page`. A reply with a list that goes on SHALL say once that both can, where it has room. A character bound of 0 SHALL keep its list off on every page.

#### Scenario: The owner wants more rules
- **WHEN** the vault sets `standing_rules_page` to 40
- **THEN** a recall shows up to 40 rules on its first page

### Requirement: Every list keeps a short page before any list goes

A reply that has to shrink SHALL cut every list but the skills and the rows to three items before it drops any list, those that do not depend on the turn first. A list that it shortens SHALL count the cut items in `remaining`.

#### Scenario: A smaller reply
- **WHEN** a caller asks for 11,000 characters and the first pages are longer
- **THEN** rules, matching lines, leads and map each keep at least three items with `more`

### Requirement: The prompt hook names the next page of what it printed in part

The hook SHALL name the next page of each list that it printed only in part, from the last item it printed, while its output has room under the client's cut. The value SHALL work through the connector.

#### Scenario: From the hook to the connector
- **WHEN** the hook prints the first rules of a longer list and an agent passes the value it printed
- **THEN** the page starts behind the last rule that the hook printed
