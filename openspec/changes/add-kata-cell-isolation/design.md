# Kata on dedicated cell hosts

## Context

The current platform runs Kubernetes workloads under a shared host kernel. The cell admission policy already rejects a controller-selected `runtimeClassName`. Dedicated storage stays on its enrolled node until the cell move procedure verifies recovery.

The containment comparison follows the blast-radius row of the primary-source roster. A VM boundary reduces what cell code can reach. The platform still needs its separate checks on requests, credentials, workload fields and network access. [Containment patterns](https://www.anthropic.com/research/how-we-contain-claude) · [Kata architecture](https://github.com/kata-containers/kata-containers/tree/main/docs/design/architecture)

## Decisions

### One operator-controlled runtime selection

Install a security-patched, pinned Kata build and bind it to a pinned containerd handler on eligible dedicated hosts. Keep workload-supplied runtime overrides blocked in admission and in the effective handler configuration. Use the Node authorizer and NodeRestriction-protected labels for host qualification. The platform chart owns the `RuntimeClass` and the operator-owned release input supplies the explicit cell cohort to cellctl and admission. Admission requires the selected class and compatible placement without weakening image, identity, volume or network rules. [Kubernetes RuntimeClass](https://kubernetes.io/docs/concepts/containers/runtime-class/) · [Kubernetes node isolation](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#node-isolationrestriction) · [Kata security advisories](https://github.com/kata-containers/kata-containers/security/advisories)

Check submitted workload templates under the existing cellctl admission rule. Keep its exact placement checks, including the bounded `nodeName` exception for image warming. Check data-bearing Pods using the operator-owned namespace selection, including Pods created by the StatefulSet and Job controllers. At Pod admission, check the selected class and the placement after Kubernetes adds the RuntimeClass selector. Prove the existing image-warming and placement rules still work. Confirm the effective handler configuration and actual VM-backed sandboxes through the container runtime in the isolated cluster.

Before either runtime switch, the operator enters a transition state. At template and Pod admission, refuse serving Pods and writers while it holds. Admit only the operator-authorized read-only backup on the stopped source. Confirm the old writers have exited and released the source volume. Take and verify the off-host backup under the current runtime. Wait for all old data-bearing Pods to terminate. Change the selected runtime and verify its admission rules before the operator ends the transition. Accept the switch when the cell is ready and every running data-bearing Pod uses the selected runtime.

A return to the default runtime must preserve the original volume and its acknowledged writes, including writes made under Kata. A failure to fit or start leaves the cell unavailable. Keep one cohort entry for the first canary. Revisit cohort representation before expanding to the product load target.

Keep the original namespace, claim and physical volume under an operator-owned custody hold from cohort entry through each runtime transition. Bind the hold to their immutable identities. Apply the hold to deletions by controllers as well as by cellctl. Refuse changes to the volume binding, reclaim policy or ownership metadata that could remove or replace held storage. The operator verifies the same volume identity before resuming from rollback.

After the operator verifies node loss and fences the source, the operator authorizes one replacement through the existing node-loss recovery procedure. Keep the namespace and serving held. Permit the procedure to set the source volume to Retain, retire its claim, and create the replacement claim on the qualified host. Keep the old physical volume protected.

TopoLVM binds a claim when a Pod first uses it. The operator runs a one-shot placement Job on the qualified replacement host. Admit its exact template and Pods with only the new claim, no backup credentials, and the fixed `true` command. Allow CSI to initialize the empty filesystem through the PVC source. Set the container's mount to read-only. Verify and hold the bound replacement claim and physical volume before draining the placement Pods. Keep both volumes held across restore attempts.

Before a restore starts, independently enforce the operator's authorization for the verified Kata snapshot and the held replacement volume. The closed Job command alone leaves snapshot selection to cellctl. For the disposable trial, admit only the operator-authorized restore Job and its Pods with the exact snapshot and volume binding. Tenant recovery requires the deployed restore authorization contract. The operator allows serving after verifying the recovered data on the held replacement. [Restore authorization](../contain-cloud-controller-compromise/design.md)

If the Kata handler cannot run a backup, keep the cell stopped and preserve its original volume. The operator can reuse the verified stopped-source snapshot when trusted evidence shows it covers all acknowledged writes. Otherwise the operator selects a stopped recovery state that admits one operator-authorized backup Job and its Pods under the default runtime. Admission confines the Job to the original volume mounted read-only and the cell's scoped backup credentials. It rejects serving Pods and any data-bearing workload from cellctl throughout recovery. The operator verifies the backup and drains its Pods before selecting the default runtime on the original volume. If verification fails or the operator cancels recovery, the cell stays stopped and the custody hold stays in force.

### Qualify storage and pressure in K3s

Qualify the LUKS2-backed TopoLVM filesystem class and filesystem sharing in an isolated K3s cluster with the same storage configuration. Use disposable claims, separate trial backup and staging destinations, and scoped trial credentials and export grants. Prove that the trial cannot write to live destinations. Exercise full export with the closed Job policy enforced. That policy must admit the upload Job's exact spool-only `subPath` on the same export's staging claim. The Docker filesystem-sharing trial slowed cold search, readiness, import startup and durable writes. The guest pressure probe required enabling pressure monitoring explicitly. These results motivate the checks on the encrypted K3s path.

The separate Docker block test improved several reads. Direct block assignment needs CSI integration and limits mount and Pod access. If filesystem sharing misses acceptance, bring the block-storage decision separately. [Closed Job contract](../contain-cloud-controller-compromise/specs/cloud-controller-containment/spec.md) · [Kata direct block assignment limits](https://github.com/kata-containers/kata-containers/blob/main/docs/design/direct-blk-device-assignment.md#assumptions-and-limitations)

Verify guest memory pressure reporting and the cell's response while observing host pressure separately. Use the Cloud load target of 10,000 tenants with one cell each. Run both runtimes on identical generated cell data and record its record count, file count and bytes. Measure cold and warm recall and search, import startup, writes, serving readiness, export, backup and restore. All existing service, quota, backup and recovery gates still apply. Report measured workflow latency and recovery time against matched results on the default runtime. The operator sets limits for any uncovered workflow before expanding. [Cloud load target](../archive/2026-11-26-file-imports-on-the-cell/design.md) · [Service latency contract](../add-service-cell-contract/specs/service-cell-contract/spec.md) · [Backup verification](../../specs/cloud-backup-verification/spec.md) · [Local node-loss recovery](../../../docs/runbooks/cloud-node-loss.md)

### Price the host, then calculate density

Measure the memory and CPU available after platform services and headroom. For scheduler fit, divide the memory budget by the scheduled cell and overlapping Job requests, including Kata overhead, and round down. Apply the existing capacity contract's measured warm-peak memory floor with supported Job overlap. Use the smaller of those memory capacities and the CPU and encrypted local-storage capacities for the cost estimate. Keep container requests and limits, and account for Pod overhead in namespace quota. The one-cell trial supplies an estimate. Before tenant rollout, prove the estimated occupancy with competing disposable cells and verify adequate free capacity on a qualified replacement host. Quote monthly and setup costs separately for the serving host and its recovery reserve. Record the date, currency and tax terms. [Kubernetes Pod Overhead](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-overhead/) · [Shared-host capacity contract](../add-cloud-service-resource-policy/specs/cloud-service-resource-policy/spec.md)

Price the isolated trial for one source host and one recovery host. At the published AX42-1 rate for Falkenstein or Helsinki, two newly rented hosts would cost €194.60 per month and €98 setup, excluding IPv4 and VAT. Check available inventory before any purchase decision. [Hetzner dedicated server price schedule](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/)

The dedicated selector assigns one cell to each trial host. In a separate shared-placement example, assume 56 GiB after reserves, a combined cell and Job request of 3 GiB, and combined Kata overhead of 1 GiB. Those requests fit 18 cells under the default runtime and 14 under Kata. Expansion to shared placement needs its own decision and qualification. The measured warm-peak floor, CPU, storage and recovery capacity determine the actual number of hosts.

## Rollout and recovery

1. Qualify the pinned runtime and encrypted filesystem on the source and replacement hosts in the isolated test cluster.
2. Stop the disposable cell and verify a fresh off-host backup of its stopped source.
3. Switch the drained cell and verify admission, VM-backed sandboxes, readiness and operating overhead under Kata.
4. Make the Kata handler unavailable in the test cluster. Rehearse authorized same-volume rollback and verify writes acknowledged under Kata.
5. Return the disposable cell to Kata using the same stopped-source checks and verify a fresh Kata backup.
6. Fence the original host and restore the Kata backup on a qualified replacement while Kata stays selected.
7. Present recovery and latency proof, the occupancy estimate and host costs. Prove the proposed occupancy before any tenant rollout decision.

The seccomp profile follows its own acceptance work after the closed Job policy. The Kata qualification does not replace it.
