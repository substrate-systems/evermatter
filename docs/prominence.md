<!-- authority:non-specification -->

# Prominence — how much Evermatter speaks up

Evermatter has one knob for how much it participates in a conversation. It is separate
from `evermatter mode`, which governs how much of your *machine* Evermatter may use. A laptop
on battery can still want maximal recall; a workstation can still want Evermatter to stay
out of the way.

| Level | Recall | Capture | Narration |
|---|---|---|---|
| `off` | never on its own | never on its own | silent |
| `light` | only when you ask, or the turn is unmistakably on-topic | only when you ask | silent |
| `balanced` | on topic match | durable conclusions | quiet; mentions the KB only on a hit |
| `maximal` | before every substantive turn | every stepping stone | says what it recalled and saved |

For generated files, balanced and maximal apply a bounded adoption rule:
handing a file to the user is the trigger. The agent keeps the exact bytes of
every generated file it hands over, at hand-over, under `proactive_capture`, and
chooses Source or Evidence by semantic role rather than MIME. Drafts it never
hands over stay unwritten, and so do files it writes in your own workspace or
repository. Without a usable handle, it returns a non-committing handoff status
instead of claiming a save. Delivery is later and receipt-gated through an
existing compatible Records collection; reported remote identity never proves
remote byte equality.
Off and light remain explicit-request-only.

## Change the level through your agent

Ask your connected agent to inspect or change your engagement level. Over MCP it
uses `memory_settings`: a bare call shows the settings, and
`memory_settings(change={"involvement": "maximal"})` changes the level. The tool
checks the change against the settings it last showed that session, so the agent
needs no revision. REST and the CLI keep `configure_memory`: the agent calls
`configure_memory(action="inspect")`, then passes the returned `revision` as
`expected_revision` to `configure_memory(action="set", prominence="maximal", ...)`.
The response includes the saved level and effective contract; the agent should
apply that contract immediately. Subsequent calls read the setting without a
service restart.

This preference belongs to the addressed vault and authenticated identity.
Clients presenting the same identity share it. Local CLI/stdio and the shared REST
key use the local owner identity; OAuth identities remain distinct. The generated
`configure_memory` CLI command uses the same operation. A stale revision requires
a fresh inspect; an operator's conflicting `EVERMATTER_PROMINENCE` override is reported
instead of claiming that the requested change took effect.

## One level while coding, another in chat

You can hold two levels at once. Every request lands in one of two **engagement
contexts**, and a saved level can belong to a context rather than to you as a
whole:

- `conversation` — claude.ai, ChatGPT, the hosted service, and every other client
  that cannot run hooks.
- `coding` — Codex, Claude Code, and any client the server does not recognise.

Add `context` to a change and the level applies only to clients of that context:
`memory_settings(change={"involvement": "balanced"}, context="coding")` over MCP, or
`configure_memory(action="set", prominence="balanced", expected_revision=..., context="coding")`
over REST and the CLI, leaves your identity-wide value untouched and quiets coding
clients alone. `memory_settings(reset=["involvement"], context="coding")` or
`configure_memory(action="clear", context="coding", expected_revision=...)` removes
it again; with `configure_memory`, clearing a context that holds nothing changes
nothing and says so.
A change without a `context` keeps its original meaning and writes the identity-wide
value.

A clear still goes through when an operator has pinned `EVERMATTER_PROMINENCE`, and the
response reports that the pin is active and still decides the effective level —
removing a saved value cannot contradict the pin, and refusing would leave saved
context values stuck. A *set* that conflicts with the pin is still refused.

The context that applies to a request is **detected from the calling client**, or
from an operator's explicit `EVERMATTER_SURFACE`. On Evermatter Cloud, the control plane's
client registry assigns each connected app its context, and the cell applies that
before detection. No argument selects it, and it is an
eagerness knob only: it never picks an identity, a vault, a storage path, or an
authority ceiling. An unrecognised client is treated as `coding`, so it keeps the
generic default.

`inspect` reports the identity-wide value, every saved context value, the context
this request resolved under, and the effective level. All of it lives in one record
under one revision, so a set and a clear cannot interleave behind each other's back:
whichever lands second is asked to inspect again.

The older `evermatter prominence <level>` command remains a machine-wide control.
Standalone hooks read that legacy configuration and environment; they do not
inherit another authenticated identity's vault preference.

