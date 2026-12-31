## Why

A governance rule, a grant and `default_deny` act on the caller's audience. In Cloud mode every connected app signs in as the owner, and `default_deny` never applies to the owner. A policy that names one app therefore matches no caller there. It would look like protection without giving any, so the service has to refuse it and say what works: disconnect the app, or write a rule for `owner`.

An import job on a Cloud cell runs outside the request that started it. The specification gives such a job one hour, but does not say what its batches check in that hour, or that a continuation needs a live login.

## What Changes

- In Cloud mode, `propose`, `commit`, `resume` and a standing grant refuse a new or changed rule or grant whose audience is not `owner`, and a newly set `default_deny`. The refusal comes before any write, and says what works instead.
- Suspend, undo, revocation, removal and restore are never refused for this reason. Stored entries stay as they are.
- `list` names the stored entries without effect to the owner. `explain` and `simulate` refuse a named app and answer for `owner`. Doctor counts the entries and names none.
- The import specification states what a Cloud job rests on between requests.

Other servers keep their behaviour: people other than the owner are real audiences there.

## Capabilities

### Modified Capabilities

- `governance-authoring` refuses policy that no caller of a Cloud cell can meet.
- `import-job-login-grant` states what a job checks when the service cannot revalidate its login.

## Impact

`governance/cloud_rules.py` (new), `governance/tool.py`, `governance/inspection.py`, `doctor.py`, the governance skill reference and their tests. No stored format changes, so an earlier release reads everything that this one writes.
