## Why

`make-cloud-cells-operator-resistant` (the parent) adds the requirement "Deploys cannot reach tenant content". It also holds tasks that wait on a hardware key, a rented host and the tenant-lock build, so it cannot archive for weeks.

Another change, `adopt-fair-source-licence`, modifies that requirement. A MODIFIED delta needs the requirement in the canonical `cloud-operator-access` spec first. This change takes the deploy tier out of the parent, so that it can archive on its own.

Two findings from reading the shipped code against the moved text:

- The release mechanism has changed since the text was written. The release tag now points at an isolated release commit outside the ancestry of `main`, and a write-once origin record on trusted `main` binds the tag to its source. The moved sentences about the release ref now define it by its protection and its source, and cite the `software-release` requirements for the mechanism.
- With the deploy tier on, the chart's native Job rule refuses three kinds of cellctl Job, because they run an image other than the cell StatefulSet's. Task 4.9 settles how the deploy tier admits them, and builds it.

## What Changes

- **The deploy tier moves here from the parent.** That is the requirement "Deploys cannot reach tenant content" and its scenarios, design D6 item 2 with its amendment of 2026-11-10, the "Deploy boundary" text of Batch B, and tasks 4.1 and 4.6. The text moves word for word, except the sentences about the release ref that the shipped mechanism has overtaken. The parent keeps one pointer at each place, and keeps task 4.7, which waits on 4.1 and 4.6.
- **Jobs that run another image.** A Job that runs the cell's current image keeps the native rule and its property of no registry lookup. The prepare and catalogue build Jobs carry a label, and a Kyverno policy rendered from the cell StatefulSet policy verifies their images. No upgrade starts while an export transfers, so export Jobs keep the current image. The change adds that policy, the label and the upgrade hold, and no chart value or requirement.
- **Tasks.** Task 4.9 settles that design, with its own review, and builds it. Task 4.10 closes the evidence gaps of task 4.1 on the disposable K3s. Task 4.1's live step waits on task 4.9.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cloud-operator-access`: the requirement "Deploys cannot reach tenant content", moved from the parent. Its release-ref sentences describe the shipped mechanism, and its guarantee is unchanged: only the release App creates release tags, from a source that `main` contains, and a branch cannot produce a release ref.

## Impact

- **Tests and live steps:** task 4.10 uses the disposable K3s harness in `tests/test_hosted_k3s_admission.py`. Task 4.6 changes repository settings, as the parent planned.
- **Platform chart and cellctl:** task 4.9 changes the native Job rule and adds the Job policy in `infra/helm/platform/templates/operator-deploy.yaml`, labels the prepare and catalogue Jobs in cellctl's renderers, and holds a cell's upgrade while it has an export in transfer. The deploy tier stays off by default.
- **Parent:** `make-cloud-cells-operator-resistant` loses the moved text and gains pointers to this change. Its requirement list, design and tasks otherwise stay as they are.
- **Other changes, not edited here:** `automate-cloud-releases`, `contain-cloud-controller-compromise` and `adopt-fair-source-licence` cite the parent's task 4.1 or 4.6, or the moved requirement. Their owners update those references.

**Not changed:** the full chart upgrade, which stays an admin action, the minimum release and the deploy subject, which stay with `contain-cloud-controller-compromise` and the parent's task 4.7, and the custody of the CI path to the deploy identity, which stays task 4.7 of the parent.