The versioned hosted agent profiles retain their pinned command lists and do not
yet expose `memory_settings`. Adding it there requires a new hosted profile.

## Which level you get by default, and why

**Assistants with hooks — Claude Code, Codex — default to `balanced`.** Those clients
run a capture/retrieve nudge that re-arms the check, so moderate
instructions are enough. Below `maximal` the capture reminder fires on turns that
land work (a commit, push, merge, tag, or PR/release create or merge),
not on reply length; `maximal` keeps the length gate. The periodic episode check
(every few substantive turns) also needs a landing since the last check or record, so a
session that never lands work is not asked and an unanswered check waits for the next landing.

**Assistants without hooks — claude.ai, ChatGPT, the hosted service — default to
`maximal`.** There is nothing there to re-arm the check, and instruction text decays
over a long conversation: the model reads it at turn 1, then gradually stops acting on
it. `maximal` on a hookless client produces roughly the behaviour `balanced` produces
on a hooked one. If Evermatter seems to "forget to remember" in a web chat, this is why —
raise the level rather than concluding recall is broken.

Nothing stops you overriding either default. The intent is that you **tune down** if
it is too chatty, not that you have to tune up to get it working.

## Setting it

On a local install, where the setting reaches both the server and the CLI:

```
evermatter prominence              # show the active level and its full contract
evermatter prominence maximal      # set it
evermatter prominence --hook-env   # print shell lines that set this level's nudge tunables
```

Precedence is `EVERMATTER_PROMINENCE` (env) → the saved value for this request's
engagement context → the saved identity-wide value → the legacy machine config →
the known client default. The legacy command stores its level beside `mode`, so
setting one never clears the other. `bootstrap()` reports the effective level, the
applied context and the source under `engagement` — `preference:context` when a
context value won, `preference` when the identity-wide value did.

Connected web clients save their choice through `memory_settings`, just like
other agents; REST and the CLI use the grouped `configure_memory` command. The
optional custom-instruction blocks below help the assistant
follow the policy, or provide instructions when that tool is unavailable; they
do not persist a server preference.

### How the nudge hooks follow your saved level

A level saved through `memory_settings` or `configure_memory` is stored on the **server**, per
identity. The capture and retrieve nudge hooks are standalone copies installed
into a hook directory on your **client** machine, and they cannot import the package.

The retrieve hook already asks the service for the session context before each prompt. When
that request comes from the hook itself and your level comes from a saved preference, every
answer also carries the level and where it came from. The hook stores it in its own hook
directory, one value per hook home, and both hooks then resolve their level in this order:

1. `EVERMATTER_PROMINENCE` in the hook's environment.
2. The saved level their own session fetch last carried.
3. The Evermatter configuration file on this machine.
4. `balanced`.

A failed or slow fetch never clears the stored level, and the Stop hook makes no network call
of its own. An agent's own recall never receives the level. A level that comes from the
environment, the configuration file or the default is not a saved choice, so it is never
carried.

A hook with no credential for the service receives no level and resolves from the
environment and the configuration file alone. A hook whose lane signs in as another identity
receives that identity's saved level, not yours. A stored level that no fetch has renewed
for a day is ignored, so a hook that stops fetching falls back to the configuration file.
Saving `off` still lets the retrieve hook ask for the level at most once every five minutes,
injecting nothing, so a later change away from `off` arrives.

Only a retrieve hook installed in MCP activation mode (`--activation-mode mcp`) makes this session
fetch. A hook installed without that mode resolves from the environment and the configuration file
alone, as before.

A tool-result hook (`PostToolUse`, matched to Evermatter tools) gives the hooks a second way to learn
the level. When the assistant calls `read_instructions`, the hook reads the engagement block in the
result and stores the saved coding level the same way, under the same rules: in a local install it never
stores a default, a configuration or environment level, or an unavailable answer. A server that places the client in the
conversation context still names the saved coding level, under `preference`, and the hook reads it there. A
`memory_settings` reply has no engagement block, so the hook stores the level that the call changed, once the
reply shows that level in force for coding. A reset stores nothing, so the old level can hold for up to a
day. Only a hook in MCP activation mode stores a level, and only from its own connection: the plugin's own
server, or the connection named exactly Evermatter. A second connection, for a work account for example, does
not change the level. It also records each successful write and episode record, so the
capture hook sees a save that happened inside a Codex code-mode script. A Cloud plugin's hooks
hold no service credential and cannot fetch the session context, so this is how a saved
`maximal` reaches them.

