## Why

The owner wants to see and change how Evermatter behaves for them through one friendly layer, and to see what Evermatter is doing for them. Today that sits behind three door operations and two review actions: `settings.inspect`, `settings.set`, `settings.clear`, `review.set_family` and `review.set_envelope`. They speak in internal terms. A read of `settings.inspect` returns a revision hash, a receipt id, the envelope protocol and a founder gate, and a change needs the copied revision. What Evermatter is doing (writes queued while the store was busy, held candidates, indexing behind, uploads waiting, items due for review) is spread over `writer.status`, `review.queued_write`, `review.held`, the recall packet and `list_review_items`.

The owner asked for this layer, with clear separation of concerns and tools that are powerful but simple. The ruling under his delegation is one settings tool for how Evermatter behaves for this person, together with a plain read of system state. Governance decisions about content (vocabulary, schema and access approvals) stay in the review and decide flow.

## What Changes

The decision: **one tool, `memory_settings`, shows and changes the person's Evermatter preferences in plain words and reports what Evermatter is doing for them. The five scattered operations leave the doors.**

- **Show.** With no arguments it returns `user_summary` and each setting: its name, its current value, what that value means in one sentence, the other choices, and where it applies (conversation or coding). It also returns a `state` part with plain sentences: saves still waiting or held and how to check them, items waiting for the person's review, uploads not yet saved, and whether memory is current (indexing behind, Records busy, still starting up). Each sentence names the tool call that acts on it.
- **Change.** `change` takes `{setting: value}`, and `reset` takes setting names to return to their defaults. The server records the revision it showed this MCP session and refuses a change made after the stored preference moved. The agent copies no revision. An optional `context` reaches the other context's involvement.
- **Settings in scope.** Involvement (the engagement level, `off`, `light`, `balanced` or `maximal`, per context), notices (how loudly each kind of upkeep item is raised: normal, quiet or off), and the three configurable envelope classes: saving without asking, link suggestions and structure suggestions, each offering the values `envelope.RANGES` allows. The catalogue of settings is one closed declaration in one module: names, allowed values and the sentence for each value.
- **Authority.** The description says to change a setting only when the person asks. Saving a preference never grants a write, governance or access.
- **Doors.** `settings.inspect`, `settings.set`, `settings.clear`, `review.set_family` and `review.set_envelope` leave inspect_memory and manage_memory. A call to one refuses with a `retry` to `memory_settings`. REST, the CLI and the hooks keep their grouped commands.
- **Budget.** The tool surface's total budget grows by the new tool's wire bytes less the bytes of the removed door operation entries.

## Impact

- Specs: `command-surface` (the new tool, the door removals, the budget), `agent-prominence-control` (the MCP route and its guard), and `agent-bootstrap-contract` (the taught family route).
- Code: a settings catalogue module, a `memory_settings` wire model and translation in `public_tools`, the door tables in `public_surface`, and the state read composed from the existing producers. The skill's settings guidance and the server instructions' engagement sentence point at the tool.
- The tool-surface digest moves. The ChatGPT draft refresh is a manual step.
- Governance stays in `list_review_items` and `decide_review_item`. Picture-specific behaviour stays with the image-lifecycle owner, and uploads with the upload-custody owner.
