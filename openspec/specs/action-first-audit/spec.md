# action-first-audit Specification

## Purpose
Make audit output usable as a work queue: current actionable findings come first, legacy relation-disposition debt is grouped as backlog, and bounds are applied only after prioritization. It also defines the audit's semantic scope-divergence and recurring-unresolved-entity categories.

## Requirements

### Requirement: Default Audit Output Is Action-First

Audit product commands SHALL default to an action-first projection. Current non-grandfathered blockers MUST be ordered first, malformed and unregistered semantic work next, other current findings after that, and grandfathered `RELATION_DISPOSITION_MISSING` debt SHALL be represented as grouped backlog information rather than hundreds of actionable errors.

#### Scenario: Current blockers coexist with legacy backlog
- **WHEN** an audit observes a small number of current blockers and hundreds of grandfathered missing-disposition findings
- **THEN** every current blocker appears before the grouped backlog
- **AND** the backlog reports observed count, omissions, completion state, and deterministic representative samples

#### Scenario: Grandfathered missing disposition does not block current work
- **WHEN** a missing-disposition finding is marked grandfathered and is not a current mutation precondition
- **THEN** its audit presentation severity is info/backlog
- **AND** current semantic write enforcement is unchanged

### Requirement: Audit Prioritizes Before Bounding

For the default bounded semantic posthoc projection, the system SHALL prioritize current actionable findings before applying finding-count or byte bounds. Summary and omission counters MUST describe the complete evaluated batch even when individual findings are omitted. A deadline-limited report SHALL identify its completed checks and incomplete coverage; its counters SHALL NOT imply that unevaluated checks found nothing.

#### Scenario: Legacy findings exceed the default cap
- **WHEN** grandfathered findings alone exceed the default semantic finding cap and current blockers occur later in path order
- **THEN** current blockers remain in the retained projection
- **AND** omitted legacy findings are reflected in grouped and truncation metadata

#### Scenario: The deadline interrupts a check
- **WHEN** an audit completes one check and interrupts another
- **THEN** the retained findings and counters describe the completed check
- **AND** coverage identifies the interrupted check as incomplete rather than reporting zero findings for it

### Requirement: Full Audit Enumeration Is Explicit

`detail="full"` SHALL request the full raw finding enumeration for audit, including original categories, metadata, and truncation/omission facts. `review_memory(mode="audit")` and `maintain_memory(mode="audit")` SHALL forward the same detail and sampling controls and remain read-only.

#### Scenario: Caller asks for full detail
- **WHEN** audit is called with `detail="full"`
- **THEN** individual grandfathered findings are returned rather than only representative samples
- **AND** no repair or mutation occurs

#### Scenario: Diagnostics contend with a writer
- **WHEN** a full audit overlaps a live mutation
- **THEN** the audit does not acquire or retain the mutation boundary
- **AND** it cannot cause a post-commit mutation to return `MUTATION_BUSY`

### Requirement: The audit detects recurring unresolved entity identities
The audit SHALL provide an `entity_recurrence` category that deterministically collects evidence for recurring stable identities from two compatible lanes: unresolved body wikilinks and the closed ordinary-text grammar `identity-frames-v1`. Evidence SHALL be grouped by NFKC-normalised, case-folded identity and SHALL count each eligible page and independent Source, session, or otherwise unprovenanced page origin at most once.

The unresolved-wikilink lane SHALL fire when two distinct eligible pages link the identity, SHALL take no spread from navigation pages (`index.md`, `log.md`) and never anchor a finding on one, and SHALL keep its compatibility reason `unresolved_identity_recurs`. `identity-frames-v1` SHALL accept only `typed-copula`, `typed-label`, `subject-relation`, `identity-relation`, and `body-field` frames using the frozen core-v1 predicate table, active registry `cue_nouns`, and exact title/alias Entity index. Every frame SHALL carry a non-null predicate ID from that table: the four `copula.*` IDs, two `label.*` delimiter IDs, exact form-specific relation IDs, or exact normalized `field.*` label IDs. It SHALL NOT accept a plugin-added frame, arbitrary field name, null or inferred predicate ID, capitalization cue, model, embedding, or statistical NER result.

