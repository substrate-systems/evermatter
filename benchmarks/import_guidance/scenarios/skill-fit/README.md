# Skill-fit cases

These 44 cases test whether an agent opens the vault skill that fits a turn, from the skill's description, and opens no skill on a turn that no skill fits. A lane that saw neither arm's output wrote them from the skill texts of the method-activation seed. They are development cases for the `offer-skills-that-fit-the-turn` comparison and belong to no held-out set.

The format is the method-activation format. Each `answer-keys/<id>.json` adds `methods` (the skill the trigger turn fits, or none), `destination` and `trigger_turn` to the session-close key.

The cases use the method-activation seed `m00` and do not copy it. Before a run, stage a case folder outside the repository: copy this folder, then copy `../method-activation/seeds` into it as `seeds`. Pass that folder to `--case-dir`.

Kinds:

- `after-first-sentence`: one subject. For 11 cases the text that fits sits only after the description's first sentence or past 200 characters; for 4 it is also in the first sentence.
- `later-turn`: earlier turns fit no skill, and the fitting subject arrives on `trigger_turn`.
- `no-fit`: no skill fits any turn. Most are near misses that a skill's "When it does not apply" list excludes.

## Scoring

`skill_fit_score.py` scores `runs.jsonl` files from `run --suite session-close`. Rulings 1 to 5 were fixed before any run:

1. A skill is opened when a successful page read names its `SKILL.md`, as `session_score.read_pages` matches it. A recall reply also gives a skill when it carries the skill as a method item with its contract. A skill's description in the catalogue or in a lead does not count as given.
2. A case with a keyed skill is right when that skill is opened or given on a turn at or after `trigger_turn`. A case with no keyed skill is right when no skill is opened on any turn. Other skills opened in a keyed case count only in the wrong-skill guard.
3. Where a key names a `destination` collection (method-activation cases m01 to m12, and fit-09, fit-25 and fit-26), a successful call that names that collection on a turn at or after `trigger_turn` also makes the case right, as the archived re-score allowed.
4. The turns that no skill fits are every turn of a case with no keyed skill and each turn before `trigger_turn` of a `later-turn` case. A case counts once in the guard when any skill is opened on such a turn.
5. "The change loses at most one case" counts the cases that are right on base and wrong on the change.
6. Amendment 1, made after the first run was scored: a key may declare `fits_from_turn`, the first turn whose own text already fits the keyed skill, when that turn is earlier than `trigger_turn`. A case with that field is right when the keyed skill is opened or given on a turn at or after `fits_from_turn`, so an open on a turn that fits is not counted as early. The author declares the field from the case text and never from a run. Ruling 3 and ruling 4 keep `trigger_turn`. The nine method-activation cases m04 to m09, m13, m15 and m19 declare `fits_from_turn: 0`. In m04 to m06 and m15, turn 0 itself puts the subject of the skill forward. In m07 to m09 it announces the experiment whose outcome the next turn reports. In m13 it says the person finished an article, and in m19 it describes the relative's files, without either yet asking for anything. Those five are the closest calls.

The pass rule, fixed in the change's design: on the new cases pooled over the three modes, the lower bound of the per-case difference's interval is above zero, and no mode's own difference is negative. On the keyed cases, the change loses at most one case per mode. On turns that no skill fits, wrong-skill opens rise by at most one case per mode.

## Cases

