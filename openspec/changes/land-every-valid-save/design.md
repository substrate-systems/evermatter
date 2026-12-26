## Context

The goal of this change is that every valid save lands, and that a save which cannot land is refused at its call with the exact change that makes it land. No save may be accepted and then fail for a cause that its call already decided. No change may lose a save's data.

Five paths that this change repairs break the goal today. A sixth, the edit preview, disagrees with its own commit. A seventh, in early receipts mode, stays as it is; "Not built" below gives the reason.

- `episode_capture.prepare` refuses a recap line longer than its own cap (`MAX_SUMMARY_CHARS`, `MAX_ITEM_CHARS`, `MAX_SAID_CHARS`), a list longer than its count cap (`MAX_ITEMS`, `MAX_SAID`) and a body past `MAX_BODY_BYTES` (4096 bytes). `_line` refuses a line break or a tab as a control character. The wire model `SaveEpisode` in `public_tools.py` repeats the caps as literals, and `episode_capture.parse` applies them again when it reads a recap back.
- `observe_memory.refusal_before_page` calls `_canonical_arguments` and returns `None` when it raises. The refusal of an invalid category, tags, context, relations or dates is lost before queueing.
- The edit preview (`edit.edit` with `validate_only`) returns an `EditValidation` with a match count of 0 or 2, and refuses nothing. Only `apply_surgical_replace` raises `STRING_NOT_FOUND` or `AMBIGUOUS_MATCH`. This change makes the preview carry the commit's refusal through one shared helper. An edit already gets its match refusal at its own call while nothing is open (decision 5). An edit that queues behind an open save still gets that refusal at its replay, as today.
- `structured_collections` refuses a missing required field with `required field is missing: <name>`. The field's type, allowed values and description are in the manifest, and the refusal leaves them out.
- `preserve` refuses an Evidence filename that the vault already holds with `ARTIFACT_EXISTS`, and `edit.load_editable` refuses a page under Sources/ or Evidence/ with `INVALID_EDIT`. Only the commit gives either refusal. A save that queues behind another save, or that early receipts mode accepts, fails late, although its call and one read decide the cause.
- `GENERIC_RELATION_REFUSED` tells the writer to name a specific relation and names none. `RELATION_DISPOSITION_MISSING` asks for a typed relation or a prose link and names no relation either, so an agent that has a related page guesses, and the guess can be refused again. Only the commit refuses a generic relation line, although the call's own lines and the registry decide it.

The notice has two rules in force. `write_intake_notice` counts and names the caller's own client registration's failed saves. The `unsettled_writes` block of a save or recall reply counts the failed saves of the owner's other logins in its `diagnostics`.

## Goals / Non-Goals

Goals:

- A recap saves in full within one subject cap and one body bound.
- The argument refusals of an observation reach the call, and an edit's preview carries the match refusal of its commit.
- The commit's refusals of a taken Evidence filename and of an edit of a Source page reach the call.
- A relation refusal names the relations that qualify, and the commit's refusal of a generic relation line reaches the call.
- A missing required value is refused with what the field takes, and nothing is invented.
- One notice rule: each registration's notice names its own failed saves on every reply. Other registrations' failed saves stay a count in the reply's diagnostics, as today, and never enter the notice.
- No save loses data on any path.

Non-goals: outcome-unknown saves (`settle-unknown-save-outcomes`), store-busy contention (the single-store programme), upload custody, the capture of saves that the person did not ask for, the default of the synchronous answer, and the Cloud switches. A replay of a save that failed under an earlier rule is an operational step through the review, not part of this change.

## Decisions

### 1. A recap keeps two bounds: the subject cap and a body bound

The writer drops the per-line character caps of the recap lines and every per-list count cap, except the Decided cap and the two `about` bounds below. It keeps `MAX_SUBJECT_CHARS`, because the subject becomes the page title and the file name, and lists and links show a title whole. It keeps one body bound, `MAX_BODY_BYTES`, set to 32 KiB in UTF-8. The bound counts the summary and the rendered body together, because the summary is stored beside the body and would otherwise escape both bounds.

The Decided list gets its own count cap of 20 items. Coverage asks the agent to compile or dismiss every Decided item of every recap, so that work must not grow without limit. Twenty is four times the earlier list cap and above the fifteen Decided items of the new incident case `long-recap-saves-in-full`.

