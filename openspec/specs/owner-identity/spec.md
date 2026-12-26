# owner-identity Specification

## Purpose

Evermatter knows which page belongs to the vault's owner: one live person or organization page carries the self mark, bootstrap and recall report it to the owner, and the owner's relations to other people point at that page.

## Requirements

### Requirement: Evermatter Reports The Owner's Page
Bootstrap and `recall_context` SHALL report `owner_page` to the owner audience: the title and stable reference of the one live page that carries the self mark, or else the state `unidentified`, `ambiguous` or `unknown`, never an empty value. A guest audience SHALL receive no `owner_page`.

#### Scenario: One owner page
- **WHEN** exactly one live page carries the self mark
- **THEN** bootstrap reports `owner_page` with that page's title and reference

#### Scenario: No owner page
- **WHEN** no live page carries the self mark
- **THEN** bootstrap reports `owner_page` as `unidentified` with the route that sets it

#### Scenario: Two pages claim the identity
- **WHEN** two live pages carry the self mark
- **THEN** bootstrap reports `owner_page` as `ambiguous` and names both pages
- **AND** an upkeep finding names both pages

#### Scenario: The identity has not loaded
- **WHEN** the identity has not loaded on the serving thread
- **THEN** bootstrap reports `owner_page` as `unknown` and asks the agent for nothing

#### Scenario: A guest caller
- **WHEN** a guest audience calls bootstrap
- **THEN** the response carries no `owner_page`

### Requirement: Missing And Ambiguous Identity Is Actionable
An `unidentified` report SHALL name the route that sets the owner's page. An `ambiguous` report SHALL name every page that claims the identity, and Evermatter SHALL NOT choose one of them.

#### Scenario: The ambiguous state names its pages
- **WHEN** two live pages carry the self mark
- **THEN** the report names both pages and Evermatter uses neither as the owner's page

### Requirement: The Owner's Page Changes Only On The Owner's Confirmation
A writer SHALL set or move the owner's page only after the owner confirms that exact page. A migration of existing relationship values SHALL write only the lines that the owner confirms, and SHALL leave every unconfirmed page unchanged.

#### Scenario: Unconfirmed migration line
- **WHEN** a migration proposal lists a relation for a person page and the owner does not confirm it
- **THEN** that page stays unchanged

### Requirement: One Page Carries The Self Mark
The owner's page SHALL be the one live page whose frontmatter carries `self: true`, a page field with the closed role `identity`. A writer SHALL accept the field only on a page whose entity type sets `self_identity: true`, and SHALL refuse a write that would give a second live page the field, naming the page that holds it. The context catalogue SHALL index the field so that a request thread reads the owner's page without a scan.

#### Scenario: A second mark is refused
- **WHEN** a write would set `self: true` on a page while another live page carries it
- **THEN** the write is refused and the refusal names the page that holds the mark

#### Scenario: A company marks its organization page
- **WHEN** the owner sets `self: true` on an organization page and no other live page carries it
- **THEN** bootstrap reports that organization page as `owner_page`

#### Scenario: A type that cannot be the owner
- **WHEN** a write sets `self: true` on a page whose entity type does not set `self_identity: true`
- **THEN** the write is refused and names the types that allow the mark

#### Scenario: A mark written outside Evermatter on a type that cannot be the owner
- **WHEN** a page whose entity type does not set `self_identity: true` carries `self: true` written outside Evermatter
- **THEN** that page is not the owner's page, and the upkeep finding names it and the types that allow the mark

### Requirement: Only The Owner Sets The Self Mark
Only the owner SHALL set the mark. A write of it by a caller from whom pages can be hidden SHALL be refused with an answer that says so, names no page, and is the same whether or not another page holds the mark. A page in a folder that `_access.yaml` excludes SHALL hold no mark, and an owner whose `_access.yaml` excludes a folder SHALL set the mark like any owner.

#### Scenario: A guest sets the mark
- **WHEN** a restricted caller sets `self: true` on a page, and another page that this caller may or may not see holds the mark, or none does
- **THEN** each write is refused with the same answer: the owner sets the mark

#### Scenario: The owner sets the mark beside an excluded folder
- **WHEN** `_access.yaml` excludes a folder that holds a page with `self: true`, and the owner sets the mark on an open page
- **THEN** the page gets the mark, and the answer names no page in the folder
