## 1. Check the clients first

- [ ] 1.1 Check that fastmcp 4.0.3 on mcp 2.3.0 can declare the `io.modelcontextprotocol/skills` extension, register `skills/list` and `skills/get` handlers and `skill://` reads per caller, and negotiate revision 2026-07-28, and that a local stub server declaring the extension shows its skills in an interactive Claude Code session; if either fails, record the library release that can and ship the rest of the change without D3.

## 2. The catalogue, leads and the hook

- [x] 2.1 Carry the whole description in a skill item's `summary`; keep the first-sentence summary for collections; ship `skills_max_chars` 8000 in the activation conventions and the scaffold's `activation-conventions.yaml`.
- [x] 2.2 Carry the caller's released description on skill candidates, counted against the turn-context allowance.
- [x] 2.3 Show the returned `next_action` line with catalogue items in the hook's native-activation render, and the description after a skill candidate's marker in its working-set render; regenerate the hook copies with `scripts/refresh-skill-contract.py` and verify with its `--check`.

## 3. Prompts and files

- [x] 3.1 Serve skills through the MCP skills extension to unrestricted callers: `skills/list` (frontmatter, URI, file manifest with sizes and digests over served bytes, 50 per page, with digests recomputed only for files whose size or modification time changed, and the served `SKILL.md` cached by a digest of the offered skill set; the offer held per token and its folders walked again after 30 seconds at most, a page's folders walked together and released in one egress pass, each folder's manifest kept across offers while its walk is unchanged, and a read of a file that moved answered from a new offer), `skills/get` and `skill://` reads on a worker thread, the served `SKILL.md` with its skill-block trailer, removed by `EXOMEM_ACTIVATION_SKILLS=off`.
- [x] 3.2 Report a skill name outside the Agent Skills name format, a description past its 1,024 characters and a folder past the extension's 512-file and 16 MiB limits as owner findings.
- [x] 3.3 Add `files` to the skill block from one listing function through the vault's file layer (also used for the extension's manifest): folder files by relative path and ref, at most 50, under egress, with the count left out, without a nested skill's files and with a file that is no text marked `binary`; check it in both storage modes.

## 4. Evidence and proof

- [x] 4.1 Have an independent lane write the cases of the proof plan from the skills' texts: fit text past the first sentence, later turns, and turns no skill fits.
- [x] 4.2 Record extension reads of `SKILL.md` in `skill_invocations` in the served-context sidecar under its sweep and cap, report them as `extension_reads` with the 2000-row join cap, and state the report's limits in its meanings.
- [ ] 4.3 Run base and change at one draw on the three client modes over the new and the keyed cases; apply the pass rule fixed in the design; report misses by cause. State the cost of any metered arm first, and record each paid run once in the evaluation records.
- [ ] 4.4 After release, on the installed service, in interactive Claude Code and in claude.ai: confirm an Evermatter skill appears in the client's skill list, that the agent uses it unprompted on a turn it fits, follows its step report and uses a linked skill, and that a call by name works; count extension reads per observed use and record the rows.
- [x] 4.5 Add one note under `user-notes/` that says saved skills now show their full description and are offered to Claude through the standard skills extension.
- [ ] 4.6 Sync the deltas into the canonical specs and archive this change under the strict gate.
