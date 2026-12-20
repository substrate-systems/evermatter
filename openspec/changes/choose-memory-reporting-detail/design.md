## Context

`memory_settings` already stores the owner's time zone by verified identity. Recall separates outcome and limits from diagnostics. `response_detail` controls the data returned by one tool call.

The owner needs one lasting reporting preference. Each client that connects as that owner needs to receive the same preference.

## Goals

- Help the assistant explain the outcome in plain words by default.
- Let the owner ask for technical explanations whenever Evermatter has facts to explain.
- Preserve outcome, uncertainty, and next steps at either level.

## Decisions

### Store one owner preference for both contexts

Expose `reporting_detail` through `memory_settings` with `plain` and `technical` values. Share it across coding and conversation. Reuse the identity-scoped storage helper and the settings tool's stale-write check, as the time zone does. Keep the two settings in separate records so either can evolve independently. An unreadable preference uses plain reporting and appears as unreadable in settings.

### Send the choice with the result the assistant reports

Serve one bounded instruction in the agent-visible result that carries an outcome. Attach it at the shared authenticated result boundary, after the read or mutation projection. Include refusals and pending results. Resolve the choice for the verified identity of the vault that actually served that result. Pass the same reporting rule to the existing agent guidance on other public command surfaces where they carry the same outcome. Exercise the closed result schemas when adding the field.

A direct save can be the first call after the owner changed a preference in another client. Resolve the choice with that save's reply. No new recall or hook event is needed. The single instruction sits outside the optional recall context budget. It consumes no additional lookup for a result that has no outcome to report.

Account for the field inside the existing result-size limits. Reserve its maximum serialized cost before sizing Records pages and row fragments, including both the structured and text copies in MCP. Take the reserve from the existing result budget. Verify the final MCP response with a page and a fragment that fill their available space.

Keep the existing plain outcome as the lead. Involvement controls when the assistant mentions routine memory activity. Reporting detail controls what the assistant includes when it reports. Align the shared write narration rule and the shipped capture instruction with that distinction. Technical mode adds a relevant operation, diagnostic reason, or next check that the result exposes to the user. Both choices carry the same outcome, uncertainty, and next step. A request for more detail in one reply leaves the stored choice intact.

This follows the context-quality row in the agentic engineering roster. A single short preference carries the change in behaviour. Tool diagnostics remain available when the assistant needs them. [Anthropic, Effective context engineering for AI agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)

## Risks

- A compact projection or a refusal path can lose the current choice. Exercise both clients at the minimum recall budget. Change and reset the setting from one client while another reports a direct save in an existing chat.
- Adding a field after projection can exceed a wire limit. Reuse the Records wrapper reserve and verify the bytes sent by MCP.
- Technical mode can prompt the model to invent detail or repeat a private diagnostic. Test that the assistant uses only supported facts and keeps the normal disclosure boundary.
- A save receipt can leave commitment uncertain. Confirm that both reporting levels explain that state and its next step.
