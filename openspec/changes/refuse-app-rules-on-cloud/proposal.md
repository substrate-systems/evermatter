## Why

A governance rule, a grant and `default_deny` act on the caller's audience. In Cloud mode every connected app signs in as the owner, and `default_deny` never applies to the owner. A policy that names one app therefore matches no caller there. It would look like protection without giving any, so the service has to refuse it and say what works: disconnect the app, or write a rule for `owner`.

`governance.grant_standing` has a different fault. It needs a grant id that its public fields do not accept, so no app can use it. Its handler also writes the grant at once, although a standing grant widens access and every other policy change waits for a review.

An import job on a Cloud cell runs outside the request that started it. The specification gives such a job one hour, but does not say what its batches check in that hour, or that a continuation needs a live login. A batch that waits for the write lock can also commit after the hour.

`governance.propose` and the preview of a companion update report "Saved", although nothing is in force. An unfinished resume that can no longer run refuses every later suspend and undo in its place.

## What Changes

- In Cloud mode, `propose`, `commit`, `resume` and a standing grant refuse a new or changed rule or grant whose audience is not `owner`, and a newly set `default_deny`. The refusal comes before any write, and says what works instead.
- Suspend, undo, revocation and restore are never refused for this reason. Stored entries stay as they are, and no public operation removes a rule: an owner suspends it, changes its audience to `owner`, or undoes the change that added it.
- A leftover suspend, resume or undo that ran out, or that a Cloud cell refuses, expires. The operation that the owner asks for then runs.
- `list` names the stored entries without effect to the owner. `explain` and `simulate` refuse a named app and answer for `owner`. Doctor counts the entries and names none.
- A standing grant without an id returns a proposal under an id that the server makes, and `commit` activates it. An identical active grant returns its id and writes nothing. A call that carries an id activates the grant at once. Only the command line and the REST interface take an id, so an app always gets the proposal. The proposal says what its level opens: whole pages at level 6, titles and excerpts of up to 600 characters a page at level 5, and no title and no text below that.
- `governance.propose` and the companion preview say that nothing is in force or written yet, and name the operation that commits.
- Where policy is published as one generation, a standing grant and its revocation refuse in plain words that say how to propose the change instead.
- The import specification states what a Cloud job rests on between requests. An import whose app is disconnected runs on for one hour at most, and the refusal of a rule for one app says so. Any app of the same owner can continue or cancel it. A request that reaches a cell without the gateway's proof carries no login, so an import has no login to check there; `contain-cloud-controller-compromise` owns that gap, and this change leaves it as it is.
- No import batch commits after its job's deadline, also when it waited for the write lock.
- A running import commits nothing while the vault serves read-only, and its status says that it waits for that reason. It continues once a process that takes writes serves the vault. This applies to every server, a self-hosted one included.
- `store.held` counts the running imports as `running_imports`, so a drain that reads 0 leaves no running import behind.

On other servers people other than the owner are real audiences, so the refusals above do not apply to rules and grants for them.

## Capabilities

### Modified Capabilities

- `governance-authoring` refuses policy that no caller of a Cloud cell can meet, reviews a standing grant before it opens access, and never reports a proposal as saved.
- `import-job-login-grant` states what a job checks when the service cannot revalidate its login, and holds each batch to the deadline at its commit.
- `vault-read-only-mode` says that a running import waits for a process that takes writes, and counts it in what the mode holds.

## Impact

`governance/cloud_rules.py` (new), `governance/tool.py`, `governance/inspection.py`, `governance/egress.py`, `doctor.py`, `mutation_terminal.py`, `collection_store/importer.py`, `collection_store/runtime.py`, `auth_sessions.py`, `serving_vault.py`, the governance skill reference and their tests. No stored format changes, so an earlier release reads everything that this one writes.
