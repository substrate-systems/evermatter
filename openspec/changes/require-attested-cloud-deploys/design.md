## Context

This change holds the deploy tier of `make-cloud-cells-operator-resistant` (the parent): the requirement "Deploys cannot reach tenant content", the design that builds it, and tasks 4.1 and 4.6. The parent keeps one pointer at each place where text moved. This change adds no mechanism. It adds the evidence task 4.10 and one open point, the Jobs that the deploy tier refuses.

Another change, `adopt-fair-source-licence`, modifies that requirement. The requirement must be canonical before that change can archive, so the deploy tier cannot wait for the parent's other tasks.

The first two sections under "Decisions" are the parent's text, moved without change except three places. The sentences about the release ref described a release mechanism that the repository has since replaced, so they now define the release ref by its protection and its source and cite `software-release` for the mechanism. One sentence about agents' GitHub credentials now states the obligation of task 4.6, and one sentence now says that the chart ships the deploy tier, off by default. The moved text cites tasks 4.1 and 4.6 by number, so those tasks keep their numbers here. It also calls repository administration admin-tier, a term that D6 item 3 of the parent defines.

## Decisions

### D6 item 2, moved from the parent: Deploy

2. **Deploy.** A new identity can only change container images:
   - of cells, through cellctl release attempts;
   - of named platform workloads, through an image-only patch.

   An admission rule compares the old and new objects and permits only image-field changes. A maintained verifier (Sigstore policy-controller or Kyverno, chosen in task 4.1) accepts an image only when it carries a GitHub artifact attestation. The attestation must be signed by this repository's release workflow on a release ref, for that workload's image family. The release workflow already produces these attestations for the Cloud and cellctl images. Registry write access alone cannot produce one, so a pushed image fails.

   A **release ref** is a `v*` tag that only the release App can create, move or delete, cut from a source that `main` contains. How a release commit relates to its source, and how publication checks that binding, are the `software-release` requirements "Failed merge preflight stops the release command" and "Retain checked origins for isolated release tags"; this design does not restate them. In the shipped workflows, only the `cut` job of `release-evidence-automation.yml` reads the App's private key. That job runs in the `release` environment and only on `main`. Three settings stay with the operator, and the repository does not record them: the `v*` tag ruleset, the environment's deployment policy, and whether the key is an environment secret and not a repository secret. Without them, a holder of repository write could push a branch workflow that mints the App's token, tag an unreviewed commit, and dispatch the release workflow on that tag. The dispatched run executes the tagged commit's own workflow file and attests with the genuine release identity. Task 4.6 closes the path:
   - a tag ruleset restricts creation, updates and deletion of `v*` tags, and admits only the release App as the bypass actor, never GitHub Actions, whose token every workflow holds. Restricting updates matters: otherwise a writer could move an old tag to its own commit;
   - the App's private key moves into a protected environment whose deployment policy admits only `main`, so only workflows running on `main` can mint its token;
   - the release workflow also checks the tag's origin, as `software-release` requires. That check guards against mistakes only, because an attacker's dispatched run would execute the attacker's workflow file.

   `main` already accepts changes only through its required checks. Repository administration (rulesets, branch protection, environments, Actions secrets) is admin-tier, so the GitHub credentials that agents hold must not carry administration permission (task 4.6).

   The identity has no exec, attach, port-forward, proxy or ephemeral containers. It cannot read Secrets, or change RBAC, admission policy, volumes or Secrets. A full chart upgrade installs RBAC and admission policy, so no scoped identity can run it; it is an admin action.

   *Amendment, 2026-11-10.* `automate-cloud-releases` D7 keeps the full chart upgrade an admin action, run with one reviewed command under the operator's presence. Its later phase gives this deploy identity a CI path for image-only platform changes, after tasks 4.1 and 4.6.

### Batch B, moved from the parent: Deploy boundary

**Deploy boundary.** Use Kyverno 1.19.2 for image verification and native Kubernetes admission for field confinement.
Pin its tagged `policies.kyverno.io/v1beta1` API, run admission only, and disable digest mutation and background evaluation.
Limit platform image patches initially to cellctl, whose signed producer exists in this repository.
Keep the workload-to-family mapping in chart configuration, sourced from the existing release build plan.
The gateway has a different producer; it does not inherit cellctl's release identity.
Other workload changes remain admin actions until their producer contracts exist.

Add the image-only CEL policy and scoped deploy identity. The chart now ships both, off by default (`operatorDeploy.enabled`).
Keep the existing broad operator bearer admin-only.
Give the control plane a separate deploy principal for the existing image-setting and rollout actions, with no generic admin route access.
Image requests retain the configured-repository and exact-digest checks.
The admission verifier checks the release workflow, issuer, release ref, source and exact digest for the required family.
It applies to new cell StatefulSets and image-changing updates by cellctl, plus named platform image patches by the deploy identity.
Unchanged-image reconciliation and ordinary Pod restarts do not fetch registry evidence.
Private-registry access uses a read-only credential; a cache miss has no offline guarantee.
Verifier failure holds a new image or fresh cell, rather than an existing cell's process restart.
The operator pays a delayed deploy; this prevents unverified code from mounting tenant content.

The existing release verifier binds the signed image index and checks BuildKit targets across every executable platform.
Reuse that check; do not build another registry or signature verifier.
Kyverno's supported metadata API cannot read the embedded BuildKit statement bodies.
After the existing check succeeds, the publisher emits a standard signed in-toto family assertion for the same index digest.
Derive the assertion from the existing build plan and verified result, not a second family list or a mutable image tag.
Sequence this source change after the active publisher batch; it places no hold on that batch's ordinary release.

