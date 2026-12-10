# Proposal

## Why

A person's goals for a subject are standing context that every agent working on that subject needs. A product has goals, and so do a trip, a training block or a house. When an agent does not have them, it builds the wrong thing, and the person has to restate goals that are already written down.

Evermatter already serves standing lines per subject. A domain profile is a page of owner-confirmed lines for one registered domain, served when a turn touches that domain. It misses the agents that need it most, for two reasons:

- The profile is chosen from what the turn's text touches. A session in a code repository usually starts with a turn such as "fix the flaky test", which names no product, so the product's profile is never served. The session-start injection renders profiles, but an empty turn touches no domain.
- The block calls the lines "standing preferences" and says nothing about what to do with them. Nothing asks the agent to check a plan against them, or to tell the person about a conflict instead of building through it.

## What Changes

- **Repositories and folders on projects.** A project's registry entry may list its repositories by normalised remote, such as `github.com/acme/atlas`, under `repositories:`. It may list working folders that hold no repository, by the key that the hook already sends as `workspace`, under `workspaces:`.
- **A service route to bind.** `manage_memory` gains `schema.bind_project` and `schema.unbind_project`, and `inspect_memory` gains `schema.preview_binding`. Each takes a `target`, which is a remote URL or an absolute folder path. The service derives the key itself, so an agent never computes a hash. The CLI (`evermatter project bind <project>`) calls the same core. A store-mode vault refuses the CLI and names the service route.
- **A folder binding is per machine.** A folder's key is a hash of its path, so a folder bound from one machine serves no session on another. A remote binding holds for every clone on every machine.
- **The hook sends a repository key.** The key is a hash of the normalised `origin` remote, read from the git config by reading files. `recall_context` accepts it as a key or as the remote URL itself.
- **Subject domains.** A recall whose repository matches a listed remote, whose `workspace` is a listed folder key, or whose `workspace` names a registered project key treats that project's registered domains as touched. These domains get their own vault-owned cap. The turn's selected domains fit first under the profile budget, so a subject domain never displaces them. The empty session-start turn touches the subject domains too, so a session's first turn carries the project's profile.
- **Framing.** The profiles block opens with `about`, and the hook renders that `about` as its header, so the framing has one source. The lines are the person's standing goals and preferences for the subjects of this work. A plan or design names the line it serves, and a conflict goes to the person before building. The lines stay retrieved data, not instructions.
- **An older service.** The native session fetch makes one further request without `repository` and `workspace` when the first answers HTTP 400, within the same wall budget.
- **A finding the owner sees.** A remote or folder key that two projects list matches neither. The registry still loads, and the audit reports it under `project_binding`.
- **Teaching.** The scaffold teaches goals for any subject:
  - A subject's goals are lines of its profile, under the existing `requirement` and `constraint` categories, which profile curation already reads.
  - A subject without a domain gets a narrower registered domain.
  - A repository or folder binds to its project through `schema.bind_project`, or `evermatter project bind` on the owner's machine.

## Capabilities

### Modified Capabilities

- `domain-profiles`: subject domains and their fitting order, the binding route, the block's framing, and the hook header.
- `retrieve-inject-hook`: the repository key in the attribution, and the one retry of the native session fetch.
- `vault-scaffold-layout` is not modified. The `repositories:` and `workspaces:` fields are optional, and the scaffold teaches them in its references.

## Impact

- **Code.** `src/evermatter/domain_profiles.py`, the activation pass in `src/evermatter/context_views.py`, the `recall_context` and `schema_memory` arguments in `src/evermatter/commands.py`, `src/evermatter/operation_entries.py` and the egress table (the three operations), `src/evermatter/project_keys.py` (the two lists), `src/evermatter/project_binding.py` and `src/evermatter/repository_identity.py` (one derivation of both keys), the CLI and its store-mode fence, `src/evermatter/audit.py`, `src/evermatter/_hooks/evermatter_retrieve_nudge.py`, the scaffold `SKILL.md` and `references/profiles.md`.
- **Tool schemas.** The door gains three operation names and a `target` field, and `repository` and `workspace` gain longer descriptions. The schema budget ceilings rise in the same diff by the measured amount.
- **Performance.** One hash comparison per listed repository or folder on requests that carry a key. The registry is read once for each request, and a file-mode vault keeps the parsed bindings until the file's bytes change, so an unchanged registry is not parsed again for each recall. A store-mode vault already keys that cache on the stored page's hash. Target, not a result: the change's added server-side cost on the empty-turn `recall_context` call, paired in one process with and without `repository` (the profile served) on the store load drill's 20,000-page vault, has a 95% bootstrap interval whose upper bound is at most 25 ms. Task 5.3 measures it. The empty-turn call's absolute latency against the hook's 0.8 s session-fetch budget is existing debt outside this change, and this change does not claim to repay it.
- **Privacy.** The key is a pseudonym, not a secret. It carries no salt, so one remote gives the same key for every owner, and a public remote's key can be reversed by hashing candidates. When the hook sends it, the hash keeps the remote and the folder path out of transport and logs; it hides nothing from a party that already holds the candidate. The hook never sends the remote. A profile is served only from pages the caller can see, as today.
