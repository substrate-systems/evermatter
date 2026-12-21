## ADDED Requirements

### Requirement: Recall Searches Current Units By Their Own Text
While the search is switched on, for a caller with full source access, a recall with a turn or a focus SHALL search the current semantic units of compiled pages and Entity pages once, and rank each by its own text. The title, path, subject and links of the page that holds a unit SHALL NOT change the unit's rank. Raw Sources, episodes, navigation pages and machine text SHALL be left out.

#### Scenario: A unit on a page about something else
- **WHEN** a unit that answers the turn sits on a compiled page about another subject, and no link leads from the turn's anchor to that page
- **THEN** the reply carries the unit's text, its date and its page

#### Scenario: The same unit on three pages
- **WHEN** a unit sits on a page about its subject, on an unrelated page or on an Entity page, in three vaults that are otherwise equal
- **THEN** the search gives the unit the same rank in each

### Requirement: The Search Covers Every Category And Kind
The search SHALL read the current units of every category and kind that the vocabulary registry declares, including one that only the vault's overlay declares. Code SHALL NOT hold a list of categories or kinds; it reads the registry and branches only on declared traits.

#### Scenario: A belief, a constraint and a category the vault declares
- **WHEN** a turn is answered by a belief on one page, a constraint on another and a unit of a category that only the vault's overlay declares
- **THEN** the search ranks all three by their own text, and the reply can carry each

#### Scenario: A category the vault adds later
- **WHEN** the vault's overlay declares a new category and a unit of it is saved
- **THEN** the search reads the unit with no change to the code

### Requirement: The Found Block Ships Switched Off
The vault convention `found_enabled` SHALL switch the search on with 1 and off with 0. The shipped conventions SHALL set it to 0 until the search's ranking passes a held-out set, because the held-out run scored it below its pass mark. A vault's own conventions MAY set it to 1.

#### Scenario: A vault switches the search on
- **WHEN** a vault's conventions set `found_enabled` to 1
- **THEN** each served maps response carries the `found` block that this capability specifies

### Requirement: A Switched-Off Search Does No Work And Reports No Gap
While the search is off, a recall SHALL NOT rank, read or admit any result page, and SHALL spend no stage time on the search. The reply SHALL carry no `found` block. `user_summary`, `limits`, `next_action` and the hook text SHALL report no gap and no cut for the search. The warm-up SHALL NOT build the unit matrix.

#### Scenario: A matching rule on an unrelated page with the shipped conventions
- **WHEN** a vault with the shipped conventions holds a rule that answers the turn on a page about another subject
- **THEN** the reply carries no `found` block, no limit names the search, and the recall records no time for the search

### Requirement: The Found Block Serves What No Other Block Serves
While the search is switched on, every served maps response SHALL carry a `found` block with the lists `rules` and `units`, each ranked apart. A unit SHALL be in `rules` when its resolved category or kind carries `standing` in the registry. The block SHALL leave out a unit whose text another block carries in this reply, or that the caller holds from a block answered `unchanged`. A unit that another block only names or counts SHALL stay eligible.

#### Scenario: A rule on an unlinked page
- **WHEN** a rule that settles the turn sits on a page that is no lead
- **THEN** `found.rules` carries the rule

#### Scenario: Many other units share the rule's subject
- **WHEN** more units than the block serves are closer to the turn than the one rule about its subject
- **THEN** the rule is still first in `found.rules`

#### Scenario: Two rules on one page
- **WHEN** one page holds the two rules closest to the turn and both fit
- **THEN** `found.rules` carries both

#### Scenario: A stance line that did not fit
- **WHEN** the stance had no room for the line closest to the turn
- **THEN** `found` can carry that line

### Requirement: Each Found Entry Names Its Source
Each entry in `found` SHALL carry its text, its unit and page references, its page title and any authored date.

#### Scenario: A dated line
- **WHEN** a found unit has an authored date
- **THEN** its entry carries the text, the date, the page title and both references

### Requirement: The Found Block Has Its Own Bound And Framing
Each list SHALL have its own character bound, the vault conventions `found_rules_max_chars` and `found_units_max_chars` within their declared ranges, where 0 turns the list off. The block SHALL NOT reduce another block. An entry that does not fit SHALL become a titled reference while references fit, then part of a count. `about` SHALL say that a search of the vault found the entries, that they may not bear on the turn, and that the agent applies a rule only where it settles the turn.

