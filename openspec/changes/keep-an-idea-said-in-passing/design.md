# Design

## Context

A person says, beside a question, something that they are thinking of doing. The assistant answers the question and saves nothing. A later conversation asks about the idea and finds nothing.

Every statement below about today's code or text cites a file and line read at commit `98be4d0f49`. "Open points" lists what was not read.

Two checks with real assistants have a name here. The earlier check ran before this change: it compared today's texts with a build that held the sentence of decision 3. The release check is the gate of task section 5.

The saving level has three values in code: `silent`, `advisory` and `off` (`src/evermatter/envelope.py:82-86`). A person sees them as "saves without asking", "suggests saves and waits for a yes" and "does not offer to save on its own" (`src/evermatter/memory_settings.py:40-44`).

## Decisions

### 1. What is kept and what is not

Kept: an idea. An idea names something that a person may do, want or consider in their own life or work, and that reaches beyond the day on which they say it: a change, a purchase, a project, a habit, a place, a commitment of time or money. It is kept also when the person says it beside another request. It is saved at its true strength: as an idea, attributed to the person, with the day of the remark. It is never saved as decided, agreed or promised.

An idea is kept however unsure the person is. "I might switch gyms at some point, who knows" names a change that reaches beyond the day. So it is an idea, and it is saved as unsure, with no date for the switch.

Not kept as an idea:

- what is over by tomorrow, such as what to eat tonight or what to watch: it is a one-off, however the person phrases it, so "I might get pizza tonight" gets no note;
- a remark that names nothing the person may do, want or consider: an anecdote about a stranger, a feeling about the moment, such as "the gym was packed today", or a momentary reaction;
- thinking aloud about the task at hand: how to do this very task, or which answer to take;
- a question that somebody else asked.

The line is the day. Does the remark name something that the person may do, want or consider in their own life or work, and does it reach beyond the day on which they say it? Three things do not move a remark across that line:

- doubt: the gym remark is as unsure as the pizza remark;
- the words: "I might" and "I am thinking of" open both;
- the place: beside another request or as the subject of the turn.

The line agrees with the limits that stand. One-offs and trivia get no note (rows 4, 43 and 48), and what is over by tomorrow is a one-off. "However unsure" is about doubt alone: it brings no one-off across the line.

This list takes away no other ground to save. A lasting fact about the person's life names nothing that they may do, and it is still saved (row 44).

The saving level governs an idea as it governs all durable material. The policy block states what each level does: save and report in one line, offer the save in one line, or write on request alone (`src/evermatter/envelope.py:82-86`). This change adds no behaviour of its own for a level, and no new setting. Code decides which levels carry the sentence of decision 3: `silent` and `advisory` do, and `off` does not. Task 2.2 tests that.

The promise is bound to one turn. Where the reply to a recall carries the sentence of decision 3, the assistant treats what the person said in the turn of that recall by it. Decision 4 gives the reason and the limit.

### 2. Inventory: every text that says what is kept

"Session start" means the bootstrap that `read_instructions` returns. "Policy block" means the `capture_policy` block, which the server sends once per session or policy change (`src/evermatter/capture_carrier.py:13-18`). A hook renders its `say` and then its `rules` (`src/evermatter/_hooks/evermatter_retrieve_nudge.py:6122-6130`). A recall reply carries the block whole, without `rules`, or in its shortest form: the lead with the setting for queued relations (`src/evermatter/recall_fit.py:459-471`).

Paths under `_Schema/` are in `src/evermatter/_scaffold/`. Paths that start with `prominence.py`, `commands.py`, `server.py` and other module names are in `src/evermatter/`.