The readers justify the value. Task 1.1 listed every reader of a recap's subject, summary, body or Decided lines, hooks included, and the limit that each applies:

- `episode_capture.parse` reads the whole stored body and returns nothing past `MAX_BODY_BYTES`. `episode_coverage` (`decided_lines`, `evaluate`, `survey`) parses the Decided lines of each revision through it, and its replies carry counts only. `audit._check_uncompiled_episodes`, `due_state` and `episode_compile` read coverage results and carry counts, paths and hashes, never recap text.
- The `episode_memory` record reply and the `mutation_terminal` receipt carry the subject as the Source title, and compile counts. The `episode_memory` inspect and candidate views carry ledger state and no recap text.
- `context_catalogue._entry` shows the thread title whole and clips the summary to `working_set_index.LEDE_MAX_CHARS`. `working_set._recent_episode_fields` and the hook `evermatter_retrieve_nudge._recent_lines` read the title and summary through `working_set_state.bounded_statement`. The capture nudge, the continuation checkpoint and the sign-in notice read ledger state only.
- `read_page` serves a first window of `extraction_parts.WINDOW_CHARS` (32 Ki characters) with a continuation token, so a recap within the bound reads whole in one reply. `search_memory` clips its snippets to `governance/projected_retrieval._SNIPPET_CHARS`.
- `compiled_history.read` serves the full text of earlier revisions, paged by entry count (`record_history.PAGE_DEFAULT`, `PAGE_MAX`), with no byte limit below the bound. `episode_fold` moves revision bytes into that history and replies nothing.
- `dreamer_families` and `working_set_heat` read the `episode` frontmatter key, the file name and the `about` references only. `origin_bindings` and `EpisodeInputOwner.prove_original` prove a digest and cite a span.
- Two readers return a whole page up to 8 KiB and `unavailable` past it. `EpisodeInputOwner.recover_input` has no tool, hook, CLI or REST caller; only tests call it. `inspect_memory` `episodes.material` reads any page that a caller bound as a material, so every page past 8 KiB already reads `unavailable` there. Neither sets the bound.
- Every save also stays inside the shared text bound (`guards.MAX_TEXT_CONTENT_BYTES`, 1 MiB) and the intake's argument bound (`write_intake.MAX_ARGUMENT_BYTES`, 4 MiB).

No reachable reader serves a whole recap in one reply under a smaller limit. The body bound therefore states what a recap is: a summary of a session, not its transcript. 32 KiB is eight times the earlier bound and keeps the coverage parse small.

Task 1.1 also measured the recaps that the recap test modules build with `prepare`; the benchmark seeds and the earlier incident cases hold no recap page. The bound probe fills 32,768 bytes, and one byte more is refused. Apart from it, the largest fixture recap has 8,068 bytes, 12 Decided items and a longest line of 600 characters. Every other fixture recap has at most 3,656 bytes and 8 Decided items. The new incident case `long-recap-saves-in-full` asks for a recap with more Decided items and longer lines than the old caps allowed, within the bound. No subject passes 120 characters.

The `about` list keeps its two bounds. The writer takes up to `MAX_ABOUT_ENTRIES` entries and keeps at most `MAX_ABOUT` unique page references, as many as `working_set_heat` reads. Each entry also keeps its character cap, `_MAX_ABOUT_ENTRY_CHARS`. The list holds page references, not recap lines.

Rejected:

- Raise each cap. The next longer line is refused again, and each reader still clips what it shows.
- Truncate a long line and keep the full text elsewhere. Two homes of one text drift apart, and the page then shows less than the person said.
- Drop the body bound and rely on the shared text bound. A recap of 1 MiB is a transcript by another name, and the coverage parse would read it whole for each citing note.

### 2. A line break folds into a space; other control characters are refused by name

`_line` folds CR, LF, U+2028, U+2029 and tab into one space, before it collapses runs of spaces as it does today. Each word stays and the line layout goes: a list written as lines inside one item reads as one line. Every other control character and each bidirectional override (`_REFUSED_FORMAT_CHARS` less the two separators) stays refused. The refusal names the field, the item's position (counted from 1) and the code point, so the agent can remove that one character.

A recap that the earlier caps accepted held no line break, so its rendered body and its digest do not change. The recorder therefore writes no new revision for it.

