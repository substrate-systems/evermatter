## 1. Specification

- [x] 1.1 Write the proposal, the design and the delta. Validate strictly with the CI-pinned OpenSpec.

## 2. Harness

- [x] 2.1 Add the suite configuration, the arms file and the impact selector.
- [x] 2.2 Add the working copy: prepare once per arm and restore it before every call.
- [x] 2.3 Add credit sessions through the launcher, with a budget cap, per-session cost and a trace.
- [x] 2.4 Add the fact-by-fact judge with the seeded re-judge, the report and the trace reader.
- [x] 2.5 Test the restore, the schema refusal, the selection, the judge's blindness and the undecided case.
- [x] 2.6 Serve the copied Records store as the service does: a loopback lease coordinator, the owner's `adopt-local` route at prepare, and the coordinator's state restored before every case. Check: `query_records` answers on a store collection in the smoke case.
  - Evidence, 2026-12-04: the smoke case replayed on credits within the cap, and every `query_records` call answered from the copied store. A direct query on a decisive-rows collection, after a restore, returned the case's decisive rows. The record is kept outside the repository.
- [x] 2.7 Put the agent on the shipped surface: the plugin, its hooks, the instruction block and the learning instruction. Keep bare MCP as the labelled ablation `B`.
- [x] 2.8 Keep one server per arm across a call's cases. Allow only read-only tools, and make a case unknown when it changes the copy.
- [x] 2.9 Add the total budget per run id, keep replayed attempts, and refuse a comparative run until the suite's family is released.
- [x] 2.10 Tie each verdict to the key it graded, name the judge's family, group the report by decisive-reference count and report contradicted facts.
- [x] 2.11 Mark trace references from the full transcript by path or memory id.
- [x] 2.12 Add the seed builder and the held-out refusal, and mount the suite as `membench outcome vault`.
- [x] 2.13 Replay one case on arm `S` on the shipped surface within a $1 cap, with no harness fault in its trace.

## 3. Rounds

- [x] 3.1 Play one selected case on arm `S` within a $1 budget cap, judge it and read its trace.
  - Evidence, 2026-12-04: played, judged and traced on credits within the cap; the record is kept outside the repository. The trace showed two harness faults: search still warming, fixed by the search wait, and the Records store not served, which task 2.6 covers.
- [x] 3.2 State the cost, then play the selected cases on arm `S` at one draw and mark each trace's first wrong step.
  - Evidence, 2026-12-05: the cost was agreed first, every selected case was played on credits at one draw, and each failing trace's first wrong step was marked; the record is kept outside the repository.
- [x] 3.3 Define the next arm. A later arm is undefined until a decision names it and its inputs. Pairing across runs is open and is not built.
  - Decision, 2026-12-05: no next arm. The first round's failures did not point at a lever this suite was built to compare, so the suite stays as a tool with arm `S` only.