#### Scenario: A long list of rules
- **WHEN** the rules found exceed their bound
- **THEN** the block names those that do not fit, and `units` keeps its own bound

### Requirement: The Block Says How Far The Search Reached
The block SHALL report `search` as `meaning` or `words` for the ranking that completed, `cut` when lack of time skipped or stopped it, `fault` when it failed, and `off` when the caller has no full source access. It SHALL rank by words when the unit matrix, the encoder or the turn's vector is not ready. The compact reply and the hook text SHALL keep the block's every field. `limits` SHALL name each value except `meaning`, and a unit write that the matrix does not hold yet.

#### Scenario: A vault without vectors
- **WHEN** a vault has no unit vectors
- **THEN** `search` is `words` and `limits` says that other phrasings may be missed

#### Scenario: A cut search is not an empty one
- **WHEN** the search uses up its time share
- **THEN** the block is `unavailable` with `search: cut`, and `limits` names it

#### Scenario: A vault with a governance policy
- **WHEN** a policy applies to the vault, for its owner or a guest
- **THEN** `search` is `off`, and the block is the same whatever the policy hides

### Requirement: A Stopped Search Is Never Shown As Whole
Any skip or stop of the search for lack of time, before ranking or while the result pages are read and admitted, SHALL report `search: cut`. A failure of the search SHALL report `search: fault`. A block with `cut` or `fault` SHALL serve no list as complete, and `limits` SHALL name the value.

#### Scenario: Time runs out while results are admitted
- **WHEN** ranking finished and time runs out while the result pages are read
- **THEN** `search` is `cut`, not `meaning`

#### Scenario: The search fails
- **WHEN** the search raises an error
- **THEN** `search` is `fault`, and every other block is served as it would be without the search

### Requirement: Only Current And Released Units Are Found
Expiry, replacement and the unit verdict SHALL decide each result before the block serves, names or counts it. The terminal guard of `positions` SHALL decide each of them again. A fault in the search SHALL leave every other block as it is.

#### Scenario: A replaced unit
- **WHEN** the unit closest to the turn was replaced by another current unit
- **THEN** the block does not serve the replaced unit as current

### Requirement: The Search Is Bounded
The search SHALL run under its own share of the request's budget. A request SHALL NOT load or copy the unit matrix and SHALL NOT load a model. Reading and admission SHALL cover only the pages of the bounded results.

#### Scenario: A matrix that is not ready
- **WHEN** a recall arrives before the matrix is built
- **THEN** the search ranks by words and the request does not wait for the matrix

#### Scenario: A larger vault
- **WHEN** the vault holds ten times as many units
- **THEN** the search reads and admits no more pages than before

### Requirement: Recall Keeps Its Cut Share And Task Leads Under Load
On the recall latency instrument, at the hook door and the connector door, the gate SHALL fail when a one-sided 95 percent interval puts the share of cut recalls with the search more than two percentage points above the share without it. It SHALL also fail when such an interval puts the fraction of turns whose median task-lead count falls, minus the fraction whose count rises, above two percentage points.

#### Scenario: Recalls under write load
- **WHEN** the latency instrument runs with and without the search, on the same turns, host and write load
- **THEN** these gates and the next requirement's decide, with their sample and tolerance fixed before the run

#### Scenario: The search takes leads from discovery
- **WHEN** more turns lose task leads than gain them with the search, beyond the bound
- **THEN** the gate fails, even when no recall is cut

### Requirement: The Found Block Is Gated Under Load
On the recall latency instrument, at the hook door and the connector door, with at least 400 recalls in each arm, paired by turn: the gate SHALL fail when a one-sided 95 percent interval puts `found`'s cut share more than two percentage points above the cut share without the search. The stage SHALL finish within its budget share on at least 90 percent of recalls; a skipped or cut stage counts as not finishing.

#### Scenario: The block is cut too often
- **WHEN** `found` is `cut` on more recalls than the gate allows
- **THEN** the gate fails, even when the whole recall's cut share and lead count pass