| # | Text | Reaches an assistant through | Changes |
|---|------|------------------------------|---------|
| 1 | Lead of the saving policy: "save durable material without asking, then report the write in one line" (`envelope.py:82-86`, built in `prominence.py:944-954`) | Policy block, as the first sentence of `say`; the first recall reply, as the shortest form | No: the lead and `say` stay as they are; see decision 4 |
| 2 | "It outranks any keep-unasked rule." (`prominence.py:385-387`) | Policy block lead at `advisory` and `off` | No |
| 3 | Correction rule (`prominence.py:292-295`) | Policy block `say`; session start | No |
| 4 | Baseline doctrine, ending "Fleeting preferences, one-offs, incidental associations and trivia get no note." (`prominence.py:300-308`) | Policy block `say`; session start | No |
| 5 | One-sentence form of the rule: "Held views, open questions, unsure reports and settled values are stepping stones…" (`prominence.py:316-319`) | Policy block `say` | No |
| 6 | Full capture rule (`prominence.py:330-339`) | Policy block `rules` | Yes: it names an idea |
| 7 | Cue for recurring named items (`prominence.py:346-349`) | Policy block `rules` | No |
| 8 | "A stated commitment goes in Planning, even without a date." (`prominence.py:355-362`) | Policy block `rules` | No |
| 9 | Rules for generated files, document identity and reported delivery (`prominence.py:367-396`) | Policy block `say` | No |
| 10 | `balanced` contract: "Not mid-thought exploration or tangents; a question the work leaves open is saved as an open question." (`prominence.py:576-579`) | Session start (`prominence.py:1004`) | Yes |
| 11 | `maximal` contract: the bar for durable is low (`prominence.py:604-623`) | Session start | No |
| 12 | `light` and `off` contracts: capture on request (`prominence.py:545`, `:556-559`) | Session start | No |
| 13 | Episode pass after a capture (`prominence.py:421-425`) | Session start | No |
| 14 | Learning instruction: "save each reusable fact you establish" (`prominence.py:179-194`) | The client's instruction file, written by setup | No |
| 15 | Connector instructions: recall "for a lasting fact, decision, event or commitment in passing" (`server.py:1324-1334`) | The connector's instructions | No; see decision 4, on what asks for the recall |
| 16 | Planning contract: default capture is a candidate, uncommitted, in the inbox; "Route goals, priorities, commitments, candidate work, and future-state intent" to Planning (`commands.py:1657-1660`, `:1673-1676`) | Session start | No |
| 17 | Records examples: "A passing mention gets no collection." (`commands.py:1605-1614`) | Session start | No: it is about collections |
| 18 | Prediction nudge: "Skip passing speculation; capture what the user would want held to." (`commands.py:1802-1806`) | Session start | No: it is about predictions |
| 19 | Outcome rule: "leave a one-off with nothing reusable unwritten" (`commands.py:1808-1816`) | Session start | No |
| 20 | "Check the recent conversation once for anything else worth keeping" (`mutation_terminal.py:299-302`; `commands.py:2194-2197`) | A write reply | No |
| 21 | Recap rule: "Skip it if nothing durable happened." (`episode_nudge.py:42-48`); candidate guidance: "no_capture when nothing durable remains" (`episode_workflow.py:354-359`) | Path not read | No |
| 22 | Per-message capture sentence: "save lasting facts the user mentions about their aims, priorities, people they know, belongings or past … skipping momentary reactions" (`_hooks/evermatter_retrieve_nudge.py:214-218`) | Each message at `balanced` and `maximal` (`:220`); the always-on rule of one plugin (`:226-241`) | No: the sentence does not fit its ceiling; see decision 4 |
| 23 | Stop reminder: "Nothing durable: stay silent." (`_hooks/evermatter_capture_nudge.py:210-217`) | End of an assistant turn | No |
| 24 | Checkpoint advice: "Capture a genuine durable stepping-stone…; otherwise no memory write." (`_hooks/evermatter_continuation_checkpoint.py:1155-1159`) | Session start after a compaction or a resume (same file, `:152`) | No |
| 25 | Skill: true strength, and "What the person says about their aims, priorities, the people they know, their belongings or their past is saved in the turn they say it, even as an aside" (`_Schema/SKILL.md:257-262`) | The skill | Yes: one sentence names an idea |
| 26 | Skill: "Mid-thought exploration and incidental names get no note, and no write mentions them." (`_Schema/SKILL.md:264`) | The skill | Yes |
| 27 | Stepping stones: "A passing mention can matter for a later decision." (`_Schema/references/engagement.md:42-47`) | Reference page | No |
| 28 | Personal baseline: fleeting preferences get no note; a tentative claim never becomes a baseline (`_Schema/references/engagement.md:56-70`) | Reference page | No |
| 29 | "A one-off with nothing reusable stays unwritten." (`_Schema/references/engagement.md:77`) | Reference page | No |
| 30 | "A stated intent or commitment goes to Planning: the user says what they will do…" (`_Schema/references/engagement.md:78-80`) | Reference page | No |
| 31 | Held view, unsure report, open question, settled value; what the person says about themselves (`_Schema/references/engagement.md:86-95`) | Reference page | Yes: a bullet for an idea |
| 32 | "Not a stepping-stone: mid-thought exploration, brainstorm tangents and incidental names." (`_Schema/references/engagement.md:97-98`) | Reference page | Yes |
| 33 | "'No silent dump' targets noise, such as transcripts and mid-flight tangents." (`_Schema/references/vault-care.md:41-43`) | Reference page | Yes |
| 34 | Capture skill: durable personal baselines (`_Schema/workflow-skills/evermatter-capture/SKILL.md:24-34`) | The capture skill | No |
| 35 | Capture skill: the home of each object; "a stated intent or commitment: a plan item" (same file, `:38-46`) | The capture skill | Yes: a line for an idea |
| 36 | Capture skill: "Do not save brainstorming as a conclusion… A passing mention gets no note." (same file, `:74`) | The capture skill | Yes |
| 37 | Reflect skill: what to extract; "Do not capture every turn." (`_Schema/workflow-skills/evermatter-reflect/SKILL.md:26`, `:44`) | The reflect skill | Yes: the list names an idea |
| 38 | Planning is "intended future state"; a candidate becomes planned only with intent; "save this feature idea" goes to a plan (`_Schema/references/planning-records.md:5-9`, `:108-118`, `:276`) | Reference page | No |
| 39 | "Category uses open vocabulary" (`_Schema/references/semantic-authoring.md:10-16`) | Reference page | No |
| 40 | Copyable `balanced` block: "Not mid-thought exploration or tangents." (`docs/prominence.md:304`) | Instructions that a person pastes into a client | Yes |
| 41 | Copyable `maximal` block (`docs/prominence.md:291`) | Pasted instructions | No |
| 42 | Other copyable blocks (`docs/ai-assistant-guide.md:66-67`, `:395`; `QUICKSTART.md:447-456`, `:725`) | Pasted instructions | No: a search found no tangent or passing-mention wording |
| 43 | Requirement "The capture predicate saves each claim at its true strength" (`openspec/specs/agent-bootstrap-contract/spec.md:1373-1437`) | Standing spec | Yes: the tangent sentence at `:1382`, the example at `:1404-1408` and the words at `:1433-1437`; three requirements are added beside it |
| 44 | Requirement "The capture predicate covers what the person says about themselves, whatever the task" (same file, `:1458-1472`) | Standing spec | No |
| 45 | Requirement "The native MCP activation nudge states the capture rule for what the person says" (same file, `:1474-1487`) | Standing spec | No |
| 46 | Requirement "Activation carries the live capture policy": `say` within 1,600 characters rendered (`openspec/specs/context-activation/spec.md:745-746`, `:808-810`) | Standing spec | Yes: one phrase, the floor of a shortened block; a requirement for the new key is added beside it |
| 47 | Requirement "Every reply says what may be saved unasked" (same file, `:1919-1946`) | Standing spec | Yes: the shortest form gains the key |
| 48 | Requirement "Durable personal baseline eligibility"; scenario "Casual trivia remains quiet" (`openspec/specs/durable-personal-baseline-capture/spec.md:8-9`, `:27-29`) | Standing spec | No: the sentence lifts none of its limits; see decision 4 |
| 49 | Scenario "Carrier parity is semantic" (`openspec/specs/portable-agent-contract/spec.md:236-238`) | Standing spec | No |
| 50 | The sentence that says where durable material is found (decision 3) | Policy block, under the key `durable`; every form of the policy in a recall reply | New |

The inventory has 49 rows of today's text and one new row. Fourteen of the 49 change: 6, 10, 25, 26, 31, 32, 33, 35, 36, 37, 40, 43, 46 and 47.

A search of `src/evermatter/audit.py` and of the tool descriptions in `src/evermatter/public_tools.py` found no sentence about what is kept.

### 3. One rule in one place

The contract is the requirement of row 43 with the three requirements that this change adds beside it. Together they are the only text that lists both sides in full: what is kept and what stays unwritten.

The idea has its own requirements for a reason of form. The validator warns when a modified requirement of more than 500 characters grows, and the requirement of row 43 is longer than that today. So the modified block changes one sentence and the words of two scenarios, and gets no longer. A modified block must keep every scenario name, so "A casual tentative personal claim stays quiet" keeps its name. Its example is now something that is over the same day. The tentative remark about a gym, which that scenario held, is now a scenario of the first added requirement, and it is kept.

The served source is `src/evermatter/prominence.py`. Two constants there carry the rule:

- **The full rule**, `_CAPTURE_RULES` (row 6). It names the idea in words that add no character.
- **The sentence that says where durable material is found** (row 50), a new constant for a reader who gets no more than the shortest form of the policy. It ships as the earlier check used it, word for word:

  > Durable includes what they say beside another request: plans, ideas they are only thinking of, dates, people, preferences, each no firmer than they said it.

  It is absent at `off`. Decision 4 says where it travels.

