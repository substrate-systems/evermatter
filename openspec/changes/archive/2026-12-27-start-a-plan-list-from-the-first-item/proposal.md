# Proposal

Release A shipped in v0.262.0, except the rule that a finished item takes any commitment and horizon, which came after it. Release B is withdrawn: its design did not hold in review, and a simpler shape gets a change of its own. The text below keeps release B as the record of what was tried.

## Why

A person says in passing "I still owe Iona a call about the keys". Saving is silent and the vault has no plan collection. The assistant should save the call without a question, and the person should see it later in the agenda. Two things prevent that.

- **The served texts disagree.** The capture rule (`_PLANNING_CAPTURE` in `src/evermatter/prominence.py`) tells the assistant to create the first plan collection. The delegation envelope (`CONFIRM_REQUIRED` in `src/evermatter/envelope.py`) says that every Planning collection needs a confirmation.
- **The saved item stays out of the agenda.** An assistant saves the call with Planning's defaults: `candidate`, `uncommitted`, `inbox`, no date. The agenda shows an undated item only when it is agreed. The value that says so, `committed`, is refused in the inbox, and it also needs a parent that the person never named.

Clearer text should cover the first point. This change therefore adds no command, no argument and no store change. Task 3.1 tests the final wording and the agenda with real assistants, and its result decides whether text is enough.

## What changes

The change ships in two releases, in this order.

**Release A: which rows are valid.** An inbox item may be `committed`, and needs no parent there. The parent is required when the item leaves the inbox, as today. A `completed` item may stay in the inbox, so one status change closes it. Release A itself changes no served text; `land-first-saves` changes the refusals of a finished item.

**Release B: what the assistant reads.** It ships only when release A has been live.

- **The first plan collection follows `proactive_capture`.** Every later one stays confirm-required. The envelope, the capture rule, the hint of an empty plan inventory and the planning reference say the same. They also say what to do when the assistant cannot know whether a plan exists: create nothing and ask.
- **The hint goes only to a caller who may read the agenda.** Every other caller gets one fixed text, which does not tell whether a plan is withheld.
- **The capture rule asks for `commitment: committed`** on what the person promised. The first list that the assistant starts declares that its items are the owner's (`follow_up.vault_owner_default`, an existing key).

From the first such stored item, release A is the lowest release that a rollback may go to. From the first completed item that is not committed, it is the release that holds `land-first-saves`.

The agenda's rule and reply shape do not change: the item enters the existing part `agreed_undated`.

## Not in this change

- No change to the defaults or the schema of `add_plan_item`. A call that succeeds today keeps its reply, byte for byte. Release B changes one refusal text, because it would be false.
- No rewrite of stored items. What is `uncommitted` today stays out of the agenda.
- No new vocabulary value, manifest key or word list.

## Impact

- Release A: `planning.py` and `docs/release.md`.
- Release B: `envelope.py`, `prominence.py`, `record_governance.py`, the refusal texts in `planning.py`, the scaffold's planning reference and skill, `docs/`, and the generated client packages.
- Specs: `delegation-envelope` and `planning`.
