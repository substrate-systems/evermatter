# Proposal

## Why

A person asks their assistant a question and adds a remark: "By the way, I am thinking of renting a workshop next year." Some weeks later they ask in a new conversation what they had in mind for a workshop. The assistant finds nothing, because the first assistant saved nothing.

Two things cause this.

- **The standing rule calls such a remark a tangent.** The requirement "The capture predicate saves each claim at its true strength" says that "mid-thought exploration or a tangent" stays unwritten (`openspec/specs/agent-bootstrap-contract/spec.md:1382`). Its example of a quiet case is a person who says in passing that they might switch gyms (`:1404-1408`). Five served texts and one copyable block repeat this (rows 10, 26, 32, 33, 36 and 40 of the design's inventory). One of them says "A passing mention gets no note."
- **The shortest form of the saving policy does not say that an idea counts.** The server sends the saving policy once per session or policy change (`src/evermatter/capture_carrier.py:13-18`). A recall reply without room for the whole policy carries its shortest form: "save durable material without asking, then report the write in one line" (`src/evermatter/envelope.py:83`, through `src/evermatter/prominence.py:944-954` and `src/evermatter/recall_fit.py:465`). It does not say what "durable" is. In a memory with much in it the finds fill the reply, so this form is the common one there.

An earlier check with real assistants compared today's sentence with a build that adds one sentence after it. The build with the added sentence passed: an idea is kept as an idea that is not decided, and a later conversation can answer from it. The controls passed on both builds: something the person may do in the next minute, and a question that somebody else asked.

The added sentence reached the assistant inside the reply to its own recall call. This was so on a client with the plugin and on a client with the connector alone. It did not arrive through the text that a hook adds to a message. So the recall reply is where the sentence must be.

## What changes

- **An idea is kept.** An idea names something that a person may do, want or consider in their own life or work, and that reaches beyond the day on which they say it: a change, a purchase, a project, a habit. It is saved in the turn in which the person says it, also beside another request. It is saved as an idea, attributed to the person, with the day of the remark. It is never saved as decided, agreed or promised.
- **An unsure idea is kept as unsure.** "I might switch gyms at some point, who knows" reaches beyond the day. It is saved as an idea, with its doubt and with no date. Today's spec leaves it unwritten. Beside a general question an assistant may call no recall, and then nothing is saved; the design names that as a follow-up.
- **The line is the day.** What is over by tomorrow is a one-off and gets no note, however the person phrases it: "I might get pizza tonight."
- **The saving level governs, as for every other save.** The policy states what each level does, and this change adds no behaviour of its own for a level. The new sentence travels at "save without asking" and at "ask first", and not at "off". There is no new setting.
- **What stays unwritten is named by what it is, not by where the person said it.** A remark that names nothing the person may do, want or consider is not an idea. An anecdote about a stranger, a feeling about the moment or a momentary reaction gets no note, as today. Neither does thinking aloud about the task at hand or a question that somebody else asked. A lasting fact about the person's life is saved as today. The words "tangent" and "a passing mention" leave the rule.
- **The saving policy says where durable material is found**, in one sentence, in each form that a recall reply carries, the shortest one only where the reply has room for it. The sentence is the one that the earlier check used, word for word. It travels under its own key of the policy block, `durable`. The policy text that a hook renders does not hold it.
- **The sentence lifts no limit that stands.** A fleeting preference, a one-off, an incidental association and trivia still get no note.
- **The shortest form of the policy gains the key where it has room.** Two standing requirements define that form. Both are modified.

## What the promise depends on

The promise is bound to one turn. Where the reply to a recall carries the new sentence, the assistant treats what the person said in the turn of that recall by it.

The promise stops there. It covers no later turn of the conversation and no turn after a compaction; the design names the later turn as an untested follow-up. It covers no text that a hook adds. With the plugin, a hook adds the saving policy to the session's start, and that text does not carry the sentence: the hook renders the policy's `say` and `rules` alone (`src/evermatter/_hooks/evermatter_retrieve_nudge.py:2940`, `:2961`, `:6361-6385`). The full rule in that text names the idea in other words, which no check has tested alone. Where no policy text reached the assistant at all, nothing asks for the save.

The connector's instructions ask for a recall "for a lasting fact, decision, event or commitment in passing" (`src/evermatter/server.py:1325-1327`). An idea is not in that list. The earlier check passed with this list as it is. This change does not edit those instructions. The release check counts apart each chat in which no recall reply of the remark's turn carried the sentence. If one occurs, a wider list is proposed to the owner of those instructions.

## Not in this change

- No new setting, command, argument or store change.
- No switch for ideas alone. A person who does not want ideas kept lowers saving as a whole: the assistant asks first, or saves nothing unasked.
- No new vocabulary entry and no vocabulary list in code. The served texts do not name the form of the saved idea. The spec forbids the forms that would serve it as firmer than the person said it. The design names registration of a category as a later step.
- No change to the eligibility of a personal baseline, to the rule for a stated commitment, or to the rule for a goal offered as a profile line.
- No change to any hook text. The hook's per-message text has no room for the sentence under its ceiling. It has room for a few words; no check has tested such words, so they are a follow-up.
- No change to the connector's instructions.

## Impact

- Served texts: `src/evermatter/prominence.py` (a new key of the saving-policy block, the full capture rule, the `balanced` contract) and the scaffold (`_Schema/SKILL.md`, `references/engagement.md`, `references/vault-care.md`, the capture skill and the reflect skill).
- Docs: the copyable `balanced` block in `docs/prominence.md`.
- Derived copies: the Claude Code plugin tree and the generated cloud packages.
- Specs: `agent-bootstrap-contract` (one requirement modified, three added) and `context-activation` (one requirement added, two modified).
- Every form of the saving policy in a recall reply gains the key, at every saving level except off: 169 characters. In a cut reply the key gives way as `make-room-in-cut-recalls` says, so no recall is refused for it.
- No hook release. An installed hook renders the policy text whole and inside its bound, as today; one sentence of it names an idea. The full capture rule gets no longer, so no hook drops it.
- The release waits for a second check with real assistants, the release check, on this placement: 45 chats, 39 on the new build and 6 on the old one. `tasks.md` sets its cases, draws, marks, scorer, model and cost before any run. The test memory holds enough on each request's subject to fill a reply, so the policy comes in its shortest form, as in a memory in use.
- Cost for a person: more notes, each from one more save call, and one more line in the assistant's answer per idea. The person can ask the assistant to remove a saved idea.