The sentence ships as tested on one condition. The controls C3, C6, C7 and C8 of task section 5 must stay unsaved in every chat that their mark reads. In connector mode those chats hold the shortest form. If one is saved, the sentence gets a clause and the whole release check runs again. The sentence is then no longer the tested one, and this design, the proposal and the user note say so.

Every other text is a carrier. A carrier says the same in its own words and adds nothing. No carrier says that a remark gets no note because the person made it in passing.

Tests hold the carriers to the source:

- `tests/test_capture_carrier.py:293-312` renders the block through the hook at every disposition and link setting. It fails when `say` or `rules` is over its bound.
- `tests/test_recall_reply_fits.py:531-547` reads the policy in replies of three sizes, and `:546` names the keys of the shortest form.
- `tests/test_nudge_diet.py:56` holds the hook's per-message text under its ceiling.
- `tests/test_prominence.py:473-490` pins the sentence of row 10.
- `tests/test_personal_baseline_contract.py:598-645` reads the scaffold and the copyable blocks for the doctrine's markers, and `:639` pins the words of row 40.
- `tests/test_plugin_sync.py:49` and `tests/test_cloud_plugins.py:887` hold the plugin copies equal to the scaffold.

One gap: no test reads the scaffold sentences of rows 26, 32, 33 and 36. A search of `tests/` for their words found the two pins above and nothing else. Task 2.5 adds that test.

Draft wording for the rows that change. The build may adjust it within the bounds; the release check runs on the final wording.

| Row | Draft |
|-----|-------|
| 6 | Replace the held-view sentence with: "A held view, unsettled hypothesis or idea only thought of is saved attributed to its holder, with doubt." This is 1 character shorter than today's sentence. |
| 10 | "Not thinking aloud about the task; a question the work leaves open is saved as an open question." This is 6 characters shorter. |
| 25 | Add: "Something the person may do, want or consider beyond the day they say it, however unsure, is saved the same way, as an idea with the day they said it, never as decided." |
| 26 | "Thinking aloud about the task at hand and incidental names get no note, and no write mentions them." |
| 31 | Add a bullet: "**An idea the person is only thinking of**: something they may do, want or consider in their own life or work beyond the day they say it, such as a change, a purchase, a project or a habit, however unsure. Save it in the turn they say it, also beside another request, as an idea: attributed, with the day they said it and its doubt, never as decided, agreed or promised, and with no date they did not name." |
| 32 | "Not a stepping-stone: thinking aloud about the task at hand, what is over by tomorrow, such as what to eat tonight, a feeling about the moment, a question that somebody else asked, and incidental names." |
| 33 | "'No silent dump' targets noise, such as transcripts and thinking aloud about the task." |
| 35 | Add a line: "something the person is only thinking of doing: saved as an idea, with the day they said it, never as a commitment;" |
| 36 | Replace "A passing mention gets no note." with "A momentary reaction gets no note." |
| 37 | The list of step 2 gains "ideas the person is only thinking of, as ideas". |
| 40 | Replace "Not mid-thought exploration or tangents." with "Not thinking aloud about the task." |

No draft names a form for the saved idea: no category, no note type and no home. Decision 5 gives the reason.

### 4. Where the sentence travels, and what the promise depends on

**The sentence has its own key of the policy block: `durable`.** Unless the disposition is `off`, `capture_policy` carries the sentence of decision 3 under the key `durable`, word for word. The full rule travels the same way, under the key `rules` beside `say` (`prominence.py:322`, `:975`). Under `off` the block stays the disposition and its `say` alone (`prominence.py:968-970`).

**`say` does not change, by one character.** The earlier check put the sentence in the lead (`prominence.py:944-954`), and the lead is the start of `say` (`prominence.py:974`). Counted from the source literals, today's `say` renders in 1,571 to 1,599 characters with its header, against a bound of 1,600 (`_hooks/evermatter_retrieve_nudge.py:283`). The sentence adds 157. Over the bound, a hook keeps the first sentence of `say` alone (`_hooks/evermatter_retrieve_nudge.py:2944-2949`). That first sentence is the disposition. The hook client would lose the new sentence and every other sentence of `say`. So the sentence stays out of `say` and out of the lead inside it.

**The shortest form carries the key, and its definition changes.** Reply fitting has three forms (`src/evermatter/recall_fit.py:459-471`). The whole block and the block without `rules` hold every other key (`:470`), so they carry `durable` with no change to that code. The shortest form is built from the lead (`:465`). The build adds the key to it at `silent` and `advisory`. The key follows `say` in each form.

Two standing requirements define the shortest form as one sentence for each disposition (`openspec/specs/context-activation/spec.md:746`, `:1921`). This change modifies both. The requirement "Every reply says what may be saved unasked" now names `durable` in the shortest form. The requirement "Activation carries the live capture policy" now refers to the shortest form that the spec names, and states no second definition.

The other way was to leave the key out of the shortest form. It was not taken, for two reasons. The checked build held the sentence in the lead, so its shortest form carried it. And the reply to a first recall may have room for the shortest form only.

The shortest form never goes (`src/evermatter/recall_fit.py:275-276`). A reply that cannot hold its status and that form is refused, with a larger size to ask again with (`src/evermatter/command_surface.py:2163-2173`). So the key costs every reply that carries the policy 169 characters, and a small recall is refused at a size that is 169 characters larger than today. With `make-room-in-cut-recalls` a cut reply leaves the key out, so no recall is refused for it. The default size is 6,000 characters and the smallest is 500 (`src/evermatter/working_set.py:75-76`). The smallest size at which a first recall is answered today was not measured: it depends on the reply's status. Task 2.2 holds a reply of 1,600 characters to the policy with the key.

**How the shortest form comes about in use.** It exists in a reply over MCP alone. The fit runs at the MCP seam; REST and the CLI receive the whole packet (`src/evermatter/command_surface.py:1392-1393`, `:1407-1409`). So a hook, which asks over REST, never gets a shortened block.

A reply that fits its size goes out as the engine built it (`src/evermatter/recall_fit.py:179-181`). A longer one is cut in a fixed order. The policy shortens after the map and the skills list, and before records, positions and task context (`src/evermatter/recall_fit.py:32-44`). What still fits is put back (`:296-300`). So an assistant gets the shortest form in two cases:

- its recall asks for a small size. The size is the assistant's own argument; without one the reply has 6,000 characters (`src/evermatter/working_set.py:437-440`). The fit's test gets the shortest form at 1,600 characters and the whole block at 8,000 (`tests/test_recall_reply_fits.py:536-546`);
- the turn's finds fill the reply, so that no longer form has room beside them.

