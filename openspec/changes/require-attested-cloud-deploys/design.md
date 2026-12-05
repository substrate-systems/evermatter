## Context

This change holds the deploy tier of `make-cloud-cells-operator-resistant` (the parent): the requirement "Deploys cannot reach tenant content", the design that builds it, and tasks 4.1 and 4.6. The parent keeps one pointer at each place where text moved. It adds the evidence task 4.10, and task 4.9's design for the Jobs that the deploy tier refused: one admission policy, one Job label and one upgrade hold.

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

With the deploy tier on, the native rule `exomem-cell-job-image` (`infra/helm/platform/templates/operator-deploy.yaml`) requires every Job image in a cell namespace to equal the image of the cell's StatefulSet. It applies to cellctl's identity and to the deploy group. Three kinds of cellctl Job run another image, so the rule refuses them. A refusal is logged (`_run_cell_job` in `infra/cellctl/src/cellctl/reconcile.py:494-505`), parks the cell's Jobs under a backoff of up to an hour (`reconcile.py:3706-3712`), and stops the cell's upgrade attempts (`rollout.py:82`). Paths below are under `infra/cellctl/src/cellctl/`.

1. **An export's pack, upload and verification Jobs.** They run the image that the export's pause ran. The export row records it (`reconcile.py:4059`, `exports.py:301` and `:309`). The export's hold ends at the pause report (`exports.py:310`), and `should_attempt_upgrade` has no export check (`rollout.py:63-87`). An upgrade can therefore change the StatefulSet's image between the pause and the transfer. The transfer Jobs then run the old image, and the rule refuses them. This follows from reading the code. Nobody has reproduced it.
2. **The catalogue build Job.** It runs the target release's image while the cell serves its current release (`reconcile.py:1626-1627`, `:1641` and `:1663`; the cell is a candidate only when the two images differ). The feature is off by default (`cellctl.cataloguePrewarm`).
3. **The prepare Job.** It runs `true` under the target release's image, to pull that image before the upgrade (`reconcile.py:1218` and `:1234`; `manifests.py:1932` and `:1966`). It is on by default (`cellctl.upgradePrepareEnabled`) and declares no volumes. A refusal only reaches the log (`reconcile.py:1238`).

The other cellctl Job call sites (`reconcile.py:3726-3788`) render `spec.image`, the image of the same pass's StatefulSet, except `_run_transfer_job`, which renders the pause's image for the export Jobs above. The restic verification Job (`reconcile.py:3920-3930`) renders the observed image; that equals the StatefulSet's, because a cell that is an upgrade candidate runs no verification (`reconcile.py:2340-2343`).

**Decision.** A Job that runs the cell's current image keeps the native rule and its property: no registry lookup and no call to Kyverno. The prepare and catalogue build Jobs, which always run the target release's image, carry a label, and Kyverno verifies their images exactly as it verifies a new cell StatefulSet's. An export's transfer Jobs never run another image, because no upgrade starts while an export transfers.

1. **One label predicate.** A Job is labelled when `metadata.labels["exomem.io/image-check"]` equals `release`, as stored. Kubernetes copies the pod template's labels to a Job that has none of its own, so such a Job is labelled and goes to Kyverno; a template label beside other Job labels does not count. The chart renders the key, the value and the producer identities (cellctl's ServiceAccount and the deploy group) once, and both policies below use that rendering.
2. **The native rule.** `exomem-cell-job-image` admits a Job when every image equals the cell StatefulSet's image, or when the Job matches the label predicate.
3. **The Job policy.** The chart renders a Kyverno `ImageValidatingPolicy` for Jobs from the same `$policy` entry as the cell StatefulSet policy (the `$policies` loop in `operator-deploy.yaml`). Every check of the cell policy therefore applies to labelled Jobs: attestors, repositories, family, and any check added to that entry later, such as the release floor of `contain-cloud-controller-compromise` D8. It matches `batch/v1` Jobs on CREATE only, in cell namespaces, from the same producers, with an object selector equal to the label predicate. Kyverno's webhook therefore never sees an unlabelled Job. Job pod templates are immutable, so an UPDATE cannot change an image, and the server-side apply that cellctl repeats on every pass does not call Kyverno.
4. **cellctl labels by kind.** `render_prepare_job` and `render_catalogue_build_job` always set the label, since both render the target image, which differs from the current one. No other renderer sets it.
5. **An export holds upgrades.** `should_attempt_upgrade` returns false while the cell has an export between its pause and the end of its verification Job, or until that export fails or expires. The transfer Jobs then run the image of the StatefulSet that the pause ran, and the native rule admits them. One export holds the cell's upgrade for at most that export's deadline. Exports go first: cellctl never delays an export for an upgrade, so back-to-back exports of one cell keep it on its current release until a pass finds none in `packing`, and an export of the owner's cell holds the fleet's rollout, because the owner's cell is the canary and an ineligible canary blocks the fleet (`rollout.py:105-123`). This is accepted: an export is the owner's action on their own data, the cell keeps serving the release it ran when the export started, and the canary is the operator's own cell. While it waits, the rollout row reports `CANARY_EXPORTING` with the owner's cell, so a held rollout says why it waits; a refused owner reports `CANARY_PARKED` instead, and neither code replaces an operator's pause.
6. **A labelled Job fails alone.** Prepare and catalogue builds are best effort. A refusal or failed admission of a labelled Job, whatever its status code, is logged, and it never aborts the pass, parks the cell's other Jobs, or blocks the cell's upgrade. Before task 4.9, `_run_prepare_jobs` re-raised a non-4xx error before the per-row loop; it now logs it, so a Kyverno outage costs pre-pull time and catalogue builds. An upgrade that is due during the outage costs more: `_start_upgrade` stops and backs up the cell on its current image, then the target apply reaches the cell StatefulSet policy, which fails closed with a 500. cellctl treats the 500 as transient, so the cell stays stopped until `upgrade_stall_bound` restarts it on the previous image and pauses the rollout with `UPGRADE_STALLED`. After the first failed create that is not a refusal, the pass creates no more prepare Jobs, so a slow verifier costs one webhook timeout per pass, not one per waiting node; the next pass tries again.

