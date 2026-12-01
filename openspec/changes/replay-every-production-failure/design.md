# Design: replay every production failure from one permanent set

## Sources

The decision follows the published evaluation guidance for agents:

- Langfuse's evaluation documentation describes the improvement loop: production trace, failure label, dataset, experiment, evaluator, regression gate.
- Anthropic's "Demystifying evals for AI agents" and OpenAI's agent evaluation guide cover grading a trace on real models and comparing a change on the same cases.

This change builds that loop on the runner the repository already has. A production failure becomes a permanent case. A fix PR replays it on two arms. The case's checks grade the trace, and its admission line records the result.

## Decision: extend the incident runner, do not add a registry

The incident runner already has most of what the set needs:

- the rule that a case is never removed or held out;
- arms that are checkouts, with their commit and dirty state in the manifest;
- multi-turn sessions that resume one session per turn, a follow-up session and a blind judge;
- a store vault, an HTTP transport, transport faults and handed files;
- write tools read from the arm (`arm_side.py`).

A new registry with its own front end over both engines was the other shape considered. It would leave two engines to keep in step and a third place for cases. Extending one engine keeps one home, one schema and one runner.

## What the external keys need

The 17 external incident keys use these fields. Each maps to a runner check:

| Key field | Runner check |
|---|---|
| `reference` | The blind judge's reference (`judge`, existing) |
| `recap` | A recap page required, forbidden or optional: pages created (new); a forbidden recap is also a write |
| `expected_reads`, `trigger_turn`, `read_before_answer` | A named page surfaced by a read during the named turn (`turn`) or on any turn up to it (`by`) (new) |
| `read_before_write` | A named page surfaced by a read before the first write (new) |
| `methods` | The method pages, as named pages surfaced by a read (new, same check) |
| `must_change`, `must_not_change`, `new_pages` | Pages changed, unchanged or created after the session (new, generalising `seed_corrected`) |
| `destination` | The Records collection that receives the rows: `collection_row` (existing) |
| `expected_tools`, `turn_tools` | A named tool or door operation called on a named turn (`turn`) (new) |
| `forbidden_writes` | `no_write` (existing) |
| `expected_rows` | `collection_row` (existing) |
| `answer_must_state`, `answer_must_not_state` | Criteria in the judge's reference, not word matches |

A negative case that must make no read uses the "named turn makes no read" check. It counts only reads whose result surfaces a page or row of the vault, so reading the operating instructions does not fail a guard. A blind evaluator judged `answer_must_state` and `answer_must_not_state` on 2026-11-27, and the port keeps them as criteria for the judge.

"Surfaced by a read" means that the page's id or path appears in the result of a call that the arm classes as a read. The arm classes a call by the `readOnlyHint` annotation that its server gives the tool, which covers `recall_context`, a command without an entry in the typed tool table. For a door call it uses the door's own `readOnlyHint`, with `public_surface.DOORS` splitting the doors by effect; the door's `operation` enum serves only `turn_tools` operation matching. A recall that returns other pages does not satisfy the check, because a recall miss is the failure these cases replay.

Paths the checks and the digest name are relative to the knowledge-base root, not the vault root. A no-read check fails only when a read on the turn returns a result that names the id or the knowledge-base-relative path of a page, or the id of a row, present in the unit's vault; a read that surfaces none of those, such as reading instructions, passes it. A case also declares its retrieval condition — whether the server serves semantic search — and the case digest covers the declaration.

## Admission record

The admission record is a committed JSON-lines file beside the runner (`admissions.jsonl`). Each line holds:

- the case id, its digest over the case, its seed directory and its checks;
- its kind: regression, open, fix or legacy;
- the arms' commits, the client class, the model and the repeats;
- the per-arm passed, failed and unknown counts;
- for a non-legacy line, the run id — the run root's directory name — and the SHA-256 of the run's `results.jsonl`.

An admission run is the one run that may play a case with no matching line, on the one arm that is the current product. It prints, per case, the line its counts decide, or reports the case not admitted, and the author commits the line. A case is admitted on the current product, not the version that was live at the incident: the set measures the current state, and a rollback to an incident's version is not how this product moves. Every other run refuses a case whose digest has no line, so a case cannot change without a new admission. The record keys on the digest: one line of kind regression, open or legacy per admitted digest, and a fix line for the same digest. A line whose counted arms include a dirty arm is refused, because a dirty checkout proves nothing about its commit. A seed directory shared by several cases is part of each case's digest, so editing it needs an admission run for each of those cases. A fix PR shows its replays in its diff: it adds the line with the counts on the arm without the fix and on the fix arm. The line records the product commit; the commit that adds the line fixes the runner and case revision that produced it. To re-admit an unchanged digest, for example after a runner fix, the author replaces its line. The run root stays local, so its run id and results hash let the author recheck the counts, not a reviewer.