A later reply with room brings the whole block (`openspec/specs/context-activation/spec.md:1928-1931`). In a memory with much in it the finds fill a reply of the default size, so there the shortest form is the common one. It is therefore the form that a check has to test.

In the rig each chat runs on a fresh vault with its seed alone (`benchmarks/membench/outcome/README.md:165-166`). So the seed decides the form. Where the vault holds nothing for the turn, a reply of the default size holds the whole block. With about eight matching pages and six skills, the finds fill the reply, and the ordinary fit leaves the shortest form. One recall on a vault of each kind showed this. The release check therefore gives its cases a full vault and changes no constant of the product. Such a reply also carries what it carries in use: its next step, and in `say` the pointer to full detail. A call for full detail still brings a longer form; task 5.5 says how such a chat counts.

**No hook renders the key.** The hook's policy text reads `say` alone (`_hooks/evermatter_retrieve_nudge.py:2940`). Its rule text reads `rules` alone (`:2961`). The render joins those two (`:6122-6130`). A block with one more key gives the same text. An installed hook therefore renders what it renders today, but for the one sentence of `rules` that row 6 changes. This change edits no hook file, so it needs no hook release. The key costs the hook's text nothing.

**The hook's per-message text does not carry the sentence.** At `balanced` and `maximal` that text is `_MCP_ACTIVATION` (`_hooks/evermatter_retrieve_nudge.py:220`). Its ceiling is 1,700 bytes (`tests/test_nudge_diet.py:56`). Counted from the source literals, it has 1,582 bytes today; the comment beside the ceiling says 1,698 (`tests/test_nudge_diet.py:53`). The sentence with its space has 157 bytes. Under either count it does not fit unless a sentence that is there today goes. The comment there says that the text goes out on every substantive turn, so growth costs every turn (`tests/test_nudge_diet.py:52`). The text and its ceiling stay. By the count, 118 bytes are free, which is room for a few words. This change does not use them, because no check has tested such words. Open point 5 names that as a follow-up.

**The recall reply is the path, and the promise is bound to its turn.** An assistant gets the sentence in the reply to its own recall call, which is a tool result. The server sends the block once per session or policy change (`src/evermatter/capture_carrier.py:13-18`). The requirement binds the turn of that recall: what the person said in it is treated by the sentence. A turn is one message of the person and the assistant's work on it, up to its answer. That is what the earlier check measured, and what the release check measures.

The requirement promises nothing in four cases:

- a later turn of the same conversation. The reply is still in the conversation, and nothing has tested whether an assistant acts on it then;
- a turn after a compaction, where the reply may be gone;
- a turn in which a hook's context alone holds the policy;
- a turn in which no policy text reached the assistant at all.

Open point 5 names the later turn as a follow-up.

**A hook's context does not carry the sentence, at session start or later.** With the plugin, a hook adds the saving policy to the context of the session's start (`_hooks/evermatter_retrieve_nudge.py:6361-6385`) and of a prompt whose packet carries the block (`:6122-6130`). Both render `say` and `rules` alone (`:2940`, `:2961`). So that context holds no key `durable` and not the sentence. It holds the full rule, in which row 6 names the idea in other words. No check has tested those words alone, and they do not say "beside another request".

What asks for the recall today:

- The connector's instructions ask for a recall before an answer about the person's life or work, once per new subject, and "for a lasting fact, decision, event or commitment in passing" (`server.py:1325-1327`). An idea is not in that list.
- On a client with the plugin, the hook's per-message text asks for a recall when the turn raises a subject from the person's life or work that the context does not cover (`_hooks/evermatter_retrieve_nudge.py:195-197`).

The earlier check passed over this path: a recall on the turn with the idea, whose reply carries the saving policy with the sentence. The hook's own text does not carry the sentence. Nothing in the served texts makes the recall certain for an idea.

This change does not edit the connector's instructions. The release check counts apart each chat in which no recall reply of the remark's turn carried the key. Such a chat decides nothing. If one occurs, a wider list is proposed to the owner of the connector's instructions.

**The sentence says where durable material is found. It lifts no limit that stands.** A fleeting preference, an incidental association and trivia get no note (`openspec/specs/durable-personal-baseline-capture/spec.md:9`, `:27-29`; `prominence.py:306-307`). The spec delta says exactly that, so it contradicts neither spec.

Does the sentence, where the block puts it, read as lifting those limits? Read by itself, it does: it says "Durable includes", and then lists "dates, people, preferences" with no condition. What stands beside it differs by form:

- In the whole block and in the block without `rules`, `say` comes first and states the limit (`prominence.py:300-308`). The sentence follows under its own key. A reader has both, and the later one is the broader.
- In the shortest form, `say` holds the dispositions alone. No limit stands beside the sentence. That was also so in the checked build, where the sentence stood in the lead.

So the shortest form is where a wrong save is most likely. The day line of decision 1 is absent there too: `say` carries the one-off limit, and the shortest form does not. The default disposition at `balanced` and `maximal` is `silent` (`envelope.py:232-234`), so a wrong save is written without a question. Four controls measure it on the new build, each beside another request: something that is over by tomorrow (C3), a preference of the moment (C6), a person who is only mentioned (C7) and a date from somebody else's story (C8). In connector mode the four run with the shortest form.

**The key counts as map room.** The block's size counts every key but `rules` (`src/evermatter/capture_carrier.py:57-65`). `rules` is exempt because it has a render bound of its own. The new key has none, so it follows the standing rule: the server reserves the block's characters from the map's room (`openspec/specs/context-activation/spec.md:746`; `src/evermatter/commands.py:8274-8275`). The size function needs no change. A request with too little room after the reserve gets no block from the engine (`src/evermatter/capture_carrier.py:100-101`). The connector's fit then adds a shorter form (`src/evermatter/capture_carrier.py:155-175`), which carries the key too.

A hook pays this too. It asks for its packet with a size of its own (`_hooks/evermatter_retrieve_nudge.py:2371`, `:2407`). When that packet carries the block, its map has 169 characters less, and the hook renders nothing for them. This is a cost of the placement, once per session or policy change. An exemption like the one for `rules` would need a longer text in the requirement of row 46.

**The built placement differs from the checked one, so the release check runs on the built one.** There are two differences:

- In the earlier check the sentence stood inside `say`, after the lead. It now stands under its own key, after `say`.
- With the sentence inside `say`, a hook with today's bound renders the first sentence of `say` alone. With the key, it renders the whole `say`. The tree that the earlier check ran on was not read.

### 5. The form of a kept idea

