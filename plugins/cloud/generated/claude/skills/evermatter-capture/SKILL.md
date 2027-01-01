---
name: evermatter-capture
description: 'Save what a conversation settled into Evermatter: a conclusion, a decision, a fact about a person or thing, a recurring item or measurement, or a proof file. Use when the user says save, remember, log or file this, or when the session lands on something durable that the engagement level allows you to capture.'
metadata:
  skill_contract: 0.267.0
  version: "0.2.0"
---

# evermatter-capture

This workflow builds on the `evermatter` skill. Its rules apply here and are not
repeated. If that skill is not loaded, load it. Before the first
compiled-note write of the session, read [the authoring contract](../evermatter/references/semantic-authoring.md);
the same file sits in the `evermatter` skill's folder.
Each call's fields are in the tool's description and in `read_instructions(topic=<tool or operation>)`.

## Purpose
Save durable material once, in the home that fits it, at its true strength.

## When to use
The user asks to save, or the session lands on a durable conclusion, decision, entity fact, recurring item, observed outcome or proof file.

## Durable personal baselines
A stable preference, recurring routine, historical baseline or durable affiliation is eligible only
when both its stability or recurrence and its reusable comparison, interpretation or decision value
are clear. Attach it to a uniquely resolved Entity as a facet or affiliation; otherwise write one
concise compiled observation under `proactive_capture`. A recurring named item or measurement goes
to Records (step 3). Fleeting preferences, one-off activity, incidental associations and trivial
metrics get no note. A tentative or unresolved claim never becomes a baseline; save it as
tentative, attributed, with its uncertainty. A new Entity or your own affiliation edge follows
`proactive_capture`; accepting a queued relation uses `link_acceptance`; a merge or substantial
curation uses confirmed `restructure_execution`. A decision or standing rule agreed in conversation
is durable: save it when it is agreed, as `proactive_capture` allows.