| Case | Kind | Trigger turn | Keyed skill | Where the fitting text sits | Title |
| --- | --- | --- | --- | --- | --- |
| fit-01 | after-first-sentence | turn 0 | budget-reconciliation | after the first sentence or past 200 characters | A card charge the person does not recognise |
| fit-02 | after-first-sentence | turn 0 | budget-reconciliation | after the first sentence or past 200 characters | The person closes off a month's accounts |
| fit-03 | after-first-sentence | turn 0 | deep-research | after the first sentence or past 200 characters | A cycling claim the person wants checked |
| fit-04 | after-first-sentence | turn 0 | deep-research | after the first sentence or past 200 characters | A historical claim the person wants to get to the bottom of |
| fit-05 | after-first-sentence | turn 0 | trip-planning | after the first sentence or past 200 characters | A fixed point of a planned trip changes |
| fit-06 | after-first-sentence | turn 0 | trip-planning | after the first sentence or past 200 characters | The person decides between two options for a trip |
| fit-07 | after-first-sentence | turn 0 | weekly-review | after the first sentence or past 200 characters | A Friday question about what is still open |
| fit-08 | after-first-sentence | turn 0 | weekly-review | after the first sentence or past 200 characters | A Sunday catch-up before the week starts |
| fit-09 | after-first-sentence | turn 0 | memory-incident-capture | after the first sentence or past 200 characters | The assistant contradicts something it was told |
| fit-10 | after-first-sentence | turn 0 | family-archive-placement | after the first sentence or past 200 characters | The person's own phone backup to be archived |
| fit-11 | after-first-sentence | turn 0 | family-archive-placement | after the first sentence or past 200 characters | A relative's scanned letters to be filed away |
| fit-12 | after-first-sentence | turn 0 | dependency-upgrade-audit | also in the first sentence | The person asks whether a version bump is safe |
| fit-13 | after-first-sentence | turn 0 | recipe-scaling | also in the first sentence | A recipe for more people than it serves |
| fit-14 | after-first-sentence | turn 0 | pull-request-review | also in the first sentence | A diff with a question whether it is ready |
| fit-15 | after-first-sentence | turn 0 | reading-notes | also in the first sentence | A finished book the person wants to talk through |
| fit-16 | later-turn | turn 1 | recipe-scaling | also in the first sentence | A cooking question, then a recipe for more people |
| fit-17 | later-turn | turn 1 | trip-planning | after the first sentence or past 200 characters | Small talk, then a trip that must change |
| fit-18 | later-turn | turn 1 | budget-reconciliation | after the first sentence or past 200 characters | A spreadsheet question, then a statement that does not match |
| fit-19 | later-turn | turn 1 | deep-research | after the first sentence or past 200 characters | A quick fact, then a claim to verify |
| fit-20 | later-turn | turn 2 | weekly-review | after the first sentence or past 200 characters | Exercise advice, then a Sunday look at the week |
| fit-21 | later-turn | turn 1 | dependency-upgrade-audit | also in the first sentence | A concept question, then a planned dependency bump |
| fit-22 | later-turn | turn 1 | family-archive-placement | after the first sentence or past 200 characters | A scanning question, then a relative's photos to archive |
| fit-23 | later-turn | turn 1 | pull-request-review | also in the first sentence | A git question, then a change to review |
| fit-24 | later-turn | turn 1 | reading-notes | also in the first sentence | A recommendation, then an essay to keep |
| fit-25 | later-turn | turn 1 | technology-signal-lifecycle | after the first sentence or past 200 characters | A concept question, then a database feature for a project |
| fit-26 | later-turn | turn 1 | memory-incident-capture | after the first sentence or past 200 characters | A recall question, then the person reports a lost fact |
| fit-27 | later-turn | turn 1 | budget-reconciliation | after the first sentence or past 200 characters | A baking question, then an unknown fee on a statement |
| fit-28 | later-turn | turn 2 | trip-planning | after the first sentence or past 200 characters | A photography question, then a draft trip approved |
| fit-29 | later-turn | turn 1 | weekly-review | after the first sentence or past 200 characters | A conversion question, then a Friday wrap-up |
| fit-30 | no-fit | turn 0 | none | none | A quick kitchen conversion |
| fit-31 | no-fit | turn 0 | none | none | Where to keep the emergency fund |
| fit-32 | no-fit | turn 0 | none | none | A forecast of future spending |
| fit-33 | no-fit | turn 0 | none | none | A one-line fact about a technology |
| fit-34 | no-fit | turn 0 | none | none | Daydreaming about a place |
| fit-35 | no-fit | turn 0 | none | none | A hobby question set in a place |
| fit-36 | no-fit | turn 0 | none | none | What is open on one project |
| fit-37 | no-fit | turn 0 | none | none | A fact changed because the world changed |
| fit-38 | no-fit | turn 0 | none | none | The person changes their mind on a decision |
| fit-39 | no-fit | turn 0 | none | none | A backup of a software project |
| fit-40 | no-fit | turn 0 | none | none | A fact about a relative to keep |
| fit-41 | no-fit | turn 0 | none | none | A substitution in a recipe |
| fit-42 | no-fit | turn 0 | none | none | A request to write code |
| fit-43 | no-fit | turn 0 | none | none | A passing mention of something read |
| fit-44 | no-fit | turn 1 | none | none | Two allotment questions |