An ordinary-text identity SHALL meet the recurrence/facet gate only when it occurs on at least three eligible pages across at least three independent origins and carries at least two distinct material facet atoms from at least two origins. `typed-copula`, `typed-label`, and `body-field` SHALL be identity-witness frames. `subject-relation` and `identity-relation` SHALL be facet-only frames. Promotion of an unresolved identity SHALL additionally require at least one identity-witness row; facet-only rows may enrich that witnessed identity but MUST NOT seed promotion by themselves. One or more active exact/alias Entity matches SHALL instead provide the identity warrant for hydration or ambiguity, so an exactly resolved existing Entity with qualifying relation-only facets can surface while the same no-match corpus remains quiet. A candidate span SHALL be the adjacent 1–8-token, 2–128-byte Unicode span bounded by the frame cue and a clause boundary; pronoun-only, all-numeric, stopword-only, URL, email, path, code, Markdown-link-target, and exact cue-only spans SHALL be rejected. The only additional date/time exclusions SHALL be the exact NFKC-case-folded whole-span regular expressions `\d{4}-\d{1,2}-\d{1,2}`, `\d{1,2}:\d{2}(?::\d{2})?`, `(?:[01]?\d|2[0-3])h[0-5]\d`, and `\d{1,2}(?:(?: |:)\d{2})? ?(?:am|pm)`. The sensor SHALL NOT claim to semantically distinguish an arbitrary otherwise-valid natural-language phrase from an identically authored name, and SHALL NOT grow a phrase blacklist to simulate that decision. Repeated mention-only text, unresolved relation-only text, repeated copies of one facet atom, and frequency-matched incidental mentions MUST NOT qualify.

A facet atom SHALL bind grammar version, frame type, predicate ID, normalized cue or exact resolved-Entity counterpart, and the clause skeleton with the candidate replaced by `<identity>`. The evidence and signal fingerprints SHALL bind the grammar version, predicate-table digest, registry fingerprint, material facet hashes, and all disconnected qualifying-context hashes. Same-label contexts SHALL form incompatible clusters only when at least two deterministic compatibility-graph components independently meet the full gate and have mutually ancestor-incompatible explicit family cues or disjoint non-empty resolved-Entity anchor sets.

The category SHALL emit at most one finding per identity, carrying bounded deterministic provenance and samples, full recurrence and truncation counts, material facets, role or membership language, co-occurring resolved entities, type cues, resolution evidence, grammar identity, and registry identity. Top-level and nested-context `type_cues`, `active_type_cues`, and `entity_families` SHALL each be deterministically capped and SHALL each expose full, returned, and omitted counts; compatibility and fingerprints SHALL continue to bind the complete pre-projection sets. The audit sweep SHALL add no write-time work, embedding, model call, confidence float, or page mutation; the only write-time use of this evidence is the bounded candidate block the `write-time-identity-candidates` capability defines.

#### Scenario: A recurring unresolved identity becomes a candidate
- **GIVEN** two distinct eligible pages whose bodies link an identity that exists neither as a page nor as an active Entity title or alias
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** one finding is produced carrying reason `unresolved_identity_recurs`, the candidate, the two pages sorted, and bounded near-match evidence

#### Scenario: Frequency inside one page is not spread
- **GIVEN** one page links an identity five times and no other eligible page links it
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that identity

#### Scenario: Mention frequency inside one page is not spread
- **GIVEN** one page repeats an identity five times through supported v1 frames and only one other independent origin mentions it
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that identity

#### Scenario: Navigation pages are not evidence
- **GIVEN** an unresolved identity is linked from three `index.md` pages and from one ordinary eligible page
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that identity

#### Scenario: Plain-text mentions are out of scope for this stream
- **GIVEN** an identity is mentioned in many page bodies but no occurrence matches `identity-frames-v1` with the required identity warrant and material facets
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for it

#### Scenario: A registry-resolved identity is never a candidate
- **GIVEN** an identity resolves to one active Entity and every qualifying context is connected to that Entity
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero promotion findings are produced for that identity
- **AND** disconnected qualifying contexts would route only to hydration

#### Scenario: Retired and excluded pages are not evidence
- **GIVEN** an identity is linked from one eligible page and its only other link is in a superseded, archived, draft, excluded-access or Entity-subtree page
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that identity
- **AND** a finding never anchors on an ineligible page

#### Scenario: Retired and excluded pages are not mention evidence
- **GIVEN** an identity reaches two eligible origins through supported v1 frames and its only further occurrence is in a superseded, archived, draft, excluded-access, Entity-subtree, code, or frontmatter-only context
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that identity
- **AND** a finding never anchors on an ineligible page

