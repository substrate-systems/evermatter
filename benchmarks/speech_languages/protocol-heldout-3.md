# Held-out decision protocol, third run: per-window language detection

Drafted 2026-12-09, before any case of this run is built. It is frozen by the commit that section 9 names. Edits before that commit are draft history; a later change is a numbered amendment with its reason (section 9).

## 1. Why a third run

The second held-out run (`protocol-heldout-2.md`) did not pass, so its change stayed unmerged. Its set is spent and now counts as development, as section 8 of that protocol states. The candidate has since been repaired for these kinds of fault:

- A resumed tail decoded in its window's language even when the tail itself was confidently in another language.
- A decode that looped kept its looping text. A held window or a tail could repeat one line, and a window that looped in its own top language had no repair.
- A segment could start inside a stretch that voice activity detection had removed, so its time covered audio that held no speech.
- The switch rule could hold a window to a language that the window itself barely scored. It could also move a window off the previous language for a weak top language.
- A held window could decode again in a top language that it scored with low confidence.
- The recording's last window has no next window to confirm a change, so it could change language on weak evidence.

The repaired candidate is new code, and the second run's set has now shaped it. Only a fresh set can judge it, so this run draws one (section 2).

## 2. What changes from `protocol-heldout-2.md`

Unless listed here, every section and amendment of `protocol-heldout-2.md` applies as written, with "this run's set" in place of `recipes-heldout-2.json`. Through it, `protocol-heldout.md` applies as that protocol states. The measures, margins, gates and rules do not change. `run.py decide --protocol 2` applies them to this run.

1. **A fresh set: `recipes-heldout-3.json`.** It keeps the second run's counts per category (`protocol-heldout-2.md` section 2 item 1), and every rapid and minority case keeps its own language pair. Before the build, the record states the joint chance of passing every bound at these counts, as that item asks, now resampled from the development differences that include the spent second-run cases.
2. **Utterances.** Utterances come from the FLEURS `test` split. The recipe's `exclude` lists every (config, sentence id) that any earlier build picked: `recipes-dev.json`, `recipes-heldout.json`, `recipes-mono-long.json`, `recipes-heldout-2.json` and the language screen's `recipes-screen.json`. The build refuses a case that uses an excluded id. The long-monolingual and low-confidence categories use languages that no earlier recipe used in that category, the second run's included. The supply rule of `protocol-heldout-2.md` section 2 item 2 applies: a language that cannot supply a category leaves that category only, the draw repeats from the same seed, and the recipe's `left_out` lists each language a category lost.
3. **Seed and generator.** `gen_recipes_heldout.py heldout --run heldout-3` draws the set with seed 20261209. The seed was fixed in the generator's `RUNS` table before the draw. The same generator with `--run heldout-2` reproduces `recipes-heldout-2.json`.
4. **No new language screen.** The second run's screen (`protocol-heldout-2.md` section 2 item 9) decoded single utterances with A0 at the base code. The candidate does not change A0, so that screen's allow list stands and this run draws from it. The screen's picks stay in the exclude list.
5. **CPU arms.** S0-cpu and P-cpu run as `protocol-heldout-2.md` section 2 item 8 states, from one dispatch with `cases=heldout-3`.
6. **Speaker overlap is unknown.** FLEURS lists no speaker per utterance, so a reader of any spent case, the second run's included, can appear in this set. The record states this limit.

## 3. The candidate

The commit under test holds these changes on top of the second run's candidate. Each is checked on the development cases that exposed it before this protocol freezes (section 4):

- **A tail decodes in its own confident language.** A resumed tail compares with the language its own window decoded in, and takes its own top language when it detects that language confidently.
- **A looping decode gets one repair, never into a language the window barely scores.** A held window or a held tail that loops decodes once more in its top language when that language is confident. A window that loops in its own top language decodes once more in the previous window's language only when it scores that language at least the hold floor, and keeps whichever decode does not loop; otherwise the loop stays with its `repetition` flag. A tail that still loops keeps no text over its region, claims no language and carries the `text_dropped` flag.
- **Segment starts skip removed speech.** A segment starts at its first timestamp. A start that voice activity restoration leaves just before a removed span moves to the next interval of the recording's whole voice-activity list.
- **The hold floor moves a window only to a confident language.** When a window scores the previous language under a floor, it leaves that language only when its own top language is confident. When both are weak, it keeps the previous language with its `language_uncertain` flag.
- **A held window decodes again only in a confident top language.**
- **The recording's last window needs a confidence floor to change language.**
- **Tails get one round.** A window resumes its tail at most once.
- **Slice and voice-activity-group detection are off.** The shipped policy declares neither, so no `language_mixed` flag is written and gate F has nothing to report. A benchmark policy patch can turn either on for diagnostics.
- **The capture check accepts a dropped tail.** A blank placeholder for a dropped tail passes the check without a language.

Each label still covers one whole window; no window is split between languages.

## 4. Before the freeze

1. The development set, which now includes the spent first-run and second-run cases, decodes the product arms at the commit under test: P on every development case dir, with the chain arms that `protocol-heldout-2.md` section 4 item 1 names. The base arms reuse their earlier base-code runs of the same case dirs, because the repairs do not change them. The second run's own base-code runs serve for its spent set.
2. The CPU development arms run on hosted runners at the commit under test: the `dev-cpu` case set and the spent second-run set (`cases=heldout-2`). The CPU path is the default wherever no GPU is present, and its smaller batches put more windows at a batch boundary. These runs are the only check of the repairs on that path.
3. The record scores both against this protocol and states how many unused FLEURS `test` utterances remain per category after this draw.
4. The cases that exposed each repair must pass their per-case checks on the GPU and CPU development runs. The freeze waits for the CPU score.
5. If a repair makes another development case worse, the owner amends the candidate, not this protocol.
6. The harness builds `recipes-heldout-3.json` twice. The manifests must match, and a failed build stops the run. The build must also show that no case uses an excluded sentence id.
7. A blind critic reads this protocol and the development record before the freeze.

## 5. Order

As `protocol-heldout-2.md` section 5: build the set twice and compare manifests, decode the GPU arms one job at a time, dispatch the CPU arms with `cases=heldout-3`, run `run.py decide --protocol 2` over every run file, and write the eval-runs record before quoting a number.

## 6. Failed or partial run

Section 6 of `protocol-heldout-2.md` applies.

## 7. Decision

As section 7 of `protocol-heldout-2.md`. A failed gate keeps its change unmerged. A candidate repaired after this run needs a further fresh set, and that record states how many unused utterances remain. The record also states that this is the third held-out attempt for the change: every attempt gives a candidate that only matches the baseline another chance to pass.

## 8. Retention

As section 8 of `protocol-heldout-2.md`. After the run, this run's set joins the development set and stays in the regression suite for per-window language detection.

## 9. Amendments

TODO(owner, at the freeze): Frozen on <date> at commit <recipe commit>, which adds `recipes-heldout-3.json`: the commit that adds this sentence freezes the protocol, and every later change is a numbered amendment below.

None.