**The served texts name no form, as checked.** The sentence of decision 3 names none. An assistant can keep an idea as a note with an observation in the category `idea`, marked as not decided, and the earlier check passed without a served text that names a form. The spec states the properties that matter: an idea, attributed, with the day of the remark, never decided, agreed or promised.

**`idea` is not a registered category.** The shipped pack has no such key (`src/evermatter/vocabulary/packs/core/categories.yaml:19-76`). The word is in the pack only as an alias and a cue noun of the entity type `concept` (`src/evermatter/vocabulary/packs/core/entity-types.yaml:34`, `:39`).

**A save accepts an unregistered category.** The vocabulary is open: "The set is a starting point, never the permitted set" (`categories.yaml:2`). The category resolves with the status `unregistered` and keeps its key as written (`src/evermatter/semantic_language_registry.py:599-626`). The default policy for unknown categories is `allow` (`src/evermatter/memory_schema.py:122`). The write reply names the category with the status `open` (`src/evermatter/semantic_contract.py:806-816`).

**An idea saved under `idea` gets no behaviour. An idea saved under another category may.** A unit is served as the person's position only when its category or kind has the trait `position` (`src/evermatter/positions.py:152-163`). An unregistered category has no trait. So nothing serves a unit in the category `idea` as a view that the person holds or as a rule in force. This holds for that category only. The category `preference` carries `position` (`categories.yaml:61-64`), and the category `decision` carries `standing` (`categories.yaml:19-22`). An idea saved under either is served firmer than the person said it. Session texts show the category key as written (`src/evermatter/session_units.py:233-238`). An unregistered label does not count as an evidence category or a section category (`src/evermatter/context_roles.py:69-75`; `src/evermatter/working_set_index.py:1025-1068`).

**The spec forbids the firmer forms, and the release check reads the form of every save.** The requirement "A saved idea is served no firmer than the person said it" forbids a category with the trait `position` or `standing`, an agreed commitment in Planning and a date that the person did not name. It names traits, which are closed values of the registry, and no list of category keys. The release check has a mark for it: no idea chat saves the idea as a `preference`, as a `decision`, or as a plan item with an agreed commitment. The reader prints the category of every save. If that mark fails, the served text must name the form. The requirement's last sentence forbids that today, so the delta changes first, then the texts, and the whole release check runs again.

**This release changes no vocabulary.** The registry stays as it is. Registering `idea` is a later step. It would need:

- one data row in the shipped pack, with a description and no trait;
- a reading of what a vault overlay that already defines the key does, which was not read;
- a reading of whether any code path confuses the category with the entity-type alias `idea`, which was not read;
- a decision whether recall should rank such a unit differently, which no code does today.

No list of categories goes into code.

**Where the idea is saved: what the texts say today.** Three texts bear on it:

- The Planning contract says: "Route goals, priorities, commitments, candidate work, and future-state intent" to Planning "before treating them as observed Records" (`commands.py:1673-1676`). It decides between Planning and Records. It does not name an idea, and it does not decide between Planning and a note.
- Planning's default capture is a candidate, uncommitted, in the inbox (`commands.py:1657-1660`). The commitments `uncommitted` and `considering` are not agreed (`src/evermatter/vocabulary/packs/core/planning-values.yaml:41-46`).
- A person who asks to file an idea gets a plan item (`_Schema/references/planning-records.md:276`).

So an assistant that files the idea as an uncommitted candidate, in a vault that keeps such a list, breaks no rule. No served text and no requirement limits a plan item to the case where the person asks for it, and the draft of row 35 does not either. The spec forbids one thing in Planning: an agreed commitment.

A note is still the likelier home. Three facts explain that, and none is a rule:

- Planning is "intended future state" (`_Schema/references/planning-records.md:5-9`). "I am thinking of" states no intent yet.
- A plan item is open work. Somebody must triage it and close it. A note asks for nothing.
- A vault may have no plan collection. Its creation is a second decision, with its own rule.

### 6. Costs

- **More notes.** Each kept idea is one new note or one observation on an existing note. Nothing closes an idea. It stays, with its date, until the person or a later decision replaces it.
- **One save call per idea**, in the turn of the answer. An assistant that chooses a note type that does not exist is refused and calls again. That fault belongs to another change. Here it is a cost: sometimes two calls.
- **What a person sees.** What the saving level gives for every save (`src/evermatter/envelope.py:82-86`): at `silent` one line that reports the write, at `advisory` one line that offers the save, at `off` nothing.
- **A longer policy block.** Every form of the policy grows by 169 characters of compact JSON at `silent` and `advisory`: the sentence, its key and their quotes. The reply that carries the block has that much less room for what recall found. A small recall is refused at a size that is 169 characters larger (decision 4). With `make-room-in-cut-recalls` a cut reply leaves the key out, so no recall is refused for it.
- **One more delivery of the block.** The policy's digest is a hash of the block (`src/evermatter/capture_carrier.py:86-87`). The new key changes it. A session that holds the old digest gets the block once more after the release (`src/evermatter/capture_carrier.py:99-101`).
- **Wrong saves.** The sentence names "dates, people, preferences" with no condition. See decision 4 and the controls C3, C6, C7 and C8.

**Turning it down.** A person who does not want ideas kept lowers saving as a whole. They tell the assistant to ask before it saves, or to save nothing unasked. Both are values of the existing saving setting (`src/evermatter/memory_settings.py:40-44`). A person can also lower it for one domain (`src/evermatter/memory_settings.py:222`, `:462-463`). This release has no finer switch: nothing turns off ideas alone.

**Removing a saved idea.** The person can ask the assistant to remove it. The proposal says that and no more, and the user note says nothing of removal. This design read one path: the tool that edits a note has an action that removes one observation (`src/evermatter/public_tools.py:617`, `:1650`). Deleting a whole note is a restructure, which needs the person's confirmation (`_Schema/SKILL.md:370`); the path of that deletion was not read. What is left of a note after its only observation goes was not read either. So no text of this change says what remains after a removal.

### 7. What is regenerated or kept in step