#### Scenario: Acting on the advice resolves it by state change
- **GIVEN** a firing unresolved-wikilink candidate
- **WHEN** its linked target page is created
- **THEN** that explicit-link finding is not produced on the next sweep
- **AND** deleting the target restores it without a recorded dismissal

#### Scenario: Findings ride the existing review machinery
- **GIVEN** an `entity_recurrence` finding from either evidence lane
- **WHEN** it is delivered
- **THEN** it is a fingerprint-bound, identity-partitioned review item honouring family dispositions, dismissal suppression, and material-change reopen

#### Scenario: Ordinary recurring identity with reusable facets surfaces
- **GIVEN** an unlinked identity occurs across three independent eligible origins through supported v1 frames with at least two distinct material facets and at least one typed-copula, typed-label, or body-field identity witness
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** one finding is produced without requiring a wikilink, capitalization, Latin script, or a registered leaf kind for the candidate

#### Scenario: Relation-only recurrence cannot seed an identity
- **GIVEN** the same otherwise-valid span occurs across enough independent origins and relation facets but only through `subject-relation` or `identity-relation`
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for that unresolved span regardless of whether it resembles a proper name, a temporal phrase, a quantity plus type cue, or another natural-language phrase
- **AND** adding one qualifying identity-witness row permits the complete evidence set to be evaluated without a phrase-specific exception

#### Scenario: Existing Entity resolution warrants relation-only hydration
- **GIVEN** the same qualifying relation-only corpus resolves to exactly one active Entity while its contexts remain disconnected
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** one hydration finding is produced for that Entity without requiring a new direct witness
- **AND** removing the Entity makes the unchanged relation-only corpus quiet rather than producing promotion pressure

#### Scenario: One witness composes with relation facets across origins
- **GIVEN** one identity-witness row occurs in origin A and distinct supported relation facets for the same identity occur in origins B and C
- **WHEN** the complete three-origin evidence set meets the recurrence/facet gate
- **THEN** the relation rows remain material evidence and one promotion finding is produced

#### Scenario: Frequency-matched incidental mentions stay quiet
- **GIVEN** an identity occurs in the same number of pages and origins as a qualifying identity but carries only mention-only or duplicate context and no reusable facet evidence
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** zero findings are produced for the incidental identity

#### Scenario: Lowercase and non-Latin identities use the same contract
- **GIVEN** lowercase and non-Latin identities each satisfy the same v1 frame, origin, facet, span, and identity-witness gates
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** each is collected by the same detector and evidence schema

#### Scenario: Existing disconnected Entity becomes hydration evidence
- **GIVEN** an identity resolves to exactly one active Entity and one or more qualifying material contexts remain disconnected from it
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** one finding is produced with the resolved Entity, the first bounded disconnected-context batch, the remaining count, and batch fingerprint
- **AND** no duplicate-creation decision is made

#### Scenario: Ambiguous resolution never chooses a target
- **GIVEN** an identity resolves to several active Entities or two incompatible components each independently meet the full recurrence gate
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** one ambiguity finding carries the bounded alternatives
- **AND** the audit chooses no Entity, type, merge, or mutation

#### Scenario: Unsupported grammar cannot grow implicitly
- **GIVEN** text matches no exact `identity-frames-v1` frame or frozen predicate even though a model might recognise a name
- **WHEN** the audit sweeps `entity_recurrence`
- **THEN** that text contributes no ordinary-text evidence
- **AND** changing the grammar, predicate table, or cue-source rules requires a new version and changes the evidence fingerprint

#### Scenario: Copula and label frames have exact predicate identities
- **WHEN** one context matches `typed-copula` with `was` and another matches `typed-label` with an em dash
- **THEN** their evidence carries `copula.was` and `label.em_dash` respectively, with the registry cue bound separately
- **AND** neither uses null, a sentinel invented by the implementation, or an unregistered table entry

#### Scenario: Collection remains read-only and bounded
- **WHEN** the category scans an eligible corpus
- **THEN** it reuses the audit's parsed-page walk and one registry snapshot
- **AND** performs no model, embedding, background, or write operation
- **AND** every candidate sample is bounded while full counts remain reported