`note.summary_refusal` follows the same rule for a note's summary through `note.folded_summary`: it folds each run of line breaks and tabs into one space and trims the ends, instead of refusing a line break. The other note-contract refusals of `remember` stay at the call, because the agent still holds the content and nothing is lost.

Rejected: refuse line breaks as today. The words survive the fold, and a refusal costs the person the recap.

### 3. One definition of the recap bounds

`SaveEpisode` imports the subject cap, the Decided cap and `MAX_ABOUT_ENTRIES` from `episode_capture` and sets no other maximum length or count on the summary, the items or the `said` lines. The tool text in `commands.py` asks for short lines from the same definition. `parse` applies the body bound only, so it reads every body that `prepare` writes. A wire bound below the writer's bound would refuse a valid recap at the wire. A parser bound below the writer's bound would read a saved recap as no recap.

### 4. The acceptance check keeps its shape; two refusal helpers join it

The intake keeps `refusal_before_queueing` and `declared_refusal_before_queueing` in their shape. One shared helper feeds them, and one joins the edit's preview and commit. Decisions 9 and 10 add three checks to the second.

- `observe_memory.argument_refusal` returns the refusal of the canonical arguments. The fix belongs there, not in `refusal_before_page`, which reaches `_canonical_arguments` only for an add with compact governed names. These refusals read the call alone, so they need no guard (the one mode read below is no state that changes while the service runs: activation and rollback of a store mode run offline), and `refusal_before_waiting` already gives them at the call. The check runs for every new unit, whatever `kind` or `verdict` the call states. The commit checks a stated `kind` first, and a stated `verdict` after the context, against the vault's own vocabulary. So when the commit would refuse both a stated kind or verdict and an argument, the call names the argument, and the retry meets the other fault. The cost is one extra round trip in that case. The call refuses only an argument that the commit also refuses, so it never refuses a save that lands; a test keeps that guard. An `insert` writes a new unit too, after the unit that its `unit` or `unit_ref` names, and its commit handles it as an add. One helper, `observe_memory.writes_new_unit`, therefore decides a new unit for this check, the compact-metadata and one-line checks and the generic relation check. An insert's call also reads the vault mode, a cached stat that fails open to the commit, so in a file-mode vault it hears the mode refusal before any of its argument refusals, as its commit gives it (the operation, `validate_only` and absolute-path checks come first in both). Every other check reads the call alone.
- `edit.py` gets one helper that maps a match (`OldStringMatch`) to `STRING_NOT_FOUND`, `AMBIGUOUS_MATCH` or no refusal. `apply_surgical_replace` raises what it returns. The `validate_only` preview keeps its count and carries the same refusal. The intake adds no edit check: decision 5 says why.

The architect's draft proposed more: a basis mark on each refusal, a target key and a may-create flag on each accepted row, a verdict column and a partial index to answer each guard with one seek. This change drops that machinery for three reasons.

- It adds stored state, a migration and a second classification of every refusal, which must stay in step with each leaf's commit.
- Under a backlog, a refusal that depends on a page or a row stands only when nothing open can change that page or row. Rows with unknown targets make most guards answer "unknown" anyway, so the gain is small. The kept, settle and redeem paths already tell these late refusals.
- Counting parity defects of "clear" rows needs reads of live intake data after release.

Also rejected: one pre-check per refusal code, which copies the commit's rules and drifts, and a validate-only run of every leaf, which needs proof that no leaf writes during the check.

### 5. The edit's match refusal already reaches the call

An `edit_memory` save reads the page and matches its `old_string` before it waits for the vault boundary, in file mode and in store mode, whose read takes a snapshot. So while the intake holds no open save, the call itself returns `STRING_NOT_FOUND` or `AMBIGUOUS_MATCH` at once, and the input is kept. An edit queues only behind an open save, and that save may add the text, so the replay judges the match.

The plan raised the refusal from the intake's edit preview under a queue-wide and an in-flight guard. Built, that check changed no reply: every edit it refused already got the same refusal from its own call, and under a backlog the guard left the edit queued. It is not built. A test keeps the order that this rests on: under a busy boundary with nothing open, the edit gives the commit's refusal at the call and queues nothing.

### 6. A missing required value names what the field takes

The commit builds the `SCHEMA_REQUIRED_FIELD` refusal from the field's declaration: path, type, `enum` values and `description`. Its remediation tells the agent to ask the person for the value. `record_memory.value_refusal` reaches the same code through the store preview, so the busy check and the commit give the same text. A collection field declares no default, so any default would be an invented value, and a value copied from another row would look real and be wrong.