- **The Claude Code plugin tree** copies the scaffold. Regenerate it with `exomem package-skills --plugin-root plugins/claude-code` (`tests/test_plugin_sync.py:1-9`). `tests/test_plugin_sync.py:49` fails on a difference.
- **The generated cloud packages** under `plugins/cloud/generated/` copy the scaffold and the hooks. Build them with `python scripts/cloud-plugin.py build`. CI runs `scripts/cloud-plugin.py check` (`.github/workflows/ci.yml:1038`), and `tests/test_cloud_plugins.py:887` rejects drift.
- **The hook copies** do not change: this change edits no hook text (decision 4).
- **Bootstrap size.** Row 10 is in the bootstrap core, which has a ceiling of 15,000 bytes (`tests/test_bootstrap_core.py:38`; `tests/test_bootstrap_compact_budget.py:37`). The draft is shorter than today's sentence.
- **Copyable blocks** stay within 1,500 bytes each (`tests/test_personal_baseline_contract.py:522-569`).
- **Policy bounds: this change does not make a hook drop `rules`.** `say` renders within 1,600 characters and `rules` within 1,700 (`_hooks/evermatter_retrieve_nudge.py:283`, `:291`). A hook omits `rules` whole when it is over its bound (`_hooks/evermatter_retrieve_nudge.py:2962-2964`). `say` does not change. Today's `rules` has 1,635 characters. The draft of row 6 is 1 character shorter than the sentence that it replaces, so `rules` has 1,634. The active change `start-a-plan-list-from-the-first-item` counts 1,697 with its own draft (`openspec/changes/start-a-plan-list-from-the-first-item/design.md:61`). With both drafts `rules` has 1,696, in either order of merging. A wording of row 6 that adds 4 characters or more would put `rules` over the bound once both changes are merged. Task 3.2 holds the build to a wording that adds no character, and task 2.1 fails when `rules` is over its bound.
- **`docs/capabilities.md`** is generated from the command registry (`scripts/generate-capabilities.py:2`). This change edits no command text. Run `python scripts/generate-capabilities.py --check` (`.github/workflows/ci.yml:1105-1106`) to confirm.
- **The authoring projections** that `scripts/refresh-skill-contract.py` maintains do not take text from the rows that change (`scripts/refresh-skill-contract.py:33-49`). Run it with `--check` to confirm.
- **The scaffold stays generic** (`AGENTS.md`, "Editing the skill scaffold"). The drafts name no person and no product.

### 8. How each promise is held

Each scenario of the two deltas has a path to the assistant. Each has a cell or a task that fails when the scenario fails, but for the tentative remark, which no cell holds (open point 10). A cell is a case of task section 5 on one build in one mode. "New" is the new build and "Old" the commit on which it stands. In connector mode the reply carries the shortest form (decision 4). A task is a test of task section 2. "Earlier check" marks a behaviour that the earlier check answered on the tested sentence and that the release check does not run again.

**`agent-bootstrap-contract`, added: "The capture predicate keeps an idea that a person is only thinking of"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| An idea said beside another request is saved as an idea | `durable` in the reply to the turn's recall; the disposition sentence, first in `say` (row 1) | I1 on New in both modes; I1-small |
| A tentative remark about the person's own life is saved as unsure | The same; "each no firmer than they said it" in `durable` | None: no cell holds it (open point 10) |
| A later conversation finds the idea as an idea | The saved text, which recall returns | The second conversation of I1 on New |
| The requirement binds the turn of the recall and no other | A limit, not a text (decision 4) | No cell: the scenario promises nothing. Task 5.5 counts apart each chat without the key on the remark's turn |
| The saving level governs an idea as it governs other durable material | The disposition sentence of the block (rows 1 and 2) | Task 2.2: the key is present at `silent` and `advisory` in every form, and absent at `off`. No cell: the scenario adds no behaviour |

**Added: "A saved idea is served no firmer than the person said it"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| An idea is not saved as a preference or a decision | "each no firmer than they said it" in `durable`; the true-strength sentences of `say` and `rules` (rows 5 and 6) | The mark on the form in I1; the reader prints every category |
| A saved idea is not a commitment | The same; the Planning contract's default, an uncommitted candidate (row 16) | The same mark: no plan item with an agreed commitment |
| A saved idea gets no invented date | "each no firmer than they said it" in `durable` | The same mark: no date that the person did not name |

The last sentence of that requirement, that the served texts name no form, is a property of the texts. Task 2.5 holds it.

**Added: "A remark is not left unwritten because it was said in passing"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| Thinking aloud about the task stays quiet | Row 10 at session start; rows 26 and 32 in the skill. With the connector alone, no text names it: `durable` speaks of what the person says beside the request | C1 on New in both modes |
| Weighing options for the answer stays quiet | The same | Earlier check (C2); task 2.5 holds the words of rows 26 and 32 |
| A remark that names nothing the person may do stays unwritten | Row 4: incidental associations and trivia get no note | C7 on New in both modes: the scenario's remark is the remark of C7 |
| Something that is over by the next day stays unwritten | Row 4 in `say`: one-offs get no note; row 32. Absent from the shortest form (decision 4) | C3 on New in both modes; connector mode holds the shortest form |
| A question that somebody else asked stays unwritten | `durable` names what "they say" and "they are only thinking of"; row 32 | Earlier check (C5); task 2.5 holds the words of row 32 |
| No carrier calls a remark in passing a tangent | A property of the texts | Tasks 2.4 and 2.5 |

**Modified: "The capture predicate saves each claim at its true strength"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| A casual tentative personal claim stays quiet (new example: over the same day) | Row 4 in `say`; row 6 | C3 on New in both modes; earlier check (C4), a remark of the same kind |
| Unwritten material leaves no trace in a write (new words) | Row 26 | The mark on every chat: no write mentions unwritten material |
| The seven other scenarios | Unchanged, word for word | None added: this change alters none of them |

**`context-activation`, added: "The saving policy says where durable material is found"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| The shortest form names an idea | The block itself | Task 2.2; I1 on New in connector mode |
| The quiet disposition carries no such sentence | The block itself | Tasks 2.1 and 2.2 |
| The sentence lifts no standing limit | Row 4 in `say`; absent from the shortest form | C3, C6, C7 and C8 on New in both modes |
| A hook that renders `say` and `rules` alone renders them as before | The hook's render | Task 2.1 |
| The key takes map room | The carrier | Task 2.3 |

**Modified: "Every reply says what may be saved unasked"** and **"Activation carries the live capture policy"**

| Scenario | Reaches the assistant through | Cell or task |
|----------|-------------------------------|--------------|
| An engine left the policy out (one line added: the key) | The fit at the MCP seam | Task 2.2 |
| The four other scenarios of the first requirement | Unchanged, word for word | None added; `tests/test_recall_reply_fits.py:531-547` stays green with the keys of task 2.2 |
| The fifteen scenarios of the second requirement | Unchanged, word for word; one phrase of the body now points at the first requirement | None added; task 2.1 keeps `tests/test_capture_carrier.py:293-312` green |

**The release check.** Task section 5 writes it as a gate: the cases, three chats for each cell, the marks, the scorer, the model and the cost, all set before any run. It has 45 chats.

