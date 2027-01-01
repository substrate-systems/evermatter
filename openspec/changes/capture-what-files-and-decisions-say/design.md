## Context

The saving agent knows what a file shows, which subject a save belongs to and whether a decision replaces an earlier one. The server knows the registries, the person's collections and what is already in force. Today neither side passes on what it knows: Evidence titles are the file name, only `save_source` takes a domain, and a newer decision in another note leaves the older one in force.

Sources: the Continual Orchestration Bench (arXiv:2612.00604v1) shows that policy shocks and lossy corrections defeat agent memory. Letta's "Evaluating Memory in Production Agents" separates memory generation from memory use; this change improves generation.

## Decisions

### The agent names the file; the description is the fallback

For a call that saves one file, `save_evidence` takes an optional `title`. The page title is that `title`; else the first sentence of `description`, cut at a word boundary within the title limit; else `Evidence: <file name>` as today. A call with several files keeps each file's name, because one caption applies to every file in the call and one title would make the pages indistinguishable.

- Rejected: a required `title`. Upload completions and older clients send none.

A title from `title` or `description` counts as set by capture, and the sidecar stores a marker that says so. Media extraction keeps it: the re-render passes the stored title to `_render_sidecar` (`media_processing.py`), which today re-renders `Evidence: <file>` and leaves a custom heading behind as a preserved note. Where capture set none and extraction produces a caption, extraction may set the title once; desktop media ingestion owns that step and agrees its wording.

### A domain on every save tool, landing where the settings read it

`create_note` and `save_evidence` take `domain`, as `save_source` does. The key lands in the page's `topics`, the field that the capture and recall settings read (`vocabulary_topics.page_domain_origins`), so the person's per-domain settings reach the save. Task 1.1 checks whether `save_source` writes `topics` today and makes it do so. `save_source` keeps its `domain` field too, because it places the Source and `find_types` reads it; `topics` is what the settings read. A comment at the write says why both stay.

A key that the registry lacks is registered on first use, and a near miss of a registered key is a warning that names the registered key, both as `save_source` does today. The vocabulary stays open, and the person never has to manage it. The shared resolver is not changed.

- Rejected: refusing every unregistered key. It closes an open vocabulary that the canonical spec keeps open, and asks the person to manage it.
- Rejected: refusing a near miss. Near misses are often distinct real words (`source_taxonomy.py` keeps them as warnings for that reason), and the only way past such a refusal is a hand edit of the registry.

A correction with `reclassify_source` moves the domain in `domain` and in `topics`, because the settings read `topics`. It writes into its history entry which topics it added and which it removed, beside the earlier path, kind and domain. A revert does the opposite of that entry and nothing else, so it gives back what the correction took and leaves what the person set since. A later correction takes the old domain out of `topics` only when capture or an earlier correction put it there: the entries say so, and an entry without the lists is from a release that changed no topics. A correction adds the new domain also to a Source saved before capture wrote `topics`, so the settings reach it from then on. A topic that the registry resolves to the domain counts as the domain, whatever its spelling.

The cost: on a Source that was never corrected, the page cannot show whether capture or the person wrote the domain into `topics`. The first correction takes it out in both cases, and a revert gives it back. A history entry whose topic lists are malformed refuses a revert and a later correction, and the person repairs that entry by hand.

- Rejected: having the settings read a Source's `domain`, with no copy in `topics`. It is one place instead of two, and it reaches every earlier Source. But the settings of a domain would start to govern all of those Sources at the upgrade, which nobody asked for. Recall, maps, profiles and media extraction read `topics` as well, so each needs the second field or disagrees with the settings about the page's subject.
- Rejected: working out the added topic from the page alone. When the new domain is already a topic, the two are one entry, and an undo deletes what the person set.
- Rejected: recording only whether the new domain was a topic already. It does not say whether the correction wrote one, so a topic that the person set later is deleted.
- Rejected: keeping the full earlier `topics` and restoring them on a revert. A topic that the person added after the correction would be lost.
- Rejected: leaving `topics` alone on a correction. The old domain's settings would keep governing the page.

### The server finds candidates; the agent supersedes on the old page

A save whose category carries the registry trait `standing` (a decision, a rule) gets, in its reply, up to three earlier `standing` units that are still in force and sit on pages sharing a domain, project or topic with the save, as `possible_supersedes` with a ref and one line each. Only a caller from whom nothing can be withheld gets a list. Any other caller gets the not-checked warning, and its subject is never read: a list, a silence or a warning that followed from the subject's pages would tell it that withheld pages exist. The cost: such a caller is told before every standing choice to search for earlier ones itself, also when nothing is withheld on that subject. Recall's own relevance score ranks them within that shared subject; up to three are listed, so a tie needs no rule. A save with no domain, project or topic gets none.

`create_note` and `add_observation` already take `preview`; a preview of a standing save returns the same `possible_supersedes` without writing. The agent saves the choice and reads the list from the committed reply. A non-empty list also puts one sentence at the head of the reply's `next_action`: supersede a replaced candidate on its own page, or name the candidate when it is unclear which. A real-model run showed that a reply that only listed the candidates left the agent asking the person for a go-ahead. When the new rule plainly replaces a candidate, the person's statement of it is the confirmation (`a-stated-correction-needs-no-second-yes`, D2). The agent then writes it with `add_observation` and `replaces` on the earlier unit's page. Recall already reads that same-page edge: the old unit stops counting as in force, and the standing rule carries what it replaced ("A Standing Rule Carries The Rule It Replaced"). The new note keeps its copy of the rule, which is current and does no harm. When the earlier page is not writable for the caller (a Source, a read-only or restricted page), or the agent is unsure the new rule replaces the old one, the agent names the candidate to the person instead.