#### Scenario: Open taxonomy cue projection remains bounded
- **GIVEN** a vault registry has more active matching leaf kinds or families than one response may return
- **WHEN** a qualifying candidate and its contexts are projected
- **THEN** top-level and nested cue/family arrays return the deterministic bounded prefix with full, returned, and omitted counts
- **AND** changing an omitted registry member still changes the registry-bound signal

### Requirement: Recurring-identity evidence persists without changing findings
The system MAY persist per-page `entity_recurrence` evidence in a derived store between sweeps. A sweep that uses the store SHALL produce findings identical to a full sweep of current canonical state for the same audience. That covers findings, fingerprints, review identity, counts, and order. The sweep SHALL re-read only pages whose file identity changed since their row was verified, and SHALL drop rows of pages that no longer exist. The sweep SHALL ask the audience's egress checks for every page before reading its row. Cross-page aggregation SHALL use only the pages that audience may see. The store SHALL add no write-time work. Any store fault SHALL fall back to a full sweep for that call. Pages that are not indexable, or that are raw-protected, SHALL store no content.

#### Scenario: A persisted read answers exactly as a full sweep
- **WHEN** an explicit `entity_recurrence` sweep runs against a warm store
- **THEN** its findings are byte-identical to a full sweep of the same vault for the same audience
- **AND** no unchanged page is read again

#### Scenario: An edit made outside Exomem counts on the next read
- **WHEN** a page is edited, renamed, or deleted by another program between two sweeps
- **THEN** the next sweep reflects the change without a reconcile

#### Scenario: A new or re-aliased Entity reframes unrelated pages without a full read
- **WHEN** an Entity is created or its aliases change
- **THEN** the next sweep recomputes anchor-dependent frames on every page from stored evidence
- **AND** reads only the pages whose files changed

#### Scenario: A restricted audience aggregates only the pages it may see
- **WHEN** a page hidden from the requesting audience shares a Source with two visible pages
- **THEN** the hidden page contributes nothing to spread, origins, contexts, counts, or order

### Requirement: Budgeted Audit Coverage Is Explicit

Deadline-limited audits SHALL mark incomplete coverage in the coverage carrier and name skipped or truncated stages in the budget block. Unknown counts SHALL stay unknown. Complete reports SHALL keep their findings and presentation. Each row link field SHALL be one check. Findings SHALL have complete prerequisites. They SHALL come from completed checks or row link failures proved by normal resolution.

#### Scenario: Parsing stops before the corpus is complete
- **WHEN** the audit reads only a prefix of the eligible corpus before its allowance expires
- **THEN** coverage states that the corpus is incomplete
- **AND** no corpus-dependent orphan, absence or link census is reported from that prefix

#### Scenario: Completed findings remain actionable
- **WHEN** a report retains several completed checks and skips later checks
- **THEN** the existing action-first order applies to the completed findings
- **AND** the response does not claim a complete audit of the vault

#### Scenario: The full-detail request runs out of time
- **WHEN** a caller requests full detail and the request allowance expires
- **THEN** full detail does not extend the request deadline
- **AND** the response reports its incomplete coverage or the final release budget error

#### Scenario: An interrupted semantic check leaves no metadata
- **WHEN** a requested semantic check is interrupted before producing its metadata
- **THEN** actionable and full presentation both report its upstream findings as incomplete
- **AND** observation and legacy-backlog completion fields cannot imply that the missing work finished

### Requirement: A Custody-Only Audit Reads Only Custody-Marked Sources

An audit that selects only `custody_source` SHALL choose the pages it checks from page frontmatter before it authorizes or parses any page. It SHALL authorize and parse only pages whose frontmatter records `custody_only: true` and pages whose frontmatter it cannot decide. It SHALL read a page that such a Source names in `ingested_into` or `supersedes` only when the check needs it, through the same admission as the corpus parse. Its findings SHALL equal the findings of the same check over the full corpus. Any other category selection SHALL keep its existing corpus read.

#### Scenario: A large vault with few custody Sources

- **WHEN** a vault holds many pages and a few Sources that record `custody_only: true`
- **AND** an audit selects only `custody_source` under the served request allowance
- **THEN** the audit reports complete `custody_source` coverage
- **AND** it authorizes and parses no page outside the custody-marked Sources and the pages they name

#### Scenario: A compiled custody Source stays off the list

- **WHEN** a custody-marked Source names in `ingested_into` a live page that cites it
- **THEN** the custody-only audit reports no finding for that Source, as the full audit does

#### Scenario: A named page the caller may not see

