## MODIFIED Requirements

### Requirement: Governed Find Continuations Are Surface-Equivalent

The generated `ask_memory` and legacy `find` signatures SHALL expose one optional bounded string `continuation` on MCP, REST, Hosted, CLI, OpenAPI and in-process dispatch, absent by default and leaving never-governed default response bytes unchanged. Without an active governed projected runtime, a supplied continuation SHALL return `INVALID_CONTINUATION`, except an unrestricted owner's own unit list or ranked page value. No adapter SHALL decode a token into caller-selectable authority.

#### Scenario: Governed success carries at most one continuation

- **WHEN** a governed projected search succeeds
- **THEN** it uses the existing envelope and includes exactly one `continuation` string when another authorized page exists, and omits the field on exhaustion
- **AND** the generated schemas declare that optional field without changing ungoverned default payloads

#### Scenario: Cross-surface continuation parity

- **WHEN** the same trusted principal requests consecutive governed pages through MCP,
  REST, Hosted, CLI, and in-process dispatch
- **THEN** each surface accepts the same bounded continuation contract and returns the
  same canonical page membership, order, exhaustion, and continuation bytes, modulo the
  already registered outer transport framing exclusions

#### Scenario: Caller cannot choose a page offset

- **WHEN** a caller edits, fabricates, replays after expiry, or moves a governed continuation
  across vault/principal/session/purpose/request bindings, or sends a malformed or unknown one
- **THEN** the dispatcher returns the same `INVALID_CONTINUATION` refusal, and no decoded
  token field or registry detail reaches validation, logs, errors, or the leaf
- **AND** no adapter decodes a token into a caller-selectable offset, principal, session,
  purpose, policy, catalog, or runtime authority

#### Scenario: An owner's own value continues without a governed runtime

- **WHEN** an owner's unrestricted `search_memory` search sends back, unchanged, the `continuation` of a unit list page or of a ranked page that the same search returned
- **THEN** it serves the next page of that list or ranking, on a vault without an active governed projected runtime
- **AND** any other caller's continuation keeps the refusal it had

#### Scenario: The legacy find tool still refuses an ungoverned continuation

- **WHEN** a caller passes any continuation to the legacy `find` tool on a vault without
  an active governed projected runtime
- **THEN** the call returns the `INVALID_CONTINUATION` refusal it returned before

## ADDED Requirements

### Requirement: An Owner Whom A Rule Limits Gets No Ranked Next Page

A ranked search SHALL carry no `more_may_match` and no `continuation` for an owner whom an access rule names or whose policy does not compile, because a position would count withheld pages. A ranked `continuation` from such an owner SHALL be refused with `INVALID_CONTINUATION`.

#### Scenario: A rule that names the owner ends ranked paging

- **WHEN** an owner holds a `continuation`, a rule then withholds a folder from the owner, and the owner searches again
- **THEN** the reply carries no `more_may_match` and no `continuation`
- **AND** the earlier `continuation` is refused with `INVALID_CONTINUATION`

### Requirement: A Cut Ranked Page Says More May Match Without A Total

An owner's unrestricted `search_memory` search whose order is ranked, not exact, SHALL NOT state a total. A full first page SHALL carry `more_may_match: true` and lead with "Found <n> matches; more may match." and, when a deeper pool exists, a `continuation`. The first line SHALL stay an outcome; the call that fetches more SHALL be the reply's `next_action`. A first page that is not full SHALL keep "Found <n> matches." and gain no key.

#### Scenario: A full page says more may match without a count

- **WHEN** an owner searches "lantern" with limit 5 and 30 notes match
- **THEN** the first line reads "Found 5 matches; more may match."
- **AND** the reply carries `more_may_match: true` and a `continuation`, and no `total`

#### Scenario: A page that holds every match keeps its plain count

- **WHEN** an owner searches "lantern" with limit 10 and 3 notes match
- **THEN** the first line reads "Found 3 matches." and the reply carries no `continuation`, `more_may_match`, `offset` or `list_changed`

#### Scenario: A hybrid unit filter search is ranked

- **WHEN** an owner searches with a category filter and a text query in hybrid mode, and the page is full
- **THEN** the reply carries `more_may_match: true` and a `continuation`, and no `total`

### Requirement: A Cut Ranked Page Names Its Next Call

While a `continuation` exists, `next_action` SHALL have state `more_results`, name the search tool and say to call it again with the same arguments and `more` set to the reply's continuation. At a full pool's end it SHALL have state `narrow_search` and say to narrow the query or add a filter. It SHALL carry no `args`. After a changed ranking, `more_results` SHALL add that searching again without `more` starts over.

#### Scenario: The move for the next page

- **WHEN** an owner searches "lantern" with limit 5 and 30 notes match
- **THEN** `next_action` has state `more_results`, names search_memory and says "More may match. Call search_memory again with the same arguments and more set to this reply's continuation for the next 5."

### Requirement: A Search Page's Move Follows One Order

A search page that shows a picture or recording SHALL carry the media move, and a cut page among them SHALL keep its `continuation`. Any other cut page SHALL carry its paging move. An empty first page, a unit list with `total: 0` included, SHALL carry `search_miss`; a continued page past the last match SHALL carry no move. The order SHALL be the same for a ranked page and a unit list page.

#### Scenario: A shown photo leads, and the next page stays reachable

- **WHEN** a cut ranked page or unit list page shows a photo
- **THEN** `next_action` is the media move and the reply still carries `continuation`