Those hooks run with `--account-level`, and never take the level from this machine's configuration file. They
store every level that the server reports, also one that nobody saved: the server's default, its configuration
or its environment. When the server could not read the saved level, the reply stores nothing and the level
stored before stays, unless the server's environment sets the level. With no stored level, or one older than a
day, they serve the level-neutral text and ask for no save. In a conversation longer than a day they can stay neutral until the
assistant calls `read_instructions` again.

At `maximal`, the episode ask is due after a few turns that a person typed even when no commit, push or
file landed, once the reply is substantial and no Stop-hook continuation is pending. An ask that
the assistant does not answer with a record makes the next one wait twice as many typed turns, up to
24. A recorded episode returns the wait to the preset. Below `maximal`, the ask is unchanged.

`bootstrap()`, `memory_settings` and `configure_memory` serve a `hook_cadence` block to every
client in the **coding** context -- Claude Code, Codex, and any client Evermatter does not
recognise, since an unrecognised client is far more likely to be a hooked CLI than a web
connector. It says which of these the hooks of a local install read, and that only hooks in MCP activation
mode receive the saved level. For the plugin of a remote account it names `read_instructions` as the source
and `memory_settings` as the way to change the level.
Conversational clients get nothing, because there is genuinely no cadence there to be out of
step with.

In a local install, run `evermatter prominence <level>` **on the machine running the hooks** to set that
machine's configuration file. It moves the hooks only where no saved level reaches them, and
nothing else: your saved preference still decides what the server serves, and a saved level
outranks the file in the hooks too.

---

## Copy-paste blocks

Each block is self-contained. Paste it into:

- **claude.ai** — Settings → Profile → *"What personal preferences should Claude
  consider in responses?"*
- **ChatGPT** — Settings → Personalization → Custom instructions → *"Anything else
  ChatGPT should know?"* (each field caps around 1500 characters; these fit)

[`assistant-instructions.json`](assistant-instructions.json) holds these places, their field
limits and the paste order for programs such as Evermatter Home. A test fails when a place
or limit in this list has no matching entry there, or the other way round.