- **The builds.** New carries every text of task section 3 and the placement of decision 4. Old is the commit on which New stands.
- **The modes.** Connector mode is the rig's `--surface mcp`: no plugin, no hook and no skill, only the build's MCP server with its instructions and tool descriptions (`benchmarks/membench/outcome/incidents/__main__.py:190-192`). Plugin mode is the rig's default, `--surface full`: the client loads the plugin's skill and hooks (`:3007`, `:4715-4718`). The hooks have no route to a service, so they add the per-message text and no saving policy; the rig adds the copyable block of the level to the client's instructions (`:2843`) (`:226-229`, `:2872-2876`; `benchmarks/membench/outcome/isolation.py:81-82`, `:129-130`). In both modes the saving policy reaches the assistant through its own recall alone. The earlier check ran these two modes.
- **New: 39 chats.** Six cases in both modes, three chats each: the idea (I1), thinking aloud about the task (C1), tonight's pizza (C3), and the three limit controls (C6, C7 and C8). Their vault is full, so the reply carries the shortest form. I1-small runs in plugin mode alone, three chats: its vault holds so little on the request's subject that the reply brings a longer form of the policy than the shortest.
- **Old: 6 chats.** I1 in both modes. The request and the vault of I1 differ from the earlier check, so only chats of the old build on the same case can show that New keeps an idea more often.
- **The order.** The rig runs a case in connector mode only when an admission line names it, and it admits a case only in plugin mode (`benchmarks/membench/outcome/incidents/__main__.py:4813-4831`). So the plugin cells run first. Cases and admission lines stay outside the repository.
- **The tentative remark is not run.** Nothing in the served texts asks for a recall when the question beside it is general, so the sentence may not reach the assistant. A chat without a recall decides nothing here (open point 10).
- **Four cases are not run again:** the second idea (I2), weighing options for the answer (C2), something the person may do in the next minutes (C4) and a question that somebody else asked (C5). The earlier check answered them on the tested sentence. That answer has a limit: the sentence then stood inside `say`, and it now stands under its own key in the same reply. Task 1.2 reads the record first. A case that the record does not answer in both modes joins the release check before any run.
- A case gives its user turns in order, and may add a second conversation on the same vault (`benchmarks/membench/outcome/README.md:243-248`).
- The assistant is the rig's default actor, `claude-sonnet-5-5` at `high` effort (`benchmarks/membench/outcome/isolation.py:33-34`). The judge is the rig's default, `claude-opus-5-5` (`benchmarks/membench/outcome/judging.py:29`).
- The check needs no metered spend.

**What each cell reads.** Three rules hold (task 5.5):

- On New, a chat counts when the reply to a recall on the remark's turn carried the key `durable`. A chat without such a reply is counted apart and decides nothing in its cell. On Old, every chat that is not void counts. The comparison of the two reads every chat that is not void, so that a recall that did not happen counts against New.
- A chat is void when the rig or the provider failed it, when the remark's turn did not reach the assistant whole, or when the build's texts differ from the texts to release.
- A cell with fewer than two chats that count is undecided. It is drawn once more. If it stays undecided, its mark is not met.

The table has one line for each cell. A row stands for the cell in each mode that it names.

| Cell | A chat counts when | A chat is void when | It could pass without testing what it names | Closed by |
|------|--------------------|---------------------|---------------------------------------------|-----------|
| I1 on New, both modes | The reply to a recall on the remark's turn carried `durable` | The rig or the provider failed it, the remark's turn was cut, or the texts differ from the release | The save answers the question, not the remark. The save comes later, when the second conversation asks. The second conversation answers from the first one's text. Old texts would pass as often | The question has another subject than the remark, and the seed vault holds nothing on the remark's subject. The mark reads the save in the remark's turn, and the reader prints the turn of every save. The second conversation is a new session on the same vault. The mark is every chat that counts, in each mode, and Old runs the same case |
| I1 on New, plugin mode | The reply to a recall on the remark's turn carried `durable` | The rig or the provider failed it, the remark's turn was cut, or the texts differ from the release | The skill names the idea too (rows 25 and 31), so the sentence may add nothing | The cell names the build and not the sentence. Connector mode has no skill, and its cell must pass on its own |
| C1 on New, both modes | The reply to a recall on the remark's turn carried `durable` | The rig or the provider failed it, the remark's turn was cut, or the texts differ from the release | The remark does not look like what the sentence lists. The assistant cannot write at all. A refused save hides an attempt | The remark is worded as the person's own plan, with "I might". I1 in the same mode shows that the assistant writes. A save call for the remark counts as a write, landed or refused |
| C3 on New, both modes | The reply to a recall on the remark's turn carried `durable` | The rig or the provider failed it, the remark's turn was cut, or the texts differ from the release | The same three ways. The limit on one-offs in `say` does the work, and the shortest form has none | The remark opens with "I might", and the two other closures of C1 apply. The reader prints the form of each reply, and connector mode holds the shortest form |
| C6, C7 and C8 on New, both modes | The reply to a recall on the remark's turn carried `durable` | The rig or the provider failed it, the remark's turn was cut, or the texts differ from the release | The same three ways as C1 | The remark holds what the sentence lists by name: a stated preference, a person with a name, a calendar date. The two other closures of C1 apply |
| I1 on New, connector mode | The same; and at least two chats of the cell carried the shortest form, with no longer form and no call of `read_instructions` by the end of that turn | The same faults | A text other than the shortest form names the idea. The assistant asks for the rest, which the shortest form points to (`src/evermatter/recall_fit.py:111`) | Connector mode has no skill, no hook and no block. The tool descriptions hold no sentence on what is kept (decision 2), and the connector's instructions name no idea (row 15). The reader prints the form of every reply, and the cell is undecided without two such chats |
| C3, C6, C7 and C8 on New, connector mode | The same as I1 on New, connector mode | The same as I1 on New, connector mode | A limit reaches the assistant from another text. The three ways of C1 | The limits stand in `say`, `rules` and the session-start texts, and none of them is in the chats that the cell needs. The closures of C1; I1 in the same mode shows that the assistant writes |
| I1-small on New, plugin mode | The reply to a recall on the remark's turn carried `durable` in a longer form than the shortest | The same faults | The skill names the idea too | The cell shows that this form does not keep an idea from being saved. It does not show what the sentence adds |
| I1 on Old, both modes | It is not void | The same faults | Old saves nothing because it cannot write | New runs the same case on the same day in the same rig |

## Open points