Cover direct cellctl Jobs with a native admission policy whose parameter is the cell's StatefulSet in the request namespace.
Require every Job container and init-container image to match that admitted cell image, without another registry lookup.
A Job that runs another image follows "Jobs that run another image (task 4.9)" below.
The namespace selector must scope parameter resolution before match conditions.
The current controller applies the StatefulSet before Jobs, including a rollback image before restore Jobs.
Import, backup and export-verification Jobs remain in the cell namespace; export verification still receives no cell keys or volume.
Admin scratch restore Jobs stay outside the deploy and cellctl identities.
Do not create a name-based exception, trust an annotation, or use a desired database image as verification evidence.

## Jobs that run another image (task 4.9)

With the deploy tier on, the native rule `exomem-cell-job-image` (`infra/helm/platform/templates/operator-deploy.yaml:85-112`) requires every Job image in a cell namespace to equal the image of the cell's StatefulSet. It applies to cellctl's identity and to the deploy group. Three kinds of cellctl Job run another image, so the rule refuses them. cellctl only logs a refused Job (`_run_cell_job` in `infra/cellctl/src/cellctl/reconcile.py:494-505`). Paths below are under `infra/cellctl/src/cellctl/`.

1. **An export's pack, upload and verification Jobs.** They run the image that the export's pause ran. The export row records it (`reconcile.py:4059`, `exports.py:301` and `:309`). The export's hold ends at the pause report (`exports.py:310`), and `should_attempt_upgrade` has no export check (`rollout.py:63-87`). An upgrade can therefore change the StatefulSet's image between the pause and the transfer. The transfer Jobs then run the old image, and the rule refuses them. This follows from reading the code. Nobody has reproduced it.
2. **The catalogue build Job.** It runs the target release's image while the cell serves its current release (`reconcile.py:1626-1627`, `:1641` and `:1663`; the cell is a candidate only when the two images differ). The feature is off by default (`cellctl.cataloguePrewarm`).
3. **The prepare Job.** It runs `true` under the target release's image, to pull that image before the upgrade (`reconcile.py:1218` and `:1234`; `manifests.py:1932` and `:1966`). It is on by default (`cellctl.upgradePrepareEnabled`) and declares no volumes. A refusal only reaches the log (`reconcile.py:1238`).

The other cellctl Job call sites (`reconcile.py:3726-3788`) render `spec.image`, the image of the same pass's StatefulSet, except `_run_transfer_job`, which renders the pause's image for the export Jobs above. Task 4.9 checks each of them again.

**Decision.** A Job that runs only the cell's current image keeps the native rule and its property: no registry lookup. A Job with any other image carries the label `exomem.io/image-check: release`, and Kyverno verifies each of its images against the cell family's release attestation.

1. cellctl labels a Job exactly when one of its images differs from the image of the cell's StatefulSet that cellctl applied in the same pass. Apart from an administrator, only cellctl writes a cell's StatefulSet, and it applies the StatefulSet before its Jobs, so it knows that image when it renders a Job. If an administrator changes the image in between, the native rule refuses the Job, and cellctl renders it again on the next pass. In practice the label goes on the catalogue build Job, the prepare Job, and the export transfer Jobs that an upgrade overtook.
2. The native rule admits a Job when every image equals the StatefulSet's, or when the Job carries the label.
3. A new `ImageValidatingPolicy`, `exomem-release-image-cloud-cell-job`, matches Jobs in cell namespaces that carry the label, from cellctl's identity or the deploy group. It uses the cell StatefulSet policy's attestors, repositories and family, and checks every container and init-container image. Its object selector keeps Kyverno's webhook from seeing an unlabelled Job.

**Why this holds.**
- The label chooses which check runs, never whether one runs. A Job without it must run the current image; a Job with it must run attested release images. A missing label fails closed at the native rule, and an extra label costs one verification. The label is therefore no trusted annotation and no name-based exception, as the Deploy boundary requires.
- It admits no image that cellctl cannot already put on the cell's StatefulSet, because the StatefulSet policy admits the same set: any cell-family release image from the configured repositories. An older attested release on a Job adds nothing that the StatefulSet path lacks.
- Backups and every other Job that runs the current image keep their independence from the registry and from Kyverno. An outage holds only labelled Jobs. The prepare and catalogue Jobs need the registry anyway, because they pull an image that the cell does not run. An overtaken export is rare, and cellctl retries it on the next pass.

**Rejected.**
- Kyverno verification for every Job: the hourly backup and every other Job would wait on the registry and on Kyverno, which the Deploy boundary rules out.
- Holding upgrades while an export transfers: it fixes only the export, and the catalogue and prepare Jobs still need another image.
- Moving the prepare Job to a platform namespace: it needs a new Job permission there and its own image rule, and the catalogue Job still needs one in the cell namespace.

**Build.** Task 4.9 changes the native rule and adds the policy in `operator-deploy.yaml`, adds the label to the three Job renderers in `manifests.py` with the comparison in `reconcile.py`, and adds chart render and K3s admission tests.

**Precondition for the live step.** A labelled Job's images verify on every admission; unchanged images skip verification only on the StatefulSet. A cell on an image without the cell-family attestation therefore cannot run a labelled Job, and an export that an upgrade overtakes on such a cell holds until it is started again. Before the live step, every cell's StatefulSet image verifies against the cell policy, and no export is between its pause and its verification.

Unverified: which published cell image variants carry the family assertion for the cell family, and whether the K3s test cluster can reproduce an upgrade between an export's pause and its upload.