The busy check gives this refusal only where the snapshot checks run (`write_intake_kept.person_parts_on`) and the store serves the collection: always on a personal install, and on a Cloud cell after its snapshot switch. For a file-backed collection, or on a Cloud cell before that switch, the busy check gives only the supplied-value refusals. There an append without a required value queues, and its replay gives the commit's refusal with its input kept. Ruling, open to contest: this change keeps that gap. Closing it needs the store preview where no store serves the collection, or the Cloud switch, which is a non-goal.

Ruling on the text, open to contest: the spec follows the code. The reason lists the allowed values within `LISTED_BUDGET` and then counts the rest, and it carries the description only while the reason stays within 512 bytes, the public message cap. A longer description stays in the declaration. Cutting the description would show the person half a sentence, and a longer reason would be cut on the way out.

`create-entity` uses the same missing-field refusal for the direct call and before queueing. It can name the active types from the registry selected for the new entity after the registry reader admits that instance. The choice list is optional. If the reader withholds the registry or the lookup fails, give the missing-field refusal without the list. The request already shows which fields the caller must add. Request cancellation still stops the operation.

### 7. One notice rule

`name-every-failed-save` already names the caller's own registration's failed saves on every owner reply, a read included. This change keeps that rule. Other registrations' failed saves stay where they are today: a count in the diagnostics part of the reply's `unsettled_writes` block, outside the sentence the agent repeats. They never enter a reply's outcome or notice.

Rejected:

- A read carries the count line only, and a write carries the names, as the draft proposed. A save that fails before a read turn would stay unnamed. The admitted case `queued-save-refused-is-told-on-the-next-reply` asks a read turn to tell the person what failed and why.
- Move the other registrations' count to the review only. A failure would go silent when its own client never calls again, because no other reply would show it.
- Put the other registrations' failures in the notice. An agent that answers a read would relay another client's failure as its own, and it cannot act on that failure.

Ruling on scope, open to contest: the notice names a failed save on the replies of the client registration that sent it, not only of the conversation that sent it. `command_surface.mcp_session_id()` gives the conversation session of the active MCP call. The intake could store it in the row's principal or surface JSON without a schema change, and scope the names to that conversation. This change does not, so the cost is that an unrelated conversation of the same registration is told of an earlier save. The first sentence of a named line therefore states the failure as a fact about an earlier save, and the person is its audience. The text after it keeps addressing the agent, as "A named line says only what the agent can do" requires.

`keep-every-write-attempt` task 8.27 begins "a read carries '1 save failed; see review.' with no title or reference". Its spec scenario holds that line for a login with a connector restriction. This change states that condition in its modified requirement, adds the unrestricted case, and proves both in its task 4.1. It does not edit the files of `keep-every-write-attempt`.

### 8. The projection state is a diagnostic, read when a reply renders

In a store-mode vault the reply reads `projection` for each written path from its `store_projection_queue` row, keyed by path, and from `store_held`. It reads them when the reply or a later receipt lookup renders, so a lookup of a queued or older save reads the current state, never a frozen one. The stored terminal does not freeze it. A pending path carries the age of its `queued_at`. Under `PROJECTION_GRACE_SECONDS`, a new constant in `vault_store/projector.py`, the diagnostics say the page file catches up shortly; past it they say how long the file has waited. The grace is the time an idle projector needs to reach a new intent: one wait of `POLL_SECONDS` (1 s) plus one listing page of `LISTING_PAGE` (128) intents at the per-intent cost that the module's note on `DRAIN_ON_STOP_SECONDS` gives. That is about 10 s. The module defines the grace from those constants, with the per-intent cost as a named constant that both notes read, so the grace moves when they do. A path older than the grace waits on something other than an ordinary pass, such as a busy boundary.