- **WHEN** a custody-marked Source names a derivative that the caller may not read
- **THEN** the custody-only audit reports that derivative as missing, as the full audit does
- **AND** the response names nothing from the hidden page

#### Scenario: A mixed selection keeps the full read

- **WHEN** an audit selects `custody_source` together with another category
- **THEN** it reads the corpus as it did before this change

### Requirement: The Audit Finds Entity Facet Claims Without Unit Identity

The audit SHALL report `entity_facet_unaddressed` for each top-level list item on a page whose
note-type role is `entity` when the item is outside `## Observations`, does not parse as a unit or
a markdown relation, holds text besides links, carries no Dataview inline field and fits on one
line. The check SHALL use the span target's eligibility rule. The finding SHALL name the page, the
heading and the item's line.

#### Scenario: A facet item is reported
- **WHEN** an entity page has a facet section with a prose list item
- **THEN** the audit reports `entity_facet_unaddressed` with the page, heading and line

#### Scenario: Link-only items and units are not reported
- **WHEN** a list item holds only wikilinks, already parses as a unit or a markdown relation, or
  carries a Dataview inline field
- **THEN** the audit does not report it

### Requirement: The Facet Fix Converts Items Through A Previewed Plan

`audit_fix` SHALL offer the conversion of these items as a previewed plan. The plan SHALL convert
each item in place to a compact unit whose category is the canonical category of its nearest `##`
heading, keep the item's text bytes, and add a generated anchor. The conversion SHALL run only as a
maintenance job that names the previewed plan id, in guarded chunks, and SHALL change no other
line. A local apply SHALL still write the page's other fixes.

#### Scenario: The previewed fix converts items in place
- **WHEN** the owner applies the previewed plan
- **THEN** each reported item becomes a compact unit with its text unchanged and an anchor
- **AND** a later supersede can name that anchor

#### Scenario: A preview writes nothing
- **WHEN** `audit_fix` runs as a dry run
- **THEN** it returns the plan id and every item the plan covers, each facet item among them, and
  no page changes

#### Scenario: A local apply keeps the page's other fixes
- **WHEN** an entity page holds a facet item and a non-canonical wikilink, and `audit_fix` applies
  locally
- **THEN** the wikilink becomes canonical and the facet item is unchanged

### Requirement: Distinguish an unfinished audit from a measured total

An incomplete audit SHALL identify incomplete coverage and preserve completed findings. Its action-first presentation SHALL use a null actionable total and distinguish the number of returned findings. The service SHALL keep the request deadline and SHALL NOT infer a zero for a skipped or interrupted check.

#### Scenario: No check completed
- **WHEN** corpus preparation exhausts the request allowance
- **THEN** the actionable total is unknown even if the returned list is empty

#### Scenario: Some checks completed
- **WHEN** a later check stops after a completed check found an issue
- **THEN** the caller receives the completed finding with incomplete coverage and no complete total

### Requirement: Last full pass of the default audit

When no recent measurement exists, an eligible default request SHALL trigger a bounded pass on the serving worker. The service SHALL retain across restarts the start, finish and count per default check from the last full pass, in which every check ran to its end. Only an authorized unrestricted owner MAY receive these counts. An incomplete default response SHALL show the dated counts separately or state that none are available.

#### Scenario: A full pass finishes
- **WHEN** every default check runs to its end, one of them with no findings and one without a count because its index is off
- **THEN** a later incomplete default audit for that vault can show the dated counts, with the measured zero as zero and the check without a count as unknown

#### Scenario: A refresh falls short
- **WHEN** a refresh fails or stops before every check ran, or the caller checks only a subset
- **THEN** the previous full pass remains intact and no historical finding is inserted in the current report

#### Scenario: Access changes
- **WHEN** the caller lacks unrestricted access at release or the retained measurement belongs to a different vault
- **THEN** no retained count is released

### Requirement: Inputs that no check could read are reported once

An audit SHALL find the folders, pages and schema files that it cannot open or decode, and SHALL report their number and example paths in `unreadable_inputs`. While that number is above zero, no check SHALL be reported as complete, the actionable total SHALL be unknown, and a count SHALL be marked as covering only what could be read. A retained measurement SHALL carry the number.

#### Scenario: A page cannot be decoded
- **WHEN** a check would report one finding on a page and that page becomes unreadable
- **THEN** its lower count is marked as covering only readable inputs, and the report names the page

