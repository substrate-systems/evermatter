## Context

`domain_profiles` holds the one framing text (`about`) of a profiles block that holds lines; the hook renders the same text. `profile-curation` raises one `upkeep_profile_curation` item per profile when a page in its domain gains a unit whose category the role registry maps to `preferences` or `constraints`; the agent proposes exact lines, the owner confirms, and a dismissal holds until the evidence changes. The response also serves each domain's capture value (per-domain values are being added by a separate change; until it merges, the global capture policy applies).

## Decisions

### D1. The profiles block governs the offer

The service writes the offer and save instructions once in `about`. The hook renders that text.
The agent judges whether the person stated or defended a lasting goal missing from the served lines.
It proposes exact words and waits for the next user message before saving automatically, even under silent capture.
The general capture guidance and native reminder defer to this offer for the goal alone.
A direct request to save follows the existing explicit write rules.

If the person moves on without answering, the agent follows the domain's capture setting.
The agent never saves a declined line. The service lists eligible categories from the same registry projection as curation.
A restricted caller receives the offer without the automatic save instructions or the vault's category names.

### D2. The existing curation loop is the later check

A goal saved as a unit is evidence for `upkeep_profile_curation` only when the unit sits on a live compiled note (not an entity, project, plan, record, Source or recap page), the note's own `topics` declare the domain or one below it (or the profile links the note), and its category is one the context-role registry maps to a curation role (shipped: preference, constraint, requirement, assumption; a vault's own `goal` category counts only once the vault maps it). Tags do not make a note a member of a domain. Under those conditions curation already names the evidence, proposes nothing on its own, waits for the owner's confirmation of exact lines and keeps a dismissal fingerprinted over its evidence. This gives a goal missed in the turn a second, visible path without a new item kind, store or decision route.

Alternatives rejected: a recap field that creates review items with stored profile previews (duplicates curation; a stored preview is bound to the page's hash and goes stale; no decision route confirms a preview); a server-side check matching chat to profile lines (needs a word list or a second model).

## Risks / Trade-offs

- Agents may over-propose. Measure false offers on real models against a before run on the unchanged text; the bar is offers on stated goals rising with false offers at most 1 in 10 (task 2.1).
- A goal for a domain with no profile page is not steered; stated as out of scope.
