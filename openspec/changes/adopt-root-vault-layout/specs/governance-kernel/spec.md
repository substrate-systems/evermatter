## MODIFIED Requirements

### Requirement: A restricted read equals the vault without the pages withheld from the reader

In store mode, a read by a caller that a filter applies to SHALL return the result that the same read returns for that caller on the vault with the caller's withheld pages removed. A withheld page is a page that the read neither shows nor turns into a notice. The only differences SHALL be six effects, four exceptions and the listing exception, each named in the scenarios. An unfenced owner sees none of the six effects. A fenced owner is a filtering caller and sees them.

#### Scenario: A withheld page does not take a candidate slot

- **WHEN** a restricted caller runs `find` and many withheld pages match the query better than any released page
- **THEN** the caller receives the released pages that the same read returns on the vault without the withheld pages
- **AND** no withheld page uses a slot that a released page could fill

#### Scenario: A match through a withheld child does not rank

- **WHEN** in store mode a restricted caller runs `find`, and a page that the caller may see matches the query only through the text of a withheld child, such as a video whose only match is its withheld scene frame
- **THEN** the page does not rank, as on the vault without the withheld pages
- **AND** the result does not show that the withheld child matched

#### Scenario: A graph hop through a withheld page breaks the path

- **WHEN** a restricted caller reads a neighbourhood in which the only route between two released pages crosses a withheld page, or an edge that a withheld page authored
- **THEN** the result holds neither the withheld page nor that edge
- **AND** the two released pages are not joined through it

#### Scenario: A deadline cut refuses and serves no partial result

- **WHEN** a time deadline cuts a restricted caller's read before it completes
- **THEN** the read refuses with a retry outcome
- **AND** no partial result reaches the caller, so the served content never depends on withheld rows

#### Scenario: A page with a pending derivation is absent

- **WHEN** a page's derivation is pending and a filtering caller reads
- **THEN** the page is absent until it is derived, with no notice
- **AND** its absence depends on no other page

#### Scenario: An inheriting page waits for its row

- **WHEN** a release upgrade, a policy-document edit or a source edit leaves a part's or frame's row stale
- **THEN** the page is absent for filtering callers until the pass re-derives it
- **AND** the stale route never evaluates it

#### Scenario: A sensitivity policy makes every page wait

- **WHEN** a release upgrade or a policy-document edit moves the epoch under a policy with a sensitivity selector
- **THEN** every page is absent for filtering callers until the pass completes
- **AND** a page that was derived while the policy was blocked stays absent after recovery until the pass derives it

#### Scenario: An unresolved page is absent for up to ten minutes

- **WHEN** a page's access cannot be resolved for a moment and a filtering caller reads
- **THEN** the page is absent until the pass retries it, within ten minutes
- **AND** today's per-path chain recovers on the next request, so this is a named difference

#### Scenario: Governance inspection treats a withheld path as missing

- **WHEN** in store mode a non-owner uses `explain` or `simulate` for a path withheld at no disclosure, for any reason, and again after the path is deleted
- **THEN** both requests receive the same error class and text
- **AND** a path with a terminal `release_reason` stays inspectable, and owner inspection is unchanged

#### Scenario: A whole-vault maintenance pass is the owner's

- **WHEN** in store mode a filtering caller runs a maintenance mode whose report or plan id reduces every page (`fix`, `backfill-ids` or `reconcile`)
- **THEN** it receives the owner-only refusal that an audit receives, decided before anything is read

#### Scenario: An adoption scan refuses only its whole-vault census

- **WHEN** in store mode a filtering caller requests a scan-only adoption report
- **THEN** the scan returns its filtered overview and the owner-only refusal in its `semantic_census` field
- **AND** the scan does not run the semantic census

#### Scenario: Four cases stay exceptions

- **WHEN** a filtering caller reads a bridge, a pending identity duplicate, or a derived name mention of a name that matches a released page and a withheld page, or a filtering writer's write-path check meets a withheld page
- **THEN** the bridge discloses its abstraction of withheld sources as it does today, the duplicate follows today's identity rule, the name mention counts as ambiguous for every caller, and the write-path check sees the withheld page and refuses a colliding spelling
- **AND** these four, with the listing exception below, are the exceptions to the rule above

#### Scenario: A restricted listing leaves out entries it cannot tie to a released page

- **WHEN** a filtering caller reads a generated listing that holds an entry naming no page (such as a moved page), an entry naming a folder that holds only withheld pages, or a `log.md` entry for a withheld page
- **THEN** the listing omits each such entry, although the vault without the withheld pages could still show it
- **AND** this is the listing exception: a listing entry is free text that the store cannot tie to a released page, and an append-only log keeps entries that deleting a page would not remove, so the restricted listing errs toward leaving such entries out

#### Scenario: A restricted listing is built from released pages

- **WHEN** in store mode a filtering caller from whom a listed page is withheld reads a generated listing: the top index, the Sources, Notes or Entities index, or `log.md`
- **THEN** the caller reads the listing built from the shipped scaffold page of its kind: its counts and its type and folder rows cover released pages only, a recent list keeps only the entries whose every name is a released page, rebuilt as the entry's date and those names, and `log.md` keeps only the headings of such entries
- **AND** no hand-written text of the stored listing reaches the caller: no prose, heading, description, frontmatter, entry body or text beside a name
- **AND** a caller whom only a bound store's filter restricts, and from whom no listed page is withheld, reads the listing as stored
- **AND** this is part of the listing exception: a listing is free text that the store cannot tie to released pages, so the restricted listing is built from what the store can tie, and it errs toward leaving out entries and text that the vault without the withheld pages could still show