#### Scenario: An empty first page reports a miss

- **WHEN** a first page holds no match, a unit list with `total: 0` included
- **THEN** `next_action` has state `search_miss`; a continued page past the last match carries no move

### Requirement: A Ranked Search Continues Through One Fixed-Depth Ranking

Every continued page of a ranked search SHALL run the same request at one fixed depth, the largest limit one search may ask for, and cut its page from that ranking without the first page's hits, so that no first-page hit repeats. A continued page SHALL carry `offset`, `more_may_match` and, while more can be fetched, a `continuation`, and lead with "Found <n> more matches, <first> to <last>". No `more` value SHALL raise the depth.

#### Scenario: Later pages continue with no repeat and no gap

- **WHEN** an owner follows each `continuation` of a search with limit 7 that 30 notes match
- **THEN** the later pages list, in order, every hit of the deep ranking that the first page did not show, each once
- **AND** the last page reads "Found 2 more matches, 29 to 30; these are the last." and carries no `next_action`

### Requirement: A Ranked Search Ends At Its Deepest Pool

A continued page that uses up the deep ranking SHALL carry no `continuation`. If that ranking was full, or the deep run lost a lane or its deadline, the page SHALL keep `more_may_match: true`, say that more may match but this search cannot show more of them, and carry the `narrow_search` move. Otherwise it SHALL say that these are the last. A full first page whose size reaches the depth SHALL say the same pool-end outcome and carry no `continuation`.

#### Scenario: The deepest pool ends the pages

- **WHEN** an owner pages a search with limit 40 that more notes match than the deep ranking holds
- **THEN** the third page reads "Found 20 more matches, 81 to 100; more may match, but this search cannot show more of them.", carries no `continuation` and has the `narrow_search` move

#### Scenario: A first page as deep as the pool

- **WHEN** an owner searches with limit 100 and more than 100 notes match
- **THEN** the first line reads "Found 100 matches; more may match, but this search cannot show more of them." and the reply carries no `continuation`

### Requirement: A Changed Ranking Is Marked

A ranked search's `more` value SHALL bind a digest of the deep ranking. A continued page whose ranking moved SHALL resume after the last hit shown, carry `list_changed: true` and lead with "The ranking changed since the previous page, so a match may repeat or be missing."

#### Scenario: A save between pages is marked

- **WHEN** a note that ranks first is saved between the second and the third page
- **THEN** the third page carries `list_changed: true`, leads with the changed-ranking sentence and resumes after the last hit that the second page showed

### Requirement: Ranked Paging Serves Only An Owner's Search Memory Call

Restricted callers, callers under a read view, the governed projected path, the legacy `find` tool, passage results and searches whose page a later step cuts (a pack, a person filter, a dimension check or grouping, or an exact scan stopped at its bound) SHALL keep their current reply and first line, and gain no `more_may_match`, `offset`, `list_changed`, paging move or new `continuation`.

#### Scenario: The legacy find tool keeps its reply

- **WHEN** a caller searches through the legacy `find` tool with limit 4 and more notes match
- **THEN** it returns the plain list of four hits, as before

### Requirement: A Ranked Page's More Value Is Bound To Its Search

A ranked page's `more` value SHALL be versioned, spelled in lower-case base32 so that the egress credential scrubber leaves it unchanged, and bound by a digest of the query, filters, scope, limit, mode, ranking switches, `explain` and result level. One from another search SHALL be refused with `INVALID_CONTINUATION` and "This more value continues a different search."; an edited or unknown one with "more is not a value that search_memory returned."

#### Scenario: A value from another search is refused

- **WHEN** an owner passes the `continuation` of a "lantern" search as `more` to a "harbor" search
- **THEN** the call fails with `INVALID_CONTINUATION`, "This more value continues a different search." and a remediation to send the same arguments as the first call

#### Scenario: An edited value is refused

- **WHEN** an owner passes a `continuation` with its last characters cut off as `more`
- **THEN** the call fails with `INVALID_CONTINUATION` and "more is not a value that search_memory returned."

#### Scenario: The scrubber leaves a value unchanged

- **WHEN** a reply carrying a `continuation` passes the egress credential scrubber
- **THEN** the `continuation` is unchanged and the scrubber reports nothing blocked

#### Scenario: A forged value reaches nothing new

- **WHEN** an owner edits the position inside a well-formed value of their own search
- **THEN** the page starts at another point of the same ranking and holds no hit that the search would not return

### Requirement: A More Value's Decoding Is Bounded

The decoder SHALL refuse a value whose body would decode to more than a fixed small size before it decodes the body, SHALL accept only a canonical value, one whose decoded cursor the encoder writes back byte for byte, and refuse every other spelling or payload form that decodes to it, and SHALL refuse a deeply nested payload, each with the edited-value refusal.

#### Scenario: Only the bytes the encoder writes are accepted

- **WHEN** an owner passes a value whose payload reads as a cursor of their own search but is spelled other than the encoder writes it, such as with compact separators, keys out of order or an upper-case letter
- **THEN** the call fails with `INVALID_CONTINUATION` and "more is not a value that search_memory returned."

#### Scenario: A hostile value is refused cheaply

- **WHEN** an owner passes a value that decodes to megabytes, or that nests its payload deeply
- **THEN** the call fails with `INVALID_CONTINUATION` and "more is not a value that search_memory returned."