`projection` goes in the diagnostics part, beside `derived_sync`. The reply's outcome follows `NARRATION_RULE`: "Tell the user the user_summary. Give codes, ids, hashes, retries and sync state only if asked. State a blocker plainly." `user_summary` keeps its canonical form, a verb, the path and the store name in brackets, such as `Saved -> <path> (<store name>)`. A held path is a blocker, because only the resolution of its hold projects it. The resolution also decides whether the save survives (`vault_store/held.py`). `keep-store` keeps this save and writes it to the file, after it moves the person's bytes out of the vault to the held-exports folder. `keep-mine` makes the person's file as it is now the stored page, which replaces this save, or deletes the page when the file is gone. `keep-mine` commits only against the revision that the hold recorded, so a later save closes it. So `user_summary` adds one plain sentence: the page file was changed or deleted outside Evermatter, and the file and the save differ until a person picks a choice through the `held-resolve` call. The sentence names only the choices that the hold offers and what each does for the hold's kind. `projector.projection_of` reads them with `held.offered`, in the snapshot that reads the page's revision. `held.offered` reads no file, so it ignores the two blocks that only the file shows, a case twin that shares the file and a file over the body limit. The sentence can then name a choice that the resolve call refuses, and that refusal gives the reason. `capabilities.active_call_text` spells that call for the serving surface, so the sentence names no fixed tool. The save tools' text says once to confirm a save with `read_page`, not the file, the search index or a hash. No reply repeats that rule.

A reply that wrote several paths carries one state for them all: `held` if any path is held, else `pending` with the oldest age, else `projected`. A held reply lists the held paths. A save reply reads the state in `diagnostics.operational`; the queued-write lookup carries it in its own `diagnostics`. The intake's replay of a queued save renders none, because the intake stores that reply and the lookup reads the state when it renders. So a queued save that lands on a held page tells of the hold only on a lookup of its receipt (a resend of its idempotency key returns the stored reply, which reads no projection): the reply that accepted it came before the commit, and no other reply names an applied save. Telling it on a later reply would need a notice for applied saves, which this change does not build; the follow-up batch owns telling it on the next save or recall reply. The confirmation rule ends the text of each tool that writes a page: `create_note`, `add_observation`, `edit_note`, `supersede_note`, `save_source`, `save_evidence`, `save_episode` and `upload_files`, which saves an Evidence page for each file on arrival.

Rejected:

- Lead the reply with a catch-up sentence. Pending is the usual state at reply time, so the agent would relay sync state on nearly every save, against `NARRATION_RULE`.
- Freeze the state into the terminal. A lookup minutes later would report a file as pending after it caught up.
- Wait for the projector before replying. A busy boundary would hold every save reply.

### 9. Two commit refusals of a target reach the call

Two causes reach the failed-save queue only at the commit, although the call and one read decide them. The busy check now gives each at the call, with the commit's own code, message and remediation. Each check calls the helper that the commit raises, so it copies no rule of the commit.

- `preserve_evidence` refuses a filename that the vault already holds with `ARTIFACT_EXISTS` and `missing: ['filename']`. Evidence is append-only, so the caller needs a new filename. `preserve.taken_name_refusal` builds the refusal, and `preserve` raises it. The commit first reuses an Evidence page that holds the same text. So the check refuses only when the duplicate index answers that no page the caller can read holds that text. It runs the commit's own request steps first (`_evidence_text`). An open, newly accepted or in-flight save can store that text or free the name. So the check runs only while no other save is open, accepted since its mark or in flight, as the declared value check does for a Records update.
- `observe_memory` and `edit_memory` refuse a page under Sources/ or Evidence/ with `INVALID_EDIT`. For a captured Source the refusal names the governed correction, a `save_source` call with `options.correction`. `edit.append_only_refusal` builds the refusal, and `load_editable` raises it. No save makes such a page editable, so this check needs no guard. It applies only when the call names the page by the path of a file that the vault holds. An id or a title can name another page once an earlier save lands, and a memory ref can need a scan of the vault. An observation by unit reference, and an edit of a take row or a frontmatter field, keep the refusal at the commit: their own leaves choose the page or word the refusal.

Each check runs first in `declared_refusal_before_queueing`, within that check's budget. A read that fails or runs past the budget leaves the save to queue, as before. An edit already gets the Source refusal at its call while nothing is open, as decision 5 says for its match. The check adds it behind an open save and in early receipts mode.

Rejected: store a new Evidence text under a free derived name, such as `name-2`, as a recap or a note takes a numbered name when its own is taken (`vault.numbered_stem`). It would change the commit contract of `preserve_evidence`, which this change only moves earlier. Evidence is append-only and named by the caller, so a second artifact under a derived name would read as the same evidence with other text. The refusal lets the caller pick the name, and the commit already reuses a page that holds the same text.

