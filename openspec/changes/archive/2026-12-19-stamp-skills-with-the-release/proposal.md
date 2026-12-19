# Stamp skills with the release

## Why

Any two branches that touch a skill conflict, whatever they change. Each `SKILL.md` carries a digest of all skill text, so one edited word rewrites that line in every skill and in every generated copy. The Cloud archives, `release.json` and the template of the self-hosted plugin also change with every edit. A merge queue cannot resolve a conflict, so each merge sends every other skill branch back for a merge, a full CI run and a recheck.

The digest only tells the server whether the installed skills come from its own release. The release number answers that.

## What Changes

- `metadata.skill_contract` holds the release that packaged the skill. Sources hold the release placeholder, and packaging fills it, as it already does in the skill text.
- The server compares the presented value with its own release. The raw placeholder is a mismatch.
- The text digest stays in the release identity as `skills_digest`, so evaluation evidence still names the exact text it ran on.
- The template of the self-hosted plugin holds no skills. The server adds its installed skills when it serves the plugin.
- Only a release writes the Cloud archives and `release.json`. The release rebuilds and compares them before it tags.

## Costs

- After a release that changed no skill text, a copy that has not updated yet gets the compact reply, where the digest still matched.
- A marketplace install from the default branch between two releases can hold skill text newer than its release number. It gets the session reply, which still carries the live tools, policies and governance, until the plugin or the server changes version. It got the compact reply before.
- A development install that links the source skill always gets the compact reply.

## Impact

- Specs: `agent-bootstrap-contract`. The open change `name-the-serving-vault` modifies the same requirement and carries the same wording.
- Code: `workflow_skills`, `package_skills`, `cloud_plugins`, `self_hosted_plugin`, `cloud_plugin_evals`, the bootstrap handshake and the release check.
- At the first release with this change, every installed copy mismatches once, as at any release that changes skill text.
