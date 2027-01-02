# Tasks

## 1. Release A: accept both names

- [x] 1.1 Define the accepted server names beside `client_config.SERVER_NAME`. Make the Codex lookup, the Codex block merge and setup's Claude registration lookup and removal recognise either name.
- [x] 1.2 Recognise the `evermatter` managed instruction-block markers beside the `exomem` ones. Keep writing the old markers.
- [x] 1.3 Accept either readiness service name in doctor, from one definition beside the readiness payload.
- [x] 1.4 Accept either server name in the Codex auth session harness.

## 2. Settings prefix (D3)

- [x] 2.1 Settings release S1: rename `EVERMATTER_X`, then `KB_MCP_X`, into `EXOMEM_X` when it is unset, and remove the documented name from the process environment. Do this per source: the process environment, the `.env` loads before their conflict check, the standalone hooks' alias normalisers, setup's `.env` route lookup and the early resource preload. Refuse a conflict wherever a placement setting is read or a credential is written. Skip the hook's nudge or checkpoint on a conflict in a placement setting or the hook's home, and let `EXOMEM_X` win any other. Teach the readers outside the package both names: the Cloud gateway's environment check in the control-plane repository, the gateway image's memory health runner (its reader ships in substrate #352), cellctl's own settings, the chart's scheduler runtime and the service scripts' shell and PowerShell readers (`_service-common`, install, upgrade, restart, deploy).
- [x] 2.2 Settings release S2, at least one release after S1: emit only `EVERMATTER_*` from setup, the installers (shell and PowerShell), the service files, the container images, the Helm chart and the remote setup wizard. Make cellctl choose the names per cell from its target image. Switch a chart component's names only after its reader accepts both in production. Cover every name in each scrub and denylist. S2 pins a gateway image that contains substrate #352, and it switches the image's `ENV EXOMEM_GATEWAY_PORT` no later than the chart.
  - Done 2027-01-01: the gateway image the platform values pin sets `ENV EVERMATTER_GATEWAY_PORT` and contains substrate #352 and #444 (image configuration read from the registry, built from substrate `0bbe76c7`). Everything else in this task has shipped: the chart (#3923), cellctl's per-cell names, the setup and installer writers, and the image, workflow and rehearsal names.

## 3. Release B: emit the new names

- [x] 3.1 Operator choice on D6 (sign-in cost of renaming a plugin or an HTTP registration, Cloud plugin included) recorded in the design.
- [x] 3.2 Emit the server key (for a new registration) and the serverInfo name `evermatter`. Rename the skills to `evermatter-*` in the workflow-skill index and the core skill. Regenerate the plugin trees.
- [x] 3.3 Release C1: rename the local plugin to `evermatter` with a `renames` entry in `marketplace.json`, and run `claude plugin validate .`. Make `setup --migrate` rename URL registrations and print each client's sign-in step. Show the one-time sign-in notice from the plugin's SessionStart hook.
- [x] 3.4 Release C2 (D7): in one release, rename `exomem-cloud` to `evermatter` in every Cloud edition and release asset, rename its server key to `evermatter`, and move its address to `https://mcp.evermatter.ai/mcp`. List the hooked edition in `substrate-systems/evermatter-plugins` as `evermatter@evermatter`. Ship only after the Cloud serves that host, substrate's `move-cloud-to-evermatter-hosts` task 4.8 has shipped, and the service notice has gone out. Keep recognising the old host in `setup --migrate`.
  - Done: PR #3346 merged on 2026-12-06 and first shipped in v0.228.0. The Cloud plugin is `evermatter` with server key `evermatter` at `https://mcp.evermatter.ai/mcp`, the release assets carry the new names, `setup --migrate` still recognises the old host, and `substrate-systems/evermatter-plugins` lists `evermatter@evermatter`. Substrate task 4.8 shipped on 2026-11-30 and the service notice went out on 2026-12-05.
- [x] 3.5 Add `evermatter setup --migrate` (D5) for stdio registrations, and skip each URL registration. Make doctor list user-written rules and hooks that name the old prefix in a client with no `exomem` server.
- [x] 3.6 Write the new managed-block markers and the readiness service name `evermatter`.
- [x] 3.7 Document `EVERMATTER_*` as the settings prefix once 2.2 ships. Update the README, docs and skill descriptions. Listing surfaces (skill and plugin descriptions, marketplace entries) say Evermatter only and drop "formerly Exomem"; the skill's general memory wording carries the trigger (operator decision, 2026-12-06). Write the release notes and the service notice for Cloud users. Name the Cloud plugin's new tool prefix `mcp__plugin_evermatter_evermatter__` there, because permission rules that name `mcp__plugin_exomem-cloud_exomem__` stop matching after Release C2.
  - Done 2027-01-01: the README names the `EVERMATTER_*` prefix and the `mcp__plugin_evermatter_evermatter__*` tools, no listing surface says "formerly Exomem", and the Cloud service notice went out on 2026-12-05 (see 3.4).
- [x] 3.8 Prove the switch end to end:
  - a fixture home with the old configuration migrates;
  - a real Claude Code session lists `mcp__evermatter__*`;
  - the capture hook fires;
  - recall answers;
  - an old plugin install moves through `renames`.

  Done on 2026-11-25 on main db7cb81e with Claude Code 2.1.332 and claude-sonnet-5-5, in scratch homes:
  - `setup --migrate` renamed the stdio and non-Cloud URL registrations in Claude Code and Codex, and printed each sign-in step. It kept the Cloud URL registrations and listed other projects' local registrations. A rerun changed nothing.
  - A headless session used the migrated stdio registration for its tools and the evermatter plugin for its hooks. It listed the `mcp__evermatter__*` tools, the retrieve and capture hooks fired, and `search_memory` found a seeded note.
  - After a marketplace update, `renames` moved `enabledPlugins` and `pluginConfigs`.
  - A directory marketplace loads the renamed plugin in place. A Git-hosted marketplace drops the old install. The plugin then stays "not cached" until the person runs `/plugin install evermatter@exomem` once, as the Claude Code marketplace docs state. The release notes for C1 and C2 must say so.
  - The plugin-shaped tool names (`mcp__plugin_evermatter_evermatter__*`) were seen only in `claude mcp list`, because a session against the real HTTP service needs its OAuth setup.
- [x] 3.9 Run skill activation on real Claude models with "Exomem" and "Evermatter" prompts, old names against new. Done on 2026-11-25 with `claude plugin eval` (Claude Code 2.1.332, claude-sonnet-5-5, one draw, a deterministic Skill-call grader) on 10 prompts, half naming each product: 10 of 10 activated with the old skills and 10 of 10 with the new.
- [x] 3.10 Before archiving, refresh the MODIFIED requirement "A folder outside the vault imports through local staging" against the canonical spec: `scale-agent-led-imports` modifies the same requirement, and whichever change archives second replaces the whole block.
  - Done on 2026-12-09: this change's delta and the `scale-agent-led-imports` delta now carry the same text (the staged copy lasts until adoption consumes it or the folder is discarded; the command is `evermatter import`), so either archive order keeps both edits.
- [x] 3.11 Remove the old name from what people, assistants and reviewers read. Rename the plugin hooks to `evermatter_*`, with the installer superseding the old names and the readers falling back to the old state files. Rewrite the skill text, the MCP error and log text and the CLI help and output to `evermatter` and `EVERMATTER_*`. Accept `X-Evermatter-Authorization-Session` beside the old header, and emit the `evermatter-held:` upload scheme while accepting both. Ask the Cloud for the `evermatter.read` and `evermatter.write` scopes. Keep stored identifiers, state directories and the Python package name for `rename-stored-identifiers-to-evermatter`.

## 4. Listings

- [ ] 4.1 Operator: rename the Claude directory and ChatGPT app listings.

## 5. Compatibility window (optional for archive)

Archive this change after `rename-to-evermatter` and before `rename-stored-identifiers-to-evermatter`, because all three modify the same requirement.


- [ ] 5.1 On or after 2027-11-23, review use of the old names and remove them from the accepted sets only with evidence.
