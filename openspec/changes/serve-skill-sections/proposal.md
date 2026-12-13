# Proposal

## Why

An owner skill can now keep its sections as files in its folder (change `offer-skills-that-fit-the-turn`). Two gaps remain:

1. **Nothing tells the owner when a skill has outgrown one page.** An agent reads a skill's whole `SKILL.md` each time it uses the skill. The Agent Skills authoring guidance asks for a body under 500 lines and the rest in separate files. An owner who passes that today learns of it from no one; the inspection findings are where the owner learns of such things.
2. **No shipped text says how to write a skill.** The scaffold says how to save one, not how to shape it: one job, a description that says when it applies, a short core, sections one level deep.

## What Changes

- **One owner finding.** Inspection reports a live skill whose `SKILL.md` body has more lines than the authoring limit (`long_core`, `warn`). The limit, 500 lines, lives in the skill limits data file with the documentation it came from, because the provider may change it. The audit already opens each live skill's page, so the check adds no read. Like every skill finding, it only advises.
- **An authoring guide.** The scaffold ships `references/skill-authoring.md`, linked where `SKILL.md` says how to save a skill. It stays generic.

The catalogue, the skill block, the MCP skills extension and every existing finding are unchanged.

## Capabilities

### Modified Capabilities

- `vault-skills`: the `long_core` finding and the authoring guide.

## Impact

- Code: `src/evermatter/skill_findings.py`, `src/evermatter/claude_skill_limits.py` and its JSON file, the scaffold `_Schema/SKILL.md`, its new reference and `references/audit-checks.md`, the generated skill contract and plugin packages.
- Users: an owner with a long skill sees an advisory finding. No write, turn or catalogue is refused.
