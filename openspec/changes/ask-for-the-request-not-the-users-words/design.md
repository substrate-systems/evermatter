## Context

The Claude plugin folder ships skills, `plugin.json` and a `.mcp.json` that names the hosted Evermatter server; it holds no tool schema. The finding describes wording in a field's schema description, so the scan is inferred to read tool descriptions from the hosted server. Whether it also reads the server instructions and the skills is not known. This design treats all three as read.

Activation matches the words of `turn` against the catalogue and treats `turn` as the person's intent, apart from `conversation.focus`, which holds the agent's cues. The `origin` label tells the two apart. The conversation carry runs when the turn's surface wording only points ("that", "her") or elides, and it serves the carried anchor as `partial` with a capped budget. `save_episode.said` keeps a few things the person stated, quoted in the recap's Said section.

Sources consulted: Anthropic, "Writing effective tools for agents" (2025): describe what a parameter is for and let the agent supply it.

## Decisions

### D1. Reword both fields, keep both

The directory offers two remedies: remove the field, or have it ask only for what the tool needs. The operator chose to reword. `turn` reads "The current request to find context for, not the conversation." `said` reads "Up to three facts the person stated." `said` stays because it keeps what `decided` cannot: a stated constraint or reason, such as a budget ceiling or a health reason, that later sessions need and that was never a decision. Its wording asks for facts and names whose facts they are, not for the person's sentences.

### D2. One wording on every surface

The server instructions, the carrier line, the skill scaffold, the hook text and the CLI help all told the agent to pass the turn verbatim. A schema that asks for the request beside instructions that demand the literal words contradicts itself, so every surface changes in this one change. The hook's own REST call still sends the raw prompt that the client handed it: that is the client's software reading its own input, and no field asks a model for it. The main skill's description and seven skill lines that spoke of "the user's words" or "the owner's own words" now speak of the request, what the person said, or plain words; other skill text was reviewed and asks for no copy of the person's messages.

### D3. What stays, and the recap's Said section

- `conversation.recent[].text` takes excerpts of earlier messages. It asks for relevant excerpts within bounds and names no copying rule.
- `save_source.content` is "The original text": keeping an original that the person hands over is the tool's job.
- The lookup fields keep their meaning in other words: `query_records.title` is "The full title as stored", because `find_title` matches whole titles only; `edit_note.span` is "The claim's stored text"; `save_evidence.text` is "The text to keep, unchanged."; `upload_files.size_bytes` is "Source size in bytes". None of them is the person's messages.
- With the new `said` wording, agents restate items, so quoting them as blockquotes would put words in the person's mouth. The recap should list them instead. After a rollback to a release that cannot read a listed Said section, a listed recap yields no Decided lines, and revising it clears its ingestion record, so this change makes the parser accept the list form now, and task 3.4 switches the rendering in the first release after this one. Recaps written in between quote restated items, and they stay that way. Under the new wording, agents restate the items.

### D4. `turn` becomes the request as the agent states it

With the copying rule gone, agents restate the request. They name what the person pointed at, and sometimes copy an earlier subject or an attachment's names into `turn`. A field wording that sent inferred names to `focus` was tried and did not change this, so it was dropped. Whatever the agent writes into `turn` resolves with the turn's authority: the carry does not run, and the anchor's origin is `turn` or `turn_and_focus` where the old surface gave `focus` or a capped carry.

A new requirement records this. `turn` is the request as the agent states it; in the hook path it is the person's prompt itself. Where the capability speaks of the user's words or what the user said, it means that stated request. Cues the agent writes into `turn`, attachment names included, take the turn's authority; cues in `focus` keep the focus rules. The attachment requirement is modified so that its rules speak of cues in `focus` and say "never count as the request"; its attachment and media prohibitions stay as they are. The origin requirement ("Focus is resolved as part of the current turn") is not modified here, because another active change, `recognize-situations-and-project-methods`, modifies it too; two deltas of one requirement would overwrite each other at archive. The definition covers its wording until that change archives, and that change should take the same definition. Alias learning fires only when the agent names the page the person meant and the turn never reached it. It records a naming miss for the page, which stores no words, and its advisory shows the turn's words and offers to save a name. The agent may save that name without asking, under proactive capture and the advisory's rule to save only the person's own words for the page. With restated turns, that rule is the only guard against saving the agent's wording as a name; this change keeps it and does not change the sensor. The skill now says the advisory names the words of the turn.

The risk is that a wrong inference passes as the request. The check below covers it with negative twins, where any served anchor is wrong, and with cases where "she" or "it" could mean either of two subjects.

### D5. Fit the existing size limits

The tool-schema budget has per-tool ceilings and a total, the server instructions have a 900-character bound that the spec forbids raising, and the bootstrap profile runs close to its ceiling. The carrier line gets shorter ("with the request."), and every limit holds without a raise.

### D6. Prove it on real models before release

Fresh headless Claude Code sessions (Sonnet, one draw) ran against an isolated server on the conversation benchmark vault, one arm on the old surface and one on the new, on the same cases:

- with each arm's directory plugin skills loaded: the group's rich single turns, its multi-turn and attachment cases, and its multi-turn negative twins, most of them pronoun negatives;
- without skills, as a client that reads only the tool schemas: the 35 negative twins;
- in both configurations: four invented cases in which "she", "he" or "it" could mean either of two subjects named earlier.

Each multi-turn case is one prompt that shows the earlier messages and then the new message. Each recorded call is scored as sent, `turn` with its `conversation`, under the benchmark arm that matches what the agent sent. A missed gold anchor, a served poison or a false resolution counts as a loss; a mismatch in the `origin` label alone is counted apart, because the new surface changes labels by design (D4). The arms are compared case by case on the cases that only one arm loses.

The check passed: in each configuration, the new surface lost no more cases than the old one. The run record, with its case counts, is kept outside this repository.

Limits: one draw, Claude only, English only. The `said` wording, the main skill's description and seven skill lines changed after the recall runs; one of those lines says when to pass `conversation`. Multi-turn context is shown in one prompt, not as live turns. Server and scorer ran without embeddings. ChatGPT agents see the same fields and were not tested. Alias learning is not measured.

### D7. Release order

This change ships in an ordinary release, under the listing procedure (`docs/cloud-plugin-distribution.md`, "Updating an existing listing"). The change regenerates the directory edition's plugin folder, `plugins/cloud/generated/claude`. The directory-plugin programme's plan has the portal observe a new folder version through the tracked branch at the release, and leaves the review action to the operator. So no merge or release submits anything by itself. The directory-plugin programme starts the review once the hosted server serves the new discovery fingerprint, and writes "what changed" in the submission.

## Risks

- A later model may restate requests worse. The proof is one draw on one model.
- A request with a `conversation` skips the packet cache, and how often agents send one depends on the client and on whether the skills are loaded. Recall latency per route is the production signal to watch after release.
- An agent that copies an earlier subject into `turn` can serve a wrong anchor with full authority. The old surface makes the same mistake through `focus`.
- `conversation.recent[].text` is required inside each optional `recent` entry and holds excerpts of earlier messages. It asks for relevant excerpts and names no copying rule. If the directory flags it, the response is that `conversation` is optional context, and the field can ask for "what earlier messages said that bears on the request".
- The directory may still read a field as asking for the person's words. A further round costs a fingerprint, a digest advance, a connector refresh and a scan.