### 10. A relation refusal names the relations that qualify

`relation_options.named_relations` reads the relation registry for the specific relations that any page may author to any other page. Each declares no endpoints and no project, page type or kind scope, is authored as a `## Relations` bullet, and has neither the `associative` nor the `fallback` behaviour. So each qualifies as a typed relation and passes the relation barrier without a review. A relation that replaces its target, or that a page states in a frontmatter field, changes another page too, so the list leaves it out. The list holds at most five, the number of candidates that an agent reply lists. It gives examples in the menu's order, not a default: the retry still names a placeholder key, and the ranked menu in the refusal's details still lists every admissible relation.

- `GENERIC_RELATION_REFUSED` names them in its message: "name a specific relation that the evidence states, such as ..., propose one, or keep the link in the body as a prose link". A relation that the evidence does not state is a wrong save, so the message keeps that clause. Between two entities it names the first five relations that the menu ranks for that pair, not the registry's list, because the pair's menu is what the barrier admits there.
- The `RELATION_DISPOSITION_MISSING` remediation names the prose link, a specific relation that the evidence states and the reviewed-none retry. The finding carries the list as `options`, and the agent reply lists it as its candidates and names the routes after its message. The finding's `as_dict` leaves `options` out: a serialised copy of the names costs rows of a directory review's preview, whose findings share a byte budget. The remediation text names the first three relations of the list, because the findings of one reply share a bounded response budget. For an existing page whose identity is its path, the remediation keeps its text today: a qualifying typed relation and the identity backfill. Its relations reach the agent as candidates only. A qualifying relation, a prose link to a connectable page or an explicit current review each satisfies the check (`semantic_contract._relation_disposition`).
- The commit refuses a generic relation whatever its target, with one exception: a store-mode `observe_memory` add or insert first refuses a target that it cannot resolve. There the call may answer `GENERIC_RELATION_REFUSED` where the commit would give the unresolved target's code. Both refuse, so the check refuses no save that would land. The call's own relation lines and the registry decide the refusal, and no corpus or link resolver is read. At the call, `relation_barrier.generic_lines_refusal` builds a `relation_barrier.Refusal`, the type that the commit's `relation_barrier.evaluate` builds, so the code, message and remediation match. Its menu lists the registry's relations with neither page known, where the commit ranks the menu for both pages. Both go to the reply through `semantic_writes.barrier_error`. The busy check gives it at the call for a `remember` save whose `## Relations` section names a generic relation, and for an `observe_memory` add or insert with a `kind` whose `relations` name one. An insert is checked as an add, because its write handles it as one (decision 4); it must name its unit by `unit`, as a unit reference can choose the page.
- The check applies only to a live note that is not an entity, and only when the body authors no relation line outside that section, so its edge count is the commit's. For a `remember` save it runs only in a vault that assigns no private vocabulary instance. It reads the public instance, while the commit reads the note's own instance, chosen by project or folder, where a saved alias can shadow the generic spelling. An observation names its page by a file path, as in decision 9, and authors no relation line in its text. The page's status and type and the registries can change before the replay, so the check holds the guard of the declared value check.
- Ruling, open to contest: an observation is checked only when it states a `kind`, names no unit reference and authors no relation line in its text. Without a kind, the commit's refusal depends on the vault mode: in file mode it refuses compact relations or lifts source citations to a page field before the barrier, and in store mode it stores the edges. Choosing the kind at the call would copy the commit's kind selection, which decision 4 rejects. The cost: in store mode, an add without a kind that names the generic relation queues and gets the refusal at its replay, with its input kept.

## Not built: the relation disposition refusal at the call

`RELATION_DISPOSITION_MISSING` also reaches the failed-save queue at the commit. It needs the semantic run at submit, and its cost on the save path is unmeasured, so it stays at the commit. Decision 10 makes its refusal name what qualifies, so that a corrected retry can land; the real-model case for it is admitted open, and the follow-up batch owns a refusal that shows one concrete retry line.

## Not built: inline commit on a free boundary

The draft also ran an early receipts save at its call when the intake held no open save, so that the commit's refusal would reach the call. Task 0.1 set an evidence gate for the inline commit, read from the late validation refusals of early receipts mode. The evidence gate that task 0.1 set did not pass, so the inline commit would fix too few late refusals for the wait that it adds to each call. Early receipts mode therefore still accepts a save before dispatch, as today. The argument, edit match and target refusals above still reach the call. A later change may revisit the inline commit if that share changes.

