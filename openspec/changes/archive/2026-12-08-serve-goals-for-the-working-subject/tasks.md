# Tasks

## 1. Subject domains

- [x] 1.1 `repository_identity`: hold both derivations, `repository_key` and `workspace_key` (with `probe=False` for a service that cannot see the folder). `project_keys`: parse optional `repositories:` and `workspaces:` lists, and expose both with the cached domains. Read the registry once for each recall, and keep the parsed bindings of a file-mode registry until its bytes change. A target listed on two projects matches neither and raises a load finding; it never fails the parse, because a parse failure drops the whole registry to the starter keys.
- [x] 1.2 Accept `repository` on `recall_context` (REST and MCP) as a key or a remote URL, told apart by format. Resolve the subject projects from the repository, from a `workspace` that a project lists, and from a `workspace` that equals a registered key. Resolve each subject project's domains as the vocabulary does: registry `domain:` entries and project topic carriers. Neither the key nor the URL reaches resolution output, the packet or the continuity token.
- [x] 1.3 `domain_profiles.read`: touch subject domains in addition to selected ones within `budgets.profile_subject_domains_max`, fitted after the turn's selected domains. An empty turn touches subject domains only and is never `unavailable` for want of a reading. Ship the convention with default 2 and range 0..8.
- [x] 1.4 Add `about` framing to a profiles block that holds lines.

## 2. Binding

- [x] 2.1 `project_binding`: one core that lists or removes a repository or a folder on an existing project entry by a verified text splice, refuses a target another project lists, names that project, and derives the key from a remote URL or an absolute folder path.
- [x] 2.2 Service route: `manage_memory` `schema.bind_project` and `schema.unbind_project`, `inspect_memory` `schema.preview_binding`, with `target`. Register the three operations in the door's operation table and classify them in the egress table. Restrict them to a caller with unrestricted content access.
- [x] 2.3 `evermatter project bind <project>` and `evermatter project unbind` call the core: the origin remote inside a repository, the working folder elsewhere. The store-mode fence names the service route.
- [x] 2.4 Audit category `project_binding`: a target that two projects list is a finding the owner reads, with the call that fixes it.

## 3. Hook

- [x] 3.1 Derive `repository` from the `origin` remote in the git config by reading files only, normalise it, hash it and add it to the attribution. The folder key comes from the one shared derivation.
- [x] 3.2 Render the profiles block's `about` as the hook's header, with the bare label when an older service sends none, and delete the hook's own wording.
- [x] 3.3 The native session fetch retries once on HTTP 400, without `repository` and the folder key, within the same wall budget.
- [x] 3.4 Regenerate the plugin mirror of the hooks and the tool-surface digests.

## 4. Teaching

- [x] 4.1 `references/profiles.md`: a subject's goals are profile lines under `requirement` or `constraint`. A subject without a domain gets a narrower registered domain. A repository or folder binds through `schema.bind_project`, a folder binding holds on one machine, and the project needs a domain, through a registry `domain:` entry or a project topic carrier.
- [x] 4.2 `SKILL.md`: one line that profiles carry the person's goals for the subject at hand, and that a plan names the line it serves. Keep the scaffold generic (`tests/test_scaffold_no_leak.py`).

## 5. Proof

- [x] 5.1 Integration tests, one per behaviour that differs:
  - a bound repository's empty turn serves the project's profile;
  - two remote spellings of one repository match, and a remote URL in `repository` matches as its key does;
  - a named `workspace` serves its project's profile, and a bound folder's key serves it;
  - subject domains keep their own slot, and fit after the turn's domains: with room for one profile, the turn's is served;
  - a cap of 0 turns them off;
  - a restricted caller never receives a profile page it cannot see, and cannot bind or preview;
  - the service binds a remote or a folder, previews without writing, and unbinds;
  - a double listing is refused at bind;
  - a hand-edited double listing loads, matches neither project, keeps every other project's domains and raises a finding in the audit.
- [x] 5.2 Hook tests: two remote spellings give one key; no `origin` sends none; the remote never appears in the attribution; a refused session fetch retries once without `repository` and the folder key, and a second refusal injects the activation text alone.
- [x] 5.3 Latency: the change's added server-side cost on the empty-turn `recall_context` call, paired in one process with and without `repository` (the profile served), on the load drill's 20,000-page vault. The bar is an upper bound of at most 25 ms on the 95% bootstrap interval of the paired difference.
- [x] 5.4 Real models: Claude Code (Sonnet, subscription) with the installed hook, two repeats per arm, judged blind against one constraint per case, held-out half, per-case difference with a bootstrap interval.
  - Repository and folder cases: unbound before, bound after.
  - Named-subject cases: profile served in both arms, framing only.
  - Both kinds run in a coding domain and in a chat domain with a non-coding subject that a named subject reaches.
  - Each kind includes a no-conflict control (the agent proceeds without asking) and a hostile case (the agent raises the conflict).
  - Decision rule: ship when the conflict-raised rate improves with a per-case bootstrap interval whose lower bound is above 0, and the no-conflict controls' asking rate does not rise (the upper bound of its interval is at most one control case).
- [x] 5.5 Add a user note that claims only that the assistant sees the person's goals when a session starts.
