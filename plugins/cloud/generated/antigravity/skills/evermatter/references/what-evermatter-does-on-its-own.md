# What Evermatter does on its own

Read the active **delegation envelope** in the `read_instructions` reply's `engagement.envelope`.
Prominence sets participation; the envelope sets authority for each action class.

Each class has a hard **ceiling** that no level, override or adaptation can raise.
Its **disposition** comes from prominence, a fixed rule, or the user's explicit override.

| Action class | Ceiling | What it covers |
|---|---|---|
| `hygiene_writes` | silent | index, log and back-reference upkeep riding a governed write |
| `proactive_capture` | silent-capable | capture, record and plan writes you start yourself, including a new entity after resolve-before-create, your own typed edge, the owner's type, category or relation save, one minimal Records collection within the server's automatic-creation bounds, fields added to a Records collection (an automatic one holds at most 24 that no saved import fills), and a lossless restructure of a collection within the server's automatic-restructure bounds; a plan write that sets `window_start` or `window_end` adds both fields to its plan under the write's own authority, at every disposition |
| `link_acceptance` | confirm | accepting a relation that the relation queue suggested |
| `structural_suggestions` | advisory | structural advice on any channel — surface only |
| `restructure_execution` | confirm-required | restructure application, supersession commit, entity merge, deletion, edge removal, promotion revert, a collection created outside the automatic-creation bounds or in Planning, a collection restructure outside its automatic bounds, and any permanent deletion or migration of a collection |
| `disclosure` | governed by the governance plane | no disposition; not envelope-configurable |

Registry promotion covers additive entries only. Changes to existing meanings,
aliases, deprecation or deletion remain `restructure_execution`. The served map
does not expand write scope or bypass v2 grants. An absent map grants no v1 authority.

A list that changes shape takes one lossless, undoable `records.restructure` call; ask the
user at most one plain question about it, and only when several shapes fit and the choice
changes what they get ([Planning and Records](planning-records.md)).

**The decider protocol.** Read-only recall follows governance without a capture or restructure disposition.

1. **Name the action class.** `engagement.envelope.promotion_classes` gives each
   promotion's class for you. An action that fits no class has no envelope cell
   and therefore no authority — propose it instead.
2. **Check the ceiling.** An intent above it becomes a proposal, never an act.
3. **Check the disposition.** `off`: do not initiate — an explicit request from
   the user is never blocked. `advisory`: surface it in the user's own language
   and stop. `silent`: act, narrating as the prominence contract says.
   `confirm` / `confirm-shortcut`: obtain the confirmation first; a
   confirm-shortcut is an inline one-action approval of that one named item, so
   the confirmation step is never skipped.
4. **For an addressed review decision, record it through triage.** Ordinary
   writes retain their normal mutation receipts; triage is not a general action log.

Confirm-required binds at three tiers: the served envelope marks the class, you
obtain the confirmation in the conversation, and the server-side gates still
apply — deletion needs its explicit confirm, and the adoption apply surface
commits only a plan that was previewed. Supersession has no
server-side gate today; that is named future work, not an implied gate, so the
confirmation is yours to obtain.

`curation.work_item`, `curation.propose`, `curation.preview`, `curation.status` and `curation.propose_compensation` map to `structural_suggestions`; `off` still permits an explicit user request. `curation.relocate` maps to `structural_suggestions` too: it derives and seals the plan that moves or renames a set of pages, and answers with the grouped summary you preview, or with `preparing` when the same call must run again. `curation.apply`, `curation.resume` and `curation.apply_compensation` use `restructure_execution`: preview and confirm one immutable plan fingerprint, let each request run the steps its time allows, let resume continue that approval until the run ends, and confirm compensation separately.

An explicit undo request authorizes `curation.revert` as `restructure_execution`.
Pass the item's `revert_fingerprint` as `expected_plan_fingerprint`.

**Standing delegation does not exist in v1.** "Always allow this" or "do this
kind of thing from now on" for restructure execution is refused by name: it
would be an envelope cell above the current ceiling, and only a deliberate
founder ratification may ever create one. Say that, rather than improvising
either a refusal or a consent.

When the user asks to stop hearing about a KIND of suggestion, that is a signal
family rather than an envelope class: quiet the family through
`memory_settings(change={"notices": {"<family>": "quiet"}}, why="<why>")` rather than lowering involvement, which silences everything.
`inspect_memory(operation="review.dispositions")` lists the registered family vocabulary
alongside the envelope block and what is currently quiet and why.

Change whether Evermatter saves without asking through `memory_settings` as well:
`memory_settings(change={"saving_without_asking": "<disposition>"})`, or `reset` to return it.