The list is the standing-rules block that recall reads, over the pages of the subject that the catalogue's indexes name (declared topics, project keys and topic carriers). It is pinned when read, then decided again for the caller and passed through the egress filter when the reply is built, as recall's block is at terminal egress. A reading that is cut by its page or time bound, or that the block reports as partial, shows a warning instead of an empty list. Under the save's answer budget the reading takes a share of the window that is left. It opens only the pages whose indexed rules rank first for the save, because parsing every page of a busy subject held the save back. A page that changed since the catalogue's last fold is read itself, so a decision saved a moment ago is found; when those pages cannot be named, the reply says that the subject was only partly checked.

No new argument: the edge is the existing same-page supersession.

The dispatcher reads a preview's candidates inside the store snapshot that it opens for every read-only call, with catch-up and the tool as holder. It reads them inside the call's disclosure boundary. It decides the list for the caller just before the terminal egress filter, as it decides recall's block, so the call's receipt records each unit. A real save reads its subject before the save runs or queues, because a queued receipt carries the list. That reading holds one store snapshot of its own, because a connection for each page cost more than the pages, and closes it before the save runs. The save itself holds no snapshot. Once anything commits, a pinned revision makes the save's own reads on the store thread refuse with `VAULT_STORE_SNAPSHOT_CHANGED`, and the save's own commit counts. The reading and the reply each collect their decisions apart from the save's, and the reply's receipt records both. A fault in a reading shows the not-checked warning, never an empty list. On a preview, a fault that the dispatcher converts, such as a spent read budget, reaches the dispatcher.

A resend of a save gets the not-checked warning and no list. Its reading may come after the first send's commit, so the subject may hold the save's own rule, and the reply would tell the agent to supersede it. The intake knows a resend when it admits one, because it finds the earlier send's receipt or claim, and it tells the reading so. A direct save's retry that the intake does not know carries `replayed`. A first send keeps its list, also when it is slow and its reply says "Not confirmed yet", because its reading ended before the save ran. The cost: a resend does not repeat the list that the first reply carried, also while the save still waits, and the agent is told to search for earlier choices itself. The same words sent again without an idempotency key, once the window for identical calls has passed, are a new save and get a list, which can name the first copy's rule.

- Rejected: reading from the reply whether the save may have landed. A receipt that was not settled, after a restart for example, says `committed: false` though the save landed, and the first reply of a slow save looks like a resend's.
- Rejected: leaving out the save's own rules by comparing their text with the page. A save rewrites what it stores, a short wikilink for example, so the comparison misses the save's own rule.
- Rejected: storing the first reply's list for its retries. Pages and permissions change between the two, and the list is decided for the caller when the reply is built.

- Rejected: a second snapshot for the reading. The store contract allows one per read-only request, and a preview right after a save could then read lagging rows.
- Rejected: no candidates on a preview. The preview scenario promises the same list without a write.
- Rejected: reading a preview's candidates before the dispatcher. It needed a second copy of the dispatcher's read-only test, and the reply's guard ran after the disclosure boundary closed: its decisions went unreceipted, and it opened readers outside the request snapshot.

- Rejected: a filtered list for a restricted caller. The time that withheld pages take can cut the reading, so the reply would still differ from that of a vault without them.
- Rejected: a cross-page `supersedes` link. Recall applies supersession on the same page only, deliberately, because an edge on another page may sit on a page the reader cannot see (`working_set_currency.py`). Recall accuracy keeps cross-page reading deferred, with itself as owner.
- Rejected: superseding automatically on similarity. Two decisions on one subject can both hold.
- Rejected: no server help. Agents rarely search before saving, which is how an older and a newer decision on one subject stay in force together.

The supersession reference keeps its rule for claims: a refuted claim keeps its verdict and is not superseded. It adds that a decision, rule or plan that the person replaces is superseded on its own page. The capture check names standing choices, not "conclusions".

### A file brings its row through the skill

The capture skill's file step says: when a file shows a row of a collection, such as a meal or a purchase, find the collection with `query_records` and add the row in the same turn, beside the file. It applies whether the file is saved with `save_evidence` or `save_source`. The server suggests no collection.

- Deferred: a server-named candidate collection. Every attempt needed a selection that is filtered to what the caller may see and ranked on one scale; a later change can build it on the audience-filtered routing targets (`due_state.routing_targets`).

### A named place is part of its event

The capture skill's event step says to keep a named venue in the event's row, in a declared field or `new_fields`, or in the event's note line. Skill text only; no code.

## Proof

Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch, each with a tool-argument oracle; admission of each new case at three draws. Proof budget: no metered spend; the runs use a subscription actor:

1. A meal photo with a caption, in a vault with a meals collection that an agent created earlier: the Evidence page title says what it shows, and a row lands in that collection.
2. A newer decision on a subject with an older one in force on another page of the same domain: the agent supersedes the older unit on its own page, and recall then serves the new rule with what it replaced. Not proven yet: with the list in the reply, the model did not do it reliably, so the change ships the list and not that outcome.
3. A note about a registered subject: its `topics` hold the registered key.
4. An event at a named place: the place lands in the event's row.

Then the read-only recall measurement that found the Evidence gap runs again with its own method on saves made after the release, by its owner (continuity discovery).

## Risks

- Each save with the `standing` trait runs one bounded retrieval within its shared subject (three candidates). The cost is a recall-sized query on a minority of saves.