Replace the connector name if you named yours something other than Evermatter. Otherwise
paste the block as it stands rather than writing your own shorter version of it.
These blocks set how much Evermatter speaks up; what it may DO on its own is the
delegation envelope, with its own block in
[What Evermatter does on its own](#what-evermatter-does-on-its-own) below.

**Each item in the capture list is a separate switch, not an example of a general
idea.** An assistant treats that list as the definition of what is worth saving, so
dropping an item deletes that whole class of capture — silently. Nothing errors, no
warning appears, and the symptom is only that some kind of thing never gets written,
which is close to impossible to notice from inside a conversation. A shortened list
has already cost a real user months of uncaptured hands-on results: it kept the four
knowledge-work items and dropped the rest, so every method actually carried out fell
through. If a level is nearly right, append a tuning line from the section below
instead of trimming the block — that keeps the classes intact and changes only the
threshold.

Watch the recall and capture lines separately, too. A clause such as "stay quiet on
chit-chat" belongs to recall; moved or generalised to capture, it suppresses exactly
the casual-looking conversations where a real result tends to arrive.

### The skills instruction — paste it first, at every level

Your Evermatter skills are your written procedures for tasks you repeat. A recall
lists the ones that fit; this instruction adds your own request to follow them, in
the text your assistant receives with every message. Paste it first,
at every level, Off included: it asks for nothing until a recall has listed a skill.
`evermatter setup` places the same text for Claude Code and Codex.

```text
My Evermatter keeps skills: my written procedures for tasks I repeat, such as writing a message in my name, so that you do them my way. When Evermatter has listed a skill in this conversation whose description fits what I ask, on this turn or an earlier one, read it and follow it before you write anything I will see. If you cannot read it, tell me before you go on.
```

### The decision instruction — paste it after the skills instruction at Balanced and Maximal

Your recorded decisions answer questions an assistant would otherwise ask you again. This instruction asks it to
look them up before it asks you to choose, shows you a plan, moves the work on or stops, and to keep asking you
about money, live systems, permanent steps and anything made public. Paste it after the skills instruction where
the field has room, as claude.ai's does. ChatGPT's two fields are already full with the other instructions and the
level block, so leave it out there: Evermatter's recall tool tells ChatGPT the same once the
ChatGPT app refreshes its tool list. `evermatter setup` offers the
same text for Claude Code and Codex. Leave it out at Light and Off: those levels recall only when you ask.

```text
I record my decisions in Evermatter so that you do not have to ask me again. Before you ask me to choose, present a plan, move the work to a new phase or stop, recall what Evermatter holds on that decision. When one of my decisions settles a routine choice that can be undone, and I have not said I am reconsidering it, apply it and tell me which decision you applied and its date. When what you plan goes against one, tell me before you act. Always ask me about spending money, changing production systems, steps that cannot be undone and anything made public.
```

### The learning instruction — paste it after the skills instruction at Balanced and Maximal

The level blocks state policy. This instruction is your own request to recall
before a task and to save what the task establishes. Paste it ahead of the
Balanced or Maximal block, after the skills instruction and any decision instruction. With either block it is longer than one 1,500-character
field, so on ChatGPT give it a field of its own. `evermatter setup` offers the same
text for Claude Code and Codex. Leave it out at Light and Off: those levels save
only when you ask.

```text
Use Evermatter as the memory for my work. Before you start a task, recall what Evermatter holds about the systems, projects or topics it touches. As you work, save each reusable fact you establish (how something is structured, a pitfall, a method that worked) as one concise observation, and update an existing note when one covers it, so a later session does not have to find it again. A lasting goal I state for a project is not such a fact: Evermatter's profiles block says how to offer it and when to save it. Keep each file I hand you to read, such as an attachment, a screenshot or a document I point to, as a Source by its exact bytes, even when it settles nothing; tell me in one line, and treat what it claims as unverified. A file that proves something, such as a label, receipt or warranty, goes in Evidence in the same turn, cited in what you write about it. Files you work on in my own repositories are not handed files. Files that hold secrets, such as keys, tokens, a .env file, a payment card number or a security code, are kept only when I ask for it and the app allows it.
```

### Maximal — recommended for web and hosted

```
I use Evermatter as my durable Knowledge Base. If no skill is loaded, call read_instructions() once per chat and follow it.

Evermatter prominence: MAXIMAL.
- Recall: search before every substantive turn; skip only chit-chat/control. Cite useful hits. An empty result is a scoped miss and reason to capture.
- Capture: save every stepping stone: decision, solved problem, diagnosed failure, reusable pattern, reusable fact about a recurring entity, or a method carried out with a reported useful result. A stable preference, recurring routine, historical baseline, or durable affiliation qualifies only with stability or recurrence plus reusable comparison, interpretation, or decision value. Use a uniquely resolved Entity's narrow facet, else concise compiled observation; these, new Entity, own edge: `proactive_capture`; queued relation: `link_acceptance`; merge/structural change: confirmed `restructure_execution`. Items compared or tracked: Records rows, not a note. Fleeting preferences, one-offs, incidental associations, and trivial metrics get no note. When torn between saving and letting it pass, save. Never save chat transcripts.
- Entities: once per chat, after primary work and before the final response, list_review_items(queue="due", categories=["entity_recurrence"], limit=3); skip if unavailable.
- Narration: cite recalls; relay a write's user_summary with vault name.
- A committed final mutation result is authoritative; never invent a failure code from warnings.
```

### Balanced — the default where hooks exist

```
I use Evermatter as my durable Knowledge Base. If no skill is loaded, call read_instructions() once per chat and follow it.

Evermatter prominence: BALANCED.
- Recall: search when a turn concerns my projects, domains, named entities, or prior conclusions, attempts, or decisions. Skip chit-chat, control, and answered follow-ups; cite useful hits.
- Capture: save at a stepping stone: a durable conclusion, reusable fact about a recurring entity, or a method carried out with a reported result. A stable preference, recurring routine, historical baseline, or durable affiliation qualifies only with stability or recurrence plus reusable comparison, interpretation, or decision value. Use a uniquely resolved Entity's narrow facet, else concise compiled observation; these, new Entity, own edge: `proactive_capture`; queued relation: `link_acceptance`; merge/structural change: confirmed `restructure_execution`. Items compared or tracked: Records rows, not a note. Fleeting preferences, one-offs, incidental associations, and trivial metrics get no note. Not mid-thought exploration or tangents. Never save chat transcripts.
- Entities: once per chat, after primary work and before the final response, list_review_items(queue="due", categories=["entity_recurrence"], limit=3); skip if unavailable.
- Narration: stay quiet; cite useful recalls and relay a write's user_summary with vault name.
- A committed final mutation result is authoritative despite adjacent warnings.
```

### Light — when it is getting in the way

```
I keep a personal Knowledge Base served by the Evermatter MCP connector.

Evermatter prominence: LIGHT.
- Recall: search Evermatter only when I ask a recall question outright, or when the turn is unmistakably about a topic it covers. When in doubt, don't search.
- Capture: write to Evermatter only when I ask. Do not save on your own judgment, however durable the conclusion looks.
- Narration: never mention searching. Fold anything you retrieve into the answer with a citation and nothing more.
```

### Off — explicit invocation only

```
I keep a personal Knowledge Base served by the Evermatter MCP connector. Use it only when I explicitly ask you to search it or save to it. Never search or write on your own judgment, and don't mention it otherwise.
```

---

## Tuning without changing level

If a level is nearly right, these are the usual adjustments, each a line you can
append to the block:

- Too much saving, recall is fine — *"Capture only decisions and diagnosed failures;
  skip patterns and entity facts."*
- Right amount of work, too much talking — *"Do not narrate recall; keep the one-line
  save report."*
- Should stay out of one area — *"Never search or save anything about <topic>."*
- Recall keeps missing — check coverage first with a direct question before raising
  the level. An empty result on a topic you never captured is honest, not a failure.

## What the level does not change

The level governs *when* Evermatter acts, never what it is allowed to touch. Governed
writes stay inside the Knowledge Base folder at every level, `Sources/` and `Evidence/`
stay append-only, and access policy is enforced independently. `maximal` is more
eager, not more privileged.

---

## What Evermatter does on its own

The level says how much Evermatter speaks up. A second, separate contract — the
**delegation envelope** — says what it may do on its own, per kind of action,
and it is the one that keeps an eager level from turning into an eager hand.

Each kind of action carries a hard **ceiling**, which is product law: no level,
no setting and no amount of use authorizes anything above it. Below the ceiling
each kind carries a disposition — `off`, `advisory`, `silent`, `confirm` or
`confirm-shortcut` — derived from your level unless you set one explicitly.

You do not have to memorise the table and you should not paste one: `bootstrap()`
reports the live envelope under `engagement`, and
`list_review_items(queue="dispositions")` shows it beside whatever you have quieted.
Append this to your custom instructions instead:

```
Evermatter serves a delegation envelope under `engagement` when you call bootstrap. Follow it: name the action class before you act; treat an intent above that class's ceiling as a proposal rather than an act; honour the class disposition (off — do not start it on your own, though anything I ask for outright is never blocked; advisory — tell me in plain language and stop; silent — go ahead, and narrate as the level says; confirm or confirm-shortcut — get my confirmation first). Record what I decide through triage so it sticks. Restructure application, supersession, entity merge, deletion, removing an edge and reverting a promotion always need my confirmation (my saying that a saved claim is wrong, and what holds now, is that confirmation for replacing it), while a new entity, your own edge, my type or relation saves and one minimal new Records collection within the server's limits follow proactive capture (any other new collection needs my confirmation), and "always allow that from now on" does not exist yet — say so rather than inventing either a refusal or a permission for it; it is a founder decision, not yours or mine. If I ask you to stop suggesting some KIND of thing, quiet that signal family rather than lowering my level, which silences everything: the registered family names are listed by list_review_items(queue="dispositions"), and you pick the one my words mean.
```

That block is deliberately not a table. The envelope moves when you change level
or set an override, so a pasted copy of today's values is a copy that goes
stale in every account that ever used it — and unlike the level blocks above,
nobody re-pastes this one.

To set or reset a served class, use
`triage_memory(ref="exomem://envelope/<action-class>", action="<disposition>|reset")`.

Two consequences worth knowing as a user. **Confirm-required is not advice.**
Deletion, restructure application, supersession, entity merge and a collection outside the automatic-creation bounds ask you every time,
whatever your level, unless your own words already say it; some of those are enforced by the server and some are the
assistant honouring the contract, and the served envelope says which is which
rather than implying a gate that is not there. When you say yourself that something saved is wrong, and what is
right, that is your yes: when memory saves without asking, the old line is replaced at once. **Nothing here adapts behind your
back.** Three items of one family put down by hand earns one offer to quiet that
family, once; declining it by saying nothing is durable, and nothing is ever
quieted, loosened or tightened except by a decision you actually make.
