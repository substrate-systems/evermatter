## 4. Access tiers and presence check

Tasks 4.1 and 4.6 moved here from `make-cloud-cells-operator-resistant` with their numbers, because the moved design text cites them by number. Task 4.6 changed in two sub-bullets, where the shipped release mechanism had overtaken them.
Tasks 4.9 and 4.10 are new in this change. Task 4.10 closes the evidence of task 4.1. Task 4.9 holds back the live step of task 4.1.

- [ ] 4.1 Early check: list which platform workload images change through image-only patches. Choose the verifier (Sigstore policy-controller or Kyverno) that accepts only GitHub artifact attestations from this repository's release workflow on a release ref, per image family. Write the image-only admission rule for the deploy identity. Evidence: admission tests that
  - permit an attested digest;
  - deny an unattested pushed digest and another family's attestation;
  - deny volume, command, service-account, RBAC, admission and Secret changes.

  Before enabling `operatorDeploy.enabled` on a cluster that runs cells, complete task 4.9. Verify the release-ref protections in task 4.6 and the live preconditions listed in [the design](design.md).
- [ ] 4.6 Protect the release ref:
  - add a tag ruleset that restricts creation, updates and deletion of `v*` tags, with the release App as its only bypass actor, never GitHub Actions;
  - no workflow falls back to the workflow token for tagging (`|| secrets.GITHUB_TOKEN`): met by the shipped code, where `git grep` finds no such fallback under `.github/workflows` on 2026-12-01;
  - move the App's private key into a protected environment that admits only `main`;
  - make the release workflow check the tag's origin as the `software-release` requirement "Retain checked origins for isolated release tags" requires: met by the shipped `verify-tag` subcommand of `scripts/release_cuts.py`, which `.github/workflows/release-please.yml` runs;
  - give the GitHub credentials that agents hold no repository administration permission.

  Evidence:
  - a workflow pushed on a branch cannot read the App key or create a `v*` tag;
  - an agent credential cannot create, move or delete a `v*` tag, or change a ruleset or environment;
  - a normal release from `main` still publishes and attests.
- [x] 4.9 Build how the deploy tier admits the cellctl Jobs that it refused (design, "Jobs that run another image (task 4.9)"): the native rule and the Job policy in `infra/helm/platform/templates/operator-deploy.yaml`, the label in cellctl's prepare and catalogue renderers, the export check in `should_attempt_upgrade` (with the read of exporting cells moved before the upgrade selection), and isolated failures for labelled Jobs, with chart render tests, cellctl unit tests and tests in `tests/test_hosted_k3s_admission.py`. Evidence collected on disposable K3s with the deploy tier enabled:
  - With the native rule active, an owner export completes its pack, upload and verification Jobs on the pause image. The rollout reports `CANARY_EXPORTING` and starts the upgrade only after verification ends.
  - With Kyverno enforcing release attestations, cellctl's prepare Job completes on the attested target digest while the cell StatefulSet references a different digest. Server-side dry runs admit the catalogue build Job and cellctl's StatefulSet image patch.
  - With Kyverno scaled to zero, the unchanged-image apply succeeds. Server-side dry runs admit the backup Job and reject the labelled prepare Job because its webhook is unavailable.

  Before an upgrade starts, cellctl also dry-runs the StatefulSet's image change under the probe's own field manager; when admission does not answer, it defers that candidate and, after the first unanswered probe, every remaining candidate for the pass (design point 7). Controller and client tests cover that pass behaviour, and the image-verifier-outage case proves the sparse dry run against a real apiserver: it fails as a non-refusal webhook error while the verifier is down and admits an attested target after the verifier returns. A Job that declares a volume and runs an image that the design does not admit is still denied, and so is a Job that declares no volume and runs an unattested image. A Job with another image is denied by the native rule when its label has another value or sits only on its pod template beside other Job labels; a Job with no labels of its own and the label on its template goes to the Job policy.

  The signed target's catalogue build completed while the current cell stayed ready. With Kyverno scaled to zero, the controller completed its pass after the prepare Job received a webhook error. The nightly backup then recorded a Restic snapshot and the cell returned to serving; the case withdraws the release target after its first pass, so this holds with no release pending. The rollout unit tests isolate the export guard. Not proven: an upgrade that starts during a Kyverno outage, and the upgrade's own backup and restart under the deploy tier. The design's "Disposable K3s evidence" names the two tests and their CI jobs.
- [x] 4.10 Close the evidence gaps of task 4.1 on the disposable K3s, with the deploy tier and Kyverno installed and a registry that the cluster reaches. The CI job "Scoped image admission runtime" runs the `image_admission_runtime` cases in `tests/test_hosted_k3s_admission.py` and fails on any skip. Cases that admit a signed image first wait for the applicable policy to reject a probe. The Job policy also admits a labelled Job on an attested digest of the cell family. Evidence:
  - a real published digest with its release attestation is admitted for a cell StatefulSet that cellctl's identity creates, and for the named platform workload;
  - an unsigned digest pushed to a local registry is denied for a cell StatefulSet that cellctl's identity creates, with the cell policy's configured repository set to that registry, so that the denial names the missing attestation and not the repository check or a failed lookup;
  - a real attested digest of another image family is denied for the same object, with the cell policy's configured repository set to the repository that holds that digest, so that the denial comes from the family comparison and not from the repository check (the release workflow emits family assertions for the `cloud` and `cellctl` images only, in the `release-please.yml` steps "Verify the original cloud index and prepare its family assertion" and "Verify the original cellctl index and prepare its family assertion", so the `cellctl` image's digest serves as the other family's);
  - a volume patch by the deploy identity is denied;
  - `kubectl auth can-i`, asked as the deploy identity, answers no for Secrets, `pods/exec`, RBAC objects and admission policies.