**Why this holds.**
- The label chooses which check runs, never whether one runs. A Job without the label must run the current image. A Job with it must run attested release images. A wrong value, or a template label on a Job with other labels, leaves the Job unlabelled, so the native rule refuses any other image. Both policies read the same stored labels.
- Labelled Jobs admit no image that the cell StatefulSet policy would refuse, because both policies render from one entry.
- Backups, exports and every other Job keep their independence from the registry and from Kyverno. An outage holds pre-pulls and catalogue builds, which need the registry anyway to pull an image that the cell does not run, and an upgrade due during the outage stalls as point 6 describes.
- If Kyverno fails open (its webhook missing or set to ignore failures), cellctl's scope policy still limits every image to a digest in a configured repository (`infra/helm/platform/templates/cellctl.yaml:880-886`).

**Rejected.**
- Kyverno verification for every Job: the hourly backup and every other Job would wait on the registry and on Kyverno, which the Deploy boundary rules out.
- Labelling the transfer Jobs instead of holding upgrades: it needs a per-Job image comparison in `_run_transfer_job`, and it makes exports depend on Kyverno. The upgrade hold costs one export deadline of delay per export (point 5).
- Moving the prepare Job to a platform namespace: it needs a new Job permission there and its own image rule, and the catalogue Job still needs one in the cell namespace.

**Build.** Task 4.9 changes the native rule and adds the Job policy in `operator-deploy.yaml`, adds the label to the two renderers in `manifests.py`, adds the export check to `should_attempt_upgrade` in `rollout.py`, moves the read of cells with an export in `packing` (`reconcile.py:2297`; the state spans the pause to the verification's result, `exports.py:303` and `:401`) before the upgrade selection (`reconcile.py:2223`) so that the check can use it, and isolates labelled Job failures in `reconcile.py`. It adds chart render tests, cellctl unit tests and K3s admission tests.

**Disposable K3s evidence.** The signed target built and staged a catalogue while the old cell stayed ready (`test_image_admission_runtime_builds_the_target_catalogue_while_the_cell_serves` in `tests/test_hosted_k3s_admission.py`, CI job "Scoped image admission runtime"). With Kyverno scaled to zero, a real prepare Job received a webhook error; the controller completed its pass, recorded a Restic snapshot from the nightly backup and restarted service on the current image (`test_cellctl_against_a_real_k3s_cluster[image_verifier_outage]` in `infra/cellctl/tests/test_k3s_integration.py`, CI job "Live K3s integration suite (platform)"). That case withdraws the release target after its first pass, so recovery is proven with no release pending. Not proven: an upgrade that starts during the outage, and the upgrade's own backup and restart under the deploy tier.

**Precondition for the live step.**
- Every cell's StatefulSet image verifies against the cell policy, because a server dry run with an unchanged image skips verification (the policies' `new-or-changed-image` condition in `operator-deploy.yaml`). For each digest, run `gh attestation verify --format json` with `--predicate-type` set to the profile's `familyPredicateType` (`files/image-admission-v1.json`) and `--cert-identity-regex` set to the certificate subject that the policy requires (the attestor's `subjectRegExp` in `operator-deploy.yaml`), for the repository that built the image: an image from the older repository pair has its own builder (the repository and builder pairs of `cellctl.cellImageRepositories`, which `operator-deploy.yaml` reads). The command checks only the signer and the predicate type, so compare `predicate.family`, `predicate.source.repository` and `predicate.source.ref` in its output with the values that the policy compares (the family and source checks of the policy's validations in `operator-deploy.yaml`).
- No export is between its pause and the end of its verification.
- The tier goes on with `cellctl.upgradePrepareEnabled` and `cellctl.cataloguePrewarm` off. Turn them on only after the Job policy reports Ready and its webhook exists with the object selector and `failurePolicy: Fail`, because Kyverno registers webhooks asynchronously and registers none for a policy that fails to compile.
- Kyverno's `forceFailurePolicyIgnore` stays off, and its configured webhook selectors stay at the chart defaults.

Unverified: which published cell image variants carry the family assertion for the cell family.