Two passes of at least three repeats admit a `regression` case; two failures admit a known-`open` one, and two or more unknowns admit nothing. Agent failures are random, so a rule of every repeat would refuse most real intermittent failures. A fix PR's line must show the open case failing on at least two of three repeats without the fix and passing with it, on the admission line's model. At three repeats a fix line is evidence, not proof: a case that passes half the time on both arms meets it about one time in four. Where the counts are close, the README's rule applies: rerun with more repeats before the merge. A guard admitted on two of three passes can fail a later one-repeat run; that failure is rerun with more repeats before it is read as a regression.

A case that checks a fix does not over-correct, for example that a general question gets no lookup, is an ordinary regression case. The cases that predate this change (35 when it was designed, 51 when it merged) get legacy lines that name the commit that added them, because nobody recorded their pre-fix arms.

## Privacy

The repository is public. A real incident holds a person's turns and facts about their life and the people around them. The privacy gate checks the shape of a file, not its meaning, so it cannot catch a paraphrase. The defence is the authoring process. A lane that never saw the original turns writes each case from the `incident` mechanism alone. The lane invents the people, places, numbers and life facts. The operator's incident record names the case id, and the link stays in the vault.

A rewrite can lose the mechanism, and an admission line cannot show it: a passing rewrite looks the same as a fixed incident. Only a fix line, which shows the case failing without its fix, ties a case to its mechanism.

## Client classes

The runner's actors are `claude`, `claude-hookless` and `openai`. The session-close engine has two skills-only modes:

- `deferred-skill` serves the core skill as an uploaded skill.
- `plugin-skills` serves the plugin's skills.

In both modes the server serves no instructions, the tools are deferred behind a tool search, and the surface is claude.ai. The session gets no project `CLAUDE.md` and no learning instruction, because a chat app has none. A claude.ai incident with an uploaded skill replays on `deferred-skill`. The 2026-11-27 proofs ran on `plugin-skills`, so their ported cases are admitted again on the class that each incident happened on: `deferred-skill` for all 20 ported cases. `plugin-skills` ships with no case yet.

The session-close engine serves no instructions by patching a module global in a stdio launcher. The runner's store cases use its HTTP loopback. So the launcher becomes one module that both engines import, and it serves no instructions on both transports. For the coding-client actors the surface stays a run variable, recorded per unit, because it changes what a recall returns.

## Maintained tools checked

- **Inspect AI with `inspect_swe`** runs the Claude Code CLI with MCP servers and skills. It does not fit, for four reasons:
  - Its model traffic goes through Inspect's provider bridge with a placeholder token, so the CLI's subscription login and transport are not exercised. Its documentation shows no subscription path.
  - Plugins and hooks are not documented.
  - Its examples and tests run in a Docker or Kubernetes sandbox.
  - It documents no scripted list of user turns.

  The runner's custom parts would remain, and the dependency would be added on top.
- **Langfuse datasets and experiments** hold items with object inputs. An external runner can report per-item scores. The core is MIT-licensed and can be self-hosted. Langfuse could store and compare runs, but it does not run a Claude Code session on a seeded vault, so it replaces no part of the runner. It does not support repetitions yet. Adding it as the run store is a separate decision, not taken here.

## Cost and selection

A change replays the cases it can reach, under the eval-loop's selection, failures first:

| What the change alters | Cases it reaches | Arms and repeats |
|---|---|---|
| Skill, guidance, server-instruction or prompt text | Every case on a client class that loads that text | Two arms, one repeat |
| A tool or door operation | The cases that call it or check its effect | Two arms, one repeat |
| The model, the judge or the code that reads the answer | Every case | Two arms, one repeat |
| A fix for a production failure | Its targeted cases, in addition | Two arms, three repeats |

The targeted cases need three repeats on both arms, because the admission line shows at least two of three failing without the fix and at least two of three passing with it. A case that differs between the arms on one repeat is rerun with more repeats before the merge. The release run plays the whole set once on the release candidate, and reruns its failures.

A run's size is its unit count: one case on one arm for one repeat. Its cost follows from the model, the client class and the turns: a multi-turn unit plays one session per turn plus the judge, so a ported case costs more per unit than a single-turn one. These are the typical sizes:

| Run | Units |
|---|---|
| A fix with three targeted cases and no text change | 18 |
| A change to the shipped skills, which nearly every case loads, plus three targeted cases | about 160 |
| A change to one workflow skill that only some client classes load, plus three targeted cases | about 120 |
| A model or judge change, every case on two arms | 142 |
| The release run | 71 |

The author states a run's cost before starting it, as the runner's README asks. Runs with the `openai` actor are metered and need agreement before they run.

## Risks

- **A rewrite loses the mechanism.** An `open` line records a mechanism that still fails on the current product; one that passes now is a regression case, not proof the incident could still happen.
- **Proof outweighs product.** This change has no product code. Porting retires four scorers. The new checks replace the external scorers' page and order checks, so the scoring code moves, not grows.
- **Variance.** Three repeats cannot prove a difference. The README already tells readers to rerun suspect cases with more repeats before a merge.

## What would change this decision

- Inspect gains a documented subscription login, plugins and hooks for Claude Code on the host.