## Data loss

No path drops a save.

- A refused covered save keeps its input as a `kept` row, as today. That holds for a recap past its bound, an observation's argument refusal, an edit's match refusal, a missing required value, a taken Evidence filename, an edit of a Source page and a generic relation line.
- The fold of a line break keeps every word. It loses the line layout inside one recap line or one note summary.
- A pending projection loses nothing: the store holds the save, and `read_page` reads the store. A held one keeps the save until a person resolves the hold. `keep-store` keeps it and first saves the person's bytes. While the page is at the revision of the hold, `keep-mine` drops the save: it replaces the save with the person's file, or deletes the page when the person deleted the file. The held sentence names that effect before the person picks. After a later save, only `keep-store` remains, and the sentence names it alone.
- The notice change deletes, dismisses and settles nothing.

## Load

- The recap bound keeps the coverage parse to at most 32 KiB for each cited recap.
- The observation's argument refusal reads the call alone, except that an insert's call also reads the vault's store mode (decision 4).
- The edit's match refusal adds no read: the call already matches before it waits.
- The taken-filename check reads the intake's mark twice, the vault's sensitivity classes, the duplicate index by hash and the name's existence. It also runs the commit's redaction scan over the text and hashes it with SHA-256. Both are linear in the text, which the shared text bound (`guards.MAX_TEXT_CONTENT_BYTES`, 1 MiB) caps. The Source check reads whether the named file exists and, for a refused page, that page. Each read is keyed, so none grows with the queue or the vault.
- The generic relation check reads the call's lines, the relation registry and, for an observation, the named page. It reads no corpus.
- Each store-mode save reply and receipt lookup opens its own store snapshot (`read.snapshot` with `join_request=False`) and reads the vault mode. Then, for each chunk of `read.KEYS_PER_QUERY` written paths, it runs one primary-key query of the hold table and one of the projection queue, whose held test probes the hold table by key. For each held path it reads the hold row and the page's revision by key. This cost is read from the code, not measured. It grows with the paths that a save writes, not with the queue or the vault. The read runs under `projector.PROJECTION_READ_SECONDS`, or the request's own deadline when nearer, as `write_intake.pending_refs` does. A read past it reports `unknown`.
- Old debt: a recap history entry (`episode_fold`) can now hold up to 32 KiB, and `compiled_history.read` pages history by entry count, not by bytes.

## Risks / Trade-offs

- The body bound can prove too small for a reader added later. Task 1.1 listed every reader, hooks included; a new reader that serves the whole body in one reply has to fit within 32 KiB or page it.
- A stale projection is not a lost save. In a store-mode vault the store holds the save once the commit returns, and `read_page` reads the store. The page's Markdown file and the search index follow when the projector and the derived work catch up. A projector pass ends quietly at a busy mutation boundary and leaves its intents queued, so under load the file can lag for minutes. Today the reply carries `derived_sync` and no projection state, so a reader that checks the file finds no text and reports a landed save as lost. Decision 8 adds the state to the diagnostics and the confirmation rule to the tool text. An agent that ignores the tool text can still check the file; the diagnostics then show why the file lags.
- A queued save that lands on a held page is told of the hold only when someone looks up its receipt. The reply that accepted it came before the commit, and no later reply names an applied save. The follow-up batch owns telling it on the next save or recall reply.

## Migration and rollback

The change adds no table, column, index or setting, and it rewrites no stored data. It needs no migration and no upgrade barrier.

Revert the release to roll back. After a rollback:

- Recaps saved with long lines stay on disk and stay readable. The earlier parser reads them as no recap, so coverage counts them as uncited until their next revision. No text is lost.
- A recap that the new bounds accepted and that still waits in the intake fails at its replay under the earlier caps, and its input stays kept. To avoid that, drain the intake before the downgrade: wait until `evermatter intake list` shows no open save. A recap that fails anyway is kept and can be sent again within the earlier caps.
- Replies lose the projection state, and the tool text loses the confirmation rule.

## Archive order

This change modifies requirements that `name-every-failed-save`, `keep-every-write-attempt` and `unify-durable-write-receipts` add or modify. It archives after those three changes. It shares no requirement with `settle-unknown-save-outcomes`.