## Workflow
1. Find where it belongs before you write. Reuse the `recall_context` packet if the conversation holds one; otherwise call `recall_context(turn=<the request>)`. Check the `skills` that `recall_context` returned for an owner skill that covers this task. If one does, read it with `read_page` and use it as the user's own saved preferences for what to capture and where it goes, within what they ask for now. Look at its `skills` for a Records collection that fits, and use `search_memory` for a named thing the packet does not cover.
2. Split the material into objects that a later question would ask for separately, and give each one home:
   - a raw text or file the user shares: `save_source` (`content` or `files`, with `source_kind` and `domain`);
   - a proof file (a receipt, label, invoice, warranty): `save_evidence(files=...)` in the turn it arrives, or [the route for a file with no handle](../evermatter/references/upload-block.md), and put the returned `cite` wikilink in the text you write about it. Keep identity, health and financial documents in full and name their classes in `sensitivity`; keep an authenticator (a payment card number, a security code, a password, a secret key or token, or a login code) only when the person asks to keep it ([page types](../evermatter/references/page-types.md#sensitivity));
   - a gift voucher, a ticket or a booking: keep the file whole, its code included. In the same turn save what it is, who gave it, its value, its last day and how to book it. Add its plan item before you save the file (step 4, "A thing that ends"). Repeat the code in a reply only when the person asks for it;
   - a fact that a shared picture or file clearly shows, such as a purchase, a thing the person owns or a booked event: capture that fact where steps 3 to 5 put it, beside the file, as if the person had said it; what it only suggests is saved as unsure or not at all;
   - what a shared picture means, when a later session needs it: who is in it, when, why the person showed it, what was decided or promised and what followed, on the pages of the people and the work, with a [[link]] to the kept picture's page in that text; the text read out of it is not its meaning;
   - a recurring named item or measurement: a Records row (step 3);
   - something the person reports as done, such as a file posted, sent or published: a dated Records row (step 3) that links the kept file;
   - a stated intent or commitment: a plan item (step 4);
   - a fact about a known person, place or thing: that entity (step 5);
   - a conclusion, decision, failure or method: a compiled note (step 6).
3. Records: a file that shows a row of one of the person's collections, such as a meal or a purchase, brings that row: find the collection with `query_records` and add the row in the same turn, beside the file, whether you saved the file with `save_evidence` or `save_source`. The server suggests no collection, so look for it yourself. Call `query_records(collection=<name>)` on the collection that fits, then `add_record` or `edit_record` by its natural key. When none fits and the item recurs or is a reported event, `add_record` with `new_collection` creates a minimal one under the capture disposition. A fact that no field holds goes in with `new_fields`, never into another field. Keep each measured number in its own number field, as {value, unit} where the field declares a unit or is new; if the collection lacks the field, list it in new_fields. Never in prose or an open object. With `new_collection`, declare that field.
4. Planning: look for an existing item with `query_plan_items` before `add_plan_item`; change an item with `edit_plan_item`. An observed outcome never moves a plan item by itself. Dates decide what the owner's agenda shows, so capture them in the fields the agenda reads:
   1. A booked event that occupies a day or period goes in a Records collection that declares `dated`, when one fits. Otherwise it is a plan item with `window_start` and `window_end`; a single day sets both. A plan that lacks the two fields gains them from that write.
      A venue the person names for the event stays with it: in a declared field of its row, in `new_fields`, or in the event's note line, never only in the conversation.
   2. Anything awaited from someone else, such as an approval, is a plan item in `waiting`; name who it waits on in the title or body.
   3. A completed step that leaves something open gets a follow-on item.
   4. A deadline goes in the plan's `due` field when the plan declares one, otherwise in `window_end` alone.
   5. A thing that ends, such as a voucher, a ticket or an offer, is a plan item, saved before its picture. It holds two days: `window_end`, the day to act by, and `last_day`, or the due field that the plan already names, its last day. Both are the last day when nothing has to be booked or asked first, else `window_end` is earlier. When it has to be booked and nothing says how early, choose a day at least two weeks before the end, or today when that has passed, and say in your answer and in the item's text that you chose it; invent no other date. The title names the thing in the person's words, its true last day and, for a gift, who gave it. The text says how long before the end to act, and where that comes from. With a calendar connected, add an entry on the item's date too; the item stays the thing that warns.
      If the picture fails, say so in the answer and in the item's text, and ask the person to send it again. If the item fails, correct it and send it again now; if it still fails, say that nothing warns yet and name the last day.
      An extension changes three things in one update: the last day in the title, the same day in `last_day` or the plan's own due field, also where that was empty, and `window_end`, which goes as long before the new last day as the text names, else as long as it was before the old one. Read the item first and keep its old text and old last day in the new text. The [planning reference](../evermatter/references/planning-records.md) says how to put such an item off.
   When the person says they used, did, dropped or moved something, update its item or row in that turn. When the agenda in `recall_context` lists overdue or ended items, ask once per conversation whether they happened; never infer it from the date.
5. Entities: call `inspect_memory(operation="connections.resolve_entity", arguments={"name": ...})`. One match: add the fact with `add_observation` or `edit_note` on that page. No match, and the identity is stable, and central or recurring, and useful beyond this source: `manage_memory(operation="connections.create_entity", arguments={"entity_type": ..., "name": ..., "summary": ...})`. When the name you write is in another script than the user's spelling of it, add a native-script alias (`aliases` at create, or through `edit_note`). A stable fact about a resolved person, the vault owner's own entity included, goes to that entity under `proactive_capture`, not just in the reply that used it. Contact details (phone, address, email, identifiers) go on the same page in a dedicated `## Contact` section, each as its own `- [contact] ...` unit, never in the summary: recall serves them only when the turn asks to reach the person. Do not create a separate contact page or page type.
6. Compiled notes: check for an existing note on the same question first, and prefer `edit_note`, `add_observation` or `supersede_note` over a parallel page. Save a standing choice, a decision or rule that holds until it is replaced, as [supersession](../evermatter/references/supersession.md#a-standing-choice) says. A claim the person shows to be false keeps its verdict instead ([supersession](../evermatter/references/supersession.md)). Otherwise call `create_note` with the note type that fits, `sources` naming what steps 2 and 3 saved, and the links you already know; ask `create_note(..., suggest_links=true)` or `inspect_memory(operation="connections.suggest_links", arguments={"path": "<page path>"})` (or `"draft_title"` and `"draft_body"` for an unsaved draft) when links are still unknown.
7. Save each claim at its true strength: a held view attributed and with its uncertainty, an unsure report as unsure, an open question as open, settled values in full. Save what the person says about their aims, priorities, the people they know, their belongings or their past in the turn they say or show it, also only in a picture, whatever the task: just that statement, on the known entity when one resolves. How to reach a person they know goes on that person's page. For a goal you offer as a profile line: Save nothing in the turn you offer it, even under silent capture, and never save a declined line. When their next message moves on without answering, save the goal they stated in that turn as the domain's capture setting says (under silent, without asking). A person who relates to the user also gets a relation to the owner's page in that turn, without being asked ([writing](../evermatter/references/writing.md#people-and-the-owners-page)).

## Output contract
Lead with the write's `user_summary` in plain words. Follow `reporting_detail` when present. Name a collection the way recall cites a page. Report a failed, uncertain, or unfinished save with the next step the result gives. When the person asks to save something and nothing qualifies, explain why. End an unasked capture check quietly when nothing qualifies.

## Save rules
Keep raw material verbatim in Sources or Evidence and conclusions concise in compiled notes. One review of the whole write plan, not one per write.
Before you promote or correct material that `artifact_role_promotion` or `transient_state_review` flags, follow [artifact role and transient state](../evermatter/references/audit-checks.md#artifact-role-and-transient-state).

## Memory connectors
Each result's `store` block names the Evermatter that answered. When the user names a different Evermatter, use the connector they named; if it is unavailable, say so plainly and write nothing elsewhere. When you confirm a save, name the vault shown in `user_summary`.
If the user names no destination, try the default connector first, even if it is read-only. Only a `VAULT_READ_ONLY` refusal with `error.primary` can redirect the save.
Read the `store` block of `read_instructions(profile="session", skill_contract=<metadata.skill_contract>)` on candidate connectors. Send the refused call once, only where `store.vault_id` matches `error.primary.vault_id` and `store.read_only` is absent or false. Never guess by name. If none matches, tell the user and write nothing elsewhere.
Report every other failed write, a failure at the primary included. Never send its content through another memory connector.
Without a choice or default, check each connector's `store`; a connector you only read from is not a default. If writable connectors show different `store.vault_id` values, ask which to use before writing.

## Mistakes to avoid
Do not write before you have looked for the home that fits. Do not save brainstorming as a conclusion, bury raw evidence inside a note, or create a parallel page where an existing note, entity or collection should change. A passing mention gets no note.
In a software project, the repository and its specifications carry transient progress; save the reusable decisions and verified milestones, not the progress.
