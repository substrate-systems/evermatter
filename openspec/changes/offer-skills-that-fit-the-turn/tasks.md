## 1. Check the clients first

- [x] 1.1 Check that fastmcp 4.0.3 on mcp 2.3.0 can declare the `io.modelcontextprotocol/skills` extension, register `skills/list` and `skills/get` handlers and `skill://` reads per caller, and negotiate revision 2026-07-28; a wire test keeps the proof. The client half (the skills shown in an interactive Claude Code session) moves to task 4.4.

## 3. The extension, findings and files

- [x] 3.1 Serve skills through the MCP skills extension to unrestricted callers, offering and serving only a skill page and files whose release reaches full disclosure, with the receipted download decision taken again on each read: `skills/list` (frontmatter, URI, file manifest with sizes and digests over served bytes, 50 per page, with digests recomputed only for files whose size or modification time changed, and the served `SKILL.md` cached by a digest of the offered skill set; the offer held per token and its folders walked again after 30 seconds at most, a page's folders walked together and released in one egress pass, each folder's manifest kept across offers while its walk is unchanged, and a read of a file that moved answered from a new offer), `skills/get` and `skill://` reads on a worker thread, the served `SKILL.md` with its skill-block trailer, removed by `EVERMATTER_ACTIVATION_SKILLS=off`.
- [x] 3.2 Report a skill name outside the Agent Skills name format, a description past its 1,024 characters and a folder past the extension's 512-file and 16 MiB limits as owner findings.
- [x] 3.3 Add `files` to the skill block from one listing function through the vault's file layer (also used for the extension's manifest): folder files by relative path and ref, at most 50, under egress, with the count left out, without a nested skill's files and with a file that is no text marked `binary`; check it in both storage modes.
- [x] 3.4 Report a skill over a Claude client's lower limits — more than 100 live skills a server on every client, and on a scanned connector over 100 KB in a text file, 400 KB scanned a skill or a file type it refuses — as owner findings that name the limit, say recall and `read_page` still offer the skill and say what to change, on the walk the large-folder check already does, with the limits and the passing file types in one data file read through one loader.

## 4. Evidence and proof

- [x] 4.1 Have an independent lane write the cases of the proof plan from the skills' texts: fit text past the first sentence, later turns, and turns no skill fits.
- [x] 4.2 Record extension reads of `SKILL.md` in `skill_invocations` in the served-context sidecar under its sweep and cap, report them as `extension_reads` with the 2000-row join cap, and state the report's limits in its meanings.
- [x] 4.3 Run base and change at one draw on the three client modes over the new and the keyed cases: the description layers that the first version of this change carried showed no gain and were removed (design, Decisions).
- [ ] 4.4 After release, on the installed service, in interactive Claude Code and in claude.ai: confirm an Evermatter skill appears in the client's skill list, that the agent uses it unprompted on a turn it fits, follows its step report and uses a linked skill, and that a call by name works, including for a skill whose frontmatter holds an unquoted timestamp and a `yes` value; count extension reads per observed use and record the rows.
- [x] 4.5 Add one note under `user-notes/` that says saved skills reach Claude through the standard skills extension, with their folder files.
- [ ] 4.6 Before archive, record a latency run at the load target for a list that a held offer serves, a cold page and the first list after a start, as private evidence, and state the result in this design.
- [ ] 4.7 Sync the deltas into the canonical specs and archive this change under the strict gate.