#### Scenario: A schema file has a syntax error
- **WHEN** a registry file in the schema folder does not parse
- **THEN** the report names that file and no check that ran is reported as complete

#### Scenario: A closed folder holds a page that cannot be decoded
- **WHEN** the access rules exclude the folder of that page
- **THEN** the page is not an input, so the report neither names nor counts it

#### Scenario: The access rules cannot be read
- **WHEN** no earlier rules are known, so every page stays hidden
- **THEN** the rules file is an unreadable input and no check that ran is reported as complete

### Requirement: Check counts and inexpensive progress reads

Every requested check SHALL report its exact observed count or an explicit unknown. The default `detail=counts` read SHALL request a measurement when due and show progress and dated results without parsing the corpus on the request. The service SHALL keep the latest measured attempt distinct from the last full pass. Background counting SHALL NOT submit model jobs.

#### Scenario: An input is unavailable
- **WHEN** a disabled or stale producer has unknown coverage
- **THEN** its count is unknown, and the other measured counts remain available

#### Scenario: A producer limits display
- **WHEN** a check reports an exact total and a shorter list with an omission marker
- **THEN** its count equals the total and excludes the marker

#### Scenario: A recent pass has an unavailable input
- **WHEN** an owner asks for counts again before a partial measurement expires
- **THEN** the service shows it without queuing a fresh scan

#### Scenario: An owner checks progress
- **WHEN** an owner asks for counts while a pass runs
- **THEN** the request reports progress without a second scan or a second queued pass

#### Scenario: A complete foreground scan finishes
- **WHEN** an eligible foreground default audit on a serving instance finishes with exact counts
- **THEN** the worker retains that measurement unless a newer complete one is already available

### Requirement: The owner can audit links in stored rows

The owner-only `maintenance.audit` operation SHALL accept the opt-in category `row_link_reach`. It SHALL check declared references and link fields in the stored collections that the caller can read, using normal read resolution, including nested fields and child tables. It SHALL run without parsing the page corpus when no selected category requires it. A declared link field asserts that a target exists. A link in page prose can be a forward reference under the attention queue's wikilink rules.

#### Scenario: Normal resolution confirms a failure

- **WHEN** a declared reference or link names no target in a normal read
- **THEN** the audit reports one finding per field with confirmed failures, with its collection title, filled row count, failure count and up to 20 openable row references with bounded examples of their failing values
- **AND** a withheld row or page counts the same as a missing row or page
- **AND** an existing file or retired item path that normal resolution accepts counts as reached
- **AND** a column that only the display declares as a link is checked like a declared link

#### Scenario: Coverage is incomplete

- **WHEN** a field or collection could not be checked
- **THEN** the first sentence states that the check is incomplete
- **AND** each gap is listed with its reason, including an unreadable source, an unavailable target, an unready page index, several pages matching a title, a target list kept in files or a list whose schema changed during the check
- **AND** missing and withheld target collections read alike, with a separate row count and up to 20 of the caller's rows and values
- **AND** the first sentence counts those rows apart from links that lead nowhere
- **AND** a declared reference that no row fills is no gap, whatever became of its target
- **AND** a target list that cannot be read does not hide confirmed failures to other lists in the same field
- **AND** a title that several pages share has its own reason, row count and up to 20 of the caller's rows and values

#### Scenario: A collection cannot finish

- **WHEN** a read is busy, exceeds its budget or cannot check a field
- **THEN** the audit keeps the completed fields and lists the unchecked fields or collections with a reason
- **AND** a field that is too large does not stop the next field
- **AND** timeout, cancellation or busy stops the collection, and a timeout names the stage in the budget block
- **AND** the audit retries each busy collection once after the first pass, within the request deadline

#### Scenario: Some fields or values are outside the check

- **WHEN** the audit encounters external links, Planning parent or area, text with no declared target, or references or links in file or derived collections
- **THEN** the reply names the exclusions separately from unchecked fields and collections
- **AND** it names a file collection only to a caller who may see it
- **AND** a link is external when its field declares a kind outside the vault, or when its value starts with a URI scheme that the vault does not own and continues directly after the colon, even when white space follows later; a title with a space after its colon is checked as a title
- **AND** these exclusions do not make coverage incomplete

#### Scenario: Every eligible link reaches its target

- **WHEN** all eligible fields were checked and every in-scope link reaches its target
- **THEN** the audit reports zero failures and says that the check found no broken links
