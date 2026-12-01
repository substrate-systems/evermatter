## ADDED Requirements

### Requirement: A revert may deprecate a root vault relation without a replacement

A promotion revert SHALL deprecate a used vault relation that has no parent with no `replaced_by`.
Its edges SHALL stay readable under its own key, and the menu SHALL stop offering it.
This rule SHALL apply only to a deprecation that a revert produces.
Every other deprecation SHALL keep the rule of "Deprecation and replacement provide a migration path": an active replacement, with rename chains allowed.

#### Scenario: A reverted root relation keeps its edges readable

- **WHEN** the owner reverts the promoted relation `mentors`, which has no parent and two edges use
- **THEN** `mentors` is deprecated with no replacement, a filter for `mentors` returns both edges, and no menu offers it

#### Scenario: A deprecation outside a revert still needs a replacement

- **WHEN** an agent deprecates the root vault relation `mentors` with the `deprecate` verb and names no replacement
- **THEN** the save is refused and names the missing replacement

## MODIFIED Requirements

### Requirement: The refusal menu ranks admissible relations from registry data and usage

One producer SHALL build the menu of specific relations for every surface that offers one instead of the generic relation.
A relation SHALL be admissible when it is active, not generic, allowed in the page's scope, and fits the pages' declared endpoints; a relation that declares and inherits no endpoints fits every pair.
Admissible relations SHALL rank by these keys in order:
1. own endpoints naming both pages, then endpoints admitting them via `entity:*` or a parent;
2. a tie to the subject page's domains (`vocabulary-promotion`);
3. a relation the vault already authors between pages of the same note types, most used first, not counting generic relations or the plain link;
4. an extension before a core relation;
5. the registry's order.
The menu SHALL hold at most eight relations, stable per edge, a `fallback` one last.
Usage SHALL be counted in memory from the corpus the write holds, over only the facts whose pages the writer may see.

#### Scenario: A relation the vault already uses for the pair ranks first
- **WHEN** the vault authors one admissible relation between notes of the two note types more often than another
- **THEN** the refusal lists that relation before the other

#### Scenario: Endpoints that name both pages outrank usage
- **WHEN** an admissible relation declares endpoints that name both pages
- **THEN** it ranks before a relation that declares none, however often the vault uses the other

#### Scenario: An extension ranks before a core relation
- **WHEN** an extension and a core relation tie on the earlier keys
- **THEN** the extension is listed first

#### Scenario: A dentistry page sees health relations first
- **WHEN** an agent writes a relation from a page with `topics: [dentistry]`, whose parent domain is `health`, and `prescribes` and `treats` share the first key while only `prescribes` is tied to `health` and `treats` has more usage
- **THEN** the menu lists `prescribes` before `treats`