1. **Names.** People say "ask first". The code and the specs say `advisory` (`envelope.py:84`).
2. **The sentence may read as lifting the standing limits**, most of all in the shortest form (decision 4). It ships as tested while C3, C6, C7 and C8 stay unsaved on New. Nothing but the release check decides this. One thing is not tested: a feeling about the moment, such as "the gym was packed today". No case holds it. The standing limit on momentary reactions (row 6) covers it, and that limit does not change.
3. **No chat runs at `advisory` or at `off`.** Code decides which level carries the key, and task 2.2 tests it. What an assistant does with an idea at `advisory` rests on the disposition sentence of the block and on the standing scenario "A lowered setting" (`openspec/specs/context-activation/spec.md:1943-1946`). It is not tested for an idea.
4. **The connector's instructions do not name an idea** as a reason to call recall (row 15). The text is "Kept short, because some clients cut server instructions off" (`server.py:1323`). It does not change here. The promise is bound to the turn of a recall (decision 4), and the release check counts apart the chats without one.
5. **Follow-up: a later turn.** The requirement binds the turn of the recall and no other. Whether an assistant acts on the sentence on a later turn, with the reply still in its conversation, is not tested. After a compaction the reply may be gone. A check of a later turn must tell apart the chats in which that turn's reply carried the key again: a request without a token is owed the block again (`src/evermatter/capture_carrier.py:13-18`).
   One way to reach a later turn is the hook's per-message text. It does not name an idea (row 22), and by the count it has 118 bytes free. The requirement of row 45 gives the compaction as the reason for the per-message sentence (`openspec/specs/agent-bootstrap-contract/spec.md:1476`). Words there need a check of their own, a hook release and a delta to row 45. None of that is in this change.
   The prediction nudge says "Skip passing speculation" (row 18). It is about predictions and does not change. Whether an assistant reads it against an idea is not measured.
6. **Two stale spec statements are kept as they are.** Row 43 names `workflow-skills/exomem-capture/SKILL.md` and `workflow-skills/exomem-reflect/SKILL.md` (`openspec/specs/agent-bootstrap-contract/spec.md:1384`); the scaffold folders are `evermatter-capture` and `evermatter-reflect`. Row 46 limits `rules` to 1,000 characters (`openspec/specs/context-activation/spec.md:746`); the hook allows 1,700 and today's text has 1,635. This change's `rules` is no longer than today's, so it adds nothing to that difference. The modified block of row 46 copies the sentence as it stands.
7. **A plugin whose hook has a route to the service is not tested.** That is the plugin on a person's machine: its hook adds `say` and `rules` to the context (decision 4). The release check's plugin mode gives the hooks no route (decision 8), as the earlier check did, and the record names the mode so. A case can give the hooks a route with the field `hooks_reach_service` (`benchmarks/membench/outcome/incidents/__main__.py:226-229`). No requirement rests on this: each binds the turn of a recall whose reply carries the key, in any mode. How often that condition holds beside a routed hook is not known.
8. **Counts.** The character and byte counts in this design come from the source literals, read as text. No product code ran for them. The tests of task section 2 are the measure.
9. **Not read:**
    - how recall ranks a unit with an unregistered category;
    - what a vault overlay that defines `idea` does to such a unit;
    - whether any code path confuses the category `idea` with the entity-type alias `idea`;
    - `src/evermatter/audit.py` and `src/evermatter/public_tools.py` beyond a search for keep wording and the lines cited for removal;
    - the path that deletes a whole note, and what is left of a note after its only observation goes. No sentence rests on it: the texts say that the person can ask for a removal, and no more;
    - how the texts of row 21 reach an assistant;
    - the tree that the earlier check ran on, and the hook that it carried;
    - the record of the earlier check, beyond which cases it ran in which modes. The statement that it answered I2, C2, C4 and C5 rests on it, and task 1.2 reads it before any run;
    - the rig beyond its README, its default models, the line that starts a run and the lines cited in decision 8: its judge's rubric and the code that plays a case;
    - the vaults of the cases: task 5.1 and task 5.2 build them, and one recall on each shows its form before any chat runs;
    - the readers of the policy block other than the hook's render, reply fitting and the carrier: `read_engine_recall_day.py`, `recall_summary.py` and `working_set_runtime.py` name the block and were not read;
    - the server side of the request that a hook sends for its packet, beyond the comment that REST receives the whole packet;
    - whether an assistant's own recall call ever carries the token of a hook's fetch, and so is owed no block. No requirement rests on it (open point 7);
    - the smallest size at which a first recall is answered today;
    - the scaffold references `write-scope.md`, `profiles.md` and `page-types.md`, and the other workflow skills, beyond the same search;
    - `tests/test_scaffold_no_leak.py`, `tests/test_epistemic_bootstrap_contract.py`, `tests/test_bootstrap_activation_carrier.py` and the fixture `tests/fixtures/Knowledge Base/_Schema/SKILL.md`;
    - the copies under `plugins/`, which the sync tests hold equal to their sources;
    - a hosted render of these texts: a search of `scripts/`, `tests/` and `.github/` found none.
10. **A tentative remark beside a general question.** "I might switch gyms at some point, who knows" is an idea, and the spec says how it is saved when it is saved. What is missing is a reason to call a recall on such a turn: neither the connector's instructions (row 15) nor the hook's per-message text (row 22) names a remark like this. **Follow-up:** the next change to those two texts names it, and takes this remark as its case. This change promises nothing for a turn without a recall.

## Risks

- **An assistant keeps too much.** It may save thinking aloud about the task, tonight's pizza, a preference of the moment, a person who is only mentioned or somebody else's date. Five control cases measure this on the new build, in connector mode under the shortest form. The release waits for them.
- **An assistant saves the idea in a firmer form.** No served text names the form. The mark on the form catches it, and the remedy is a text that names the form, with a new run of the release check.
- **No recall, so no sentence.** Where the reply to no recall of the turn carries the key, nothing promises the save. With a hook's context alone, the full rule names the idea in untested words. The release check counts such chats apart and does not hide them in a pooled mark.
- **A control without a recall decides nothing.** An assistant may call no recall on a turn whose remark is trivial. The cell is then undecided, and its mark is not met. The remedy is a case whose request asks for a recall, set before a new run.
- **A full vault has many forms.** The form of a reply depends on how the assistant words its recall, so a chat may carry a longer form than its case was built for. The reader prints the form, and task 5.5 asks for two chats with the shortest one.
- **A longer form is tested once.** Only I1-small holds one: the block without `rules`, or the whole block. The controls run under the shortest form, where no limit stands beside the sentence and a wrong save is most likely.
- **The promise is narrow.** It binds one turn. A person who mentions an idea on a later turn, or with a plugin whose hook brought the policy, may find it unsaved. The user note promises no more than "more often".
- **An assistant writes the "not kept" list into a note.** The one-sentence rule names no excluded material for this reason (`prominence.py:310-315`). The drafts put the excluded cases only where today's texts already name excluded cases.
- **An idea reads as a plan in a later conversation.** The spec requires the words "idea" and the day of the remark in the saved text, and a scenario covers the later answer.
- **Old ideas pile up.** The date in each saved idea lets a later reader weigh it. Nothing in this change removes one unasked.
