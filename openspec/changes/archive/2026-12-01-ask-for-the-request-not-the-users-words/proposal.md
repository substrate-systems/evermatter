## Why

The Claude plugin directory's policy refuses a plugin when a tool that does a real job has a "required field for the user's own messages, copied word for word", shown in the field's schema description "with wording such as 'exact' or 'do not paraphrase'". The directory asks that such a field be removed, or ask only for what the tool needs to do its job.

The finding names no field. Two public field descriptions match it: `recall_context.turn` ("The user's message, word for word; never a summary.") and `save_episode.said` ("Up to three verbatim user statements."). Neither is schema-required, so "required" in the finding is read as "asked for". The server instructions, the activation carrier line, the shipped skill, the activation hook text and the CLI help repeat the same demand. Five more texts use the word "exact". The same hosted server backs the pending Claude connector listing, so a fix serves both listings.

## What Changes

- `recall_context.turn` asks for "The current request to find context for, not the conversation." The tool summary says it recalls for "the user's request".
- `save_episode.said` asks for "Up to three facts the person stated." Recaps begin to read a listed Said section, so that a later release can list restated items instead of quoting them.
- Every other surface that tells an agent to pass the user's words verbatim uses the same wording: the server instructions ("with their request as turn"), the activation carrier line and its copy in the shipped skill, the skill's engagement, recall, page-types and workflow-skill references, the native activation hook text, and the `exomem activate` CLI help.
- Eight more texts drop copying wording and keep their meaning: `memory_settings.why` ("in their words"), `save_evidence.text` ("The text to keep, unchanged."), the `save_source` summary ("exactly as it came"), the `add_record` summary ("Keep the user's words"), the `query_records` summary ("Find a stored title"), `edit_note.span` ("The claim's stored text"), `query_records.title` ("The full title as stored") and `upload_files.size_bytes` ("Source size in bytes"). The main skill's description and seven skill lines that spoke of the user's words now speak of the request, what the user said, or plain words.
- `conversation.focus` and the skill's engagement reference contrast `focus` with `turn`, not with "the user's words".
- A new requirement defines `turn` as the request as the agent states it, and says what `origin: turn` and the conversation carry then mean.
- A new requirement states that no public tool field asks for the person's own words copied word for word.
- Activation code and the hook's own REST call are unchanged.

## Capabilities

### Modified Capabilities

- `conversation-aware-activation`: "Remote agents are told how to pass the conversation" asks for the current request in `turn`; "Attachment-derived cues travel in focus and never as authority" scopes its rules to cues in `focus`; a new requirement defines `turn` as the request as the agent states it.
- `command-surface`: a new requirement keeps public tool fields from asking for the person's own words copied word for word.

## Impact

- Public surface: eight field descriptions, four tool summaries and the server instructions change. The MCP discovery fingerprint changes, so the ChatGPT pending digest advances and connectors refresh after release.
- Agents now restate the request, and sometimes copy an earlier subject or an attachment's names into `turn`, where the old surface put them in `focus`. A real-model check of both surfaces, with and without the plugin's skills, found that the new surface lost no more cases than the old one.
- Provenance: an anchor labelled `origin: turn` was reached by the agent's statement of the request, which can name what the person only pointed at, an earlier subject or an attachment. Such an anchor resolves with the turn's full authority, where the carry or `focus` gave it less.
- Alias learning: when the agent names the page the person meant and the turn never reached it, the learning sensor records a naming miss for that page, and its advisory shows the turn's words and offers to save a name. Those words are now partly the agent's. The agent may save the name without asking, under proactive capture and the advisory's rule to save only the person's own words for the page. This change keeps that rule as the guard and does not change the sensor.
- Cache: a request with a `conversation` is neither served from nor stored in the packet cache. How often agents send one depends on the client and on whether the skills are loaded.
- Release: the directory is assumed to read tools from the hosted server that the plugin names, because the plugin folder holds no tool schema. A resubmission therefore waits until the hosted server runs this release.
- Out of scope: the directory resubmission and the listings, which the directory-plugin programme owns.
