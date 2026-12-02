# Kata on dedicated cell hosts

## Context

The current platform runs Kubernetes workloads under a shared host kernel. The cell admission policy already rejects a controller-selected `runtimeClassName`. Dedicated storage stays on its enrolled node until the cell move procedure verifies recovery.

The containment comparison follows the blast-radius row of the primary-source roster. A VM boundary reduces what cell code can reach. The platform still needs its separate checks on requests, credentials, workload fields and network access. [Containment patterns](https://www.anthropic.com/research/how-we-contain-claude) · [Kata architecture](https://github.com/kata-containers/kata-containers/tree/main/docs/design/architecture)

## Decisions

### One operator-controlled runtime selection

Install a security-patched, pinned Kata build and bind it to a pinned containerd handler on eligible dedicated hosts. Keep workload-supplied runtime overrides blocked in admission and in the effective handler configuration. Use the Node authorizer and NodeRestriction-protected labels for host qualification. The platform chart owns the `RuntimeClass` and the operator-owned release input supplies the explicit cell cohort to cellctl and admission. Admission requires the selected class and compatible placement without weakening image, identity, volume or network rules. [Kubernetes RuntimeClass](https://kubernetes.io/docs/concepts/containers/runtime-class/) · [Kubernetes node isolation](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#node-isolationrestriction) · [Kata security advisories](https://github.com/kata-containers/kata-containers/security/advisories)

Check submitted workload templates under the existing cellctl admission rule. Keep its exact placement checks, including the bounded `nodeName` exception for image warming. Check data-bearing Pods using the operator-owned namespace selection, including Pods created by the StatefulSet and Job controllers. At Pod admission, check the selected class and the placement after Kubernetes adds the RuntimeClass selector. Prove the existing image-warming and placement rules still work. Confirm the effective handler configuration and actual VM-backed sandboxes through the container runtime in the isolated cluster.

Stop serving and drain writers before the switch. Take and verify a fresh off-host backup from the stopped source under the current runtime. Wait for the backup and other old data-bearing Pods to terminate before changing the cohort. Accept the switch when the cell is ready and every running data-bearing Pod uses the selected runtime. A return to the default runtime must preserve the original volume and its acknowledged writes, including writes made under Kata. A failure to fit or start leaves the cell unavailable. Keep one cohort entry for the first canary. Revisit cohort representation before expanding to the product load target.

If the Kata handler cannot run a backup, keep the cell stopped and preserve its original volume. The operator can reuse the verified stopped-source snapshot when trusted evidence shows it covers all acknowledged writes. Otherwise the operator takes and verifies an offline backup from the original volume. That backup uses a read-only mount and scoped credentials under the approved default runtime. The controller cannot request this recovery path. After verification the operator can switch the original volume back to the default runtime.

### Qualify storage and pressure in K3s

Qualify the LUKS2-backed TopoLVM filesystem class and filesystem sharing in an isolated K3s cluster with the same storage configuration. Use disposable claims and an isolated backup destination with scoped credentials. Use the mount layout admitted by the closed Job policy. Exercise real export end to end and preserve the upload Job's narrow spool access. The Docker guest block test improved several reads, and cold search, import startup and durable writes still slowed. Direct block assignment needs CSI integration and limits mount and Pod access. If filesystem sharing misses acceptance, bring the block-storage decision separately. [Closed Job contract](../contain-cloud-controller-compromise/specs/cloud-controller-containment/spec.md) · [Kata direct block assignment limits](https://github.com/kata-containers/kata-containers/blob/main/docs/design/direct-blk-device-assignment.md#assumptions-and-limitations)

Verify guest memory pressure reporting and the cell's response while observing host pressure separately. Use the Cloud load target of 10,000 tenants with one cell each. Run both runtimes on identical generated cell data and record its record count, file count and bytes. Measure cold and warm recall and search, import startup, writes, serving readiness, export, backup and restore. All existing service, quota, backup and recovery gates still apply. Report measured workflow latency and recovery time against matched results on the default runtime. The operator sets limits for any uncovered workflow before expanding. [Cloud load target](../archive/2026-11-26-file-imports-on-the-cell/design.md) · [Service latency contract](../add-service-cell-contract/specs/service-cell-contract/spec.md) · [Backup verification](../../specs/cloud-backup-verification/spec.md) · [Local node-loss recovery](../../../docs/runbooks/cloud-node-loss.md)

### Price the host, then calculate density

Measure the memory and CPU available after platform services and headroom. Estimate cell slots from the tightest CPU, memory and encrypted local-storage constraint, including overlapping Jobs. Compute memory slots by dividing the cell memory budget by the scheduled cell request plus Kata overhead and rounding down. Add measured overhead for the permitted overlap to the selected cell's quota and keep existing container requests and limits. The one-cell trial supplies an estimate. Before tenant rollout, prove the estimated occupancy with competing disposable cells and verify adequate free capacity on a qualified replacement host. Quote monthly and setup costs separately for the serving host and its recovery reserve. Record the date, currency and tax terms. [Kubernetes Pod Overhead](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-overhead/) · [Shared-host capacity contract](../add-cloud-service-resource-policy/specs/cloud-service-resource-policy/spec.md)

Hetzner lists the AX42-1 at €97.30 per month and €49 setup in Falkenstein and Helsinki, excluding IPv4 and VAT. For an example calculation, assume a host has 56 GiB for cells after reserves, each cell requests 3 GiB, and Kata overhead is 1 GiB. Memory then allows 18 cells under the default runtime and 14 under Kata. If memory is the tightest constraint, 15 cells would need one extra host at the quoted price. The one-cell trial supplies the overhead for an estimate. [Hetzner dedicated server price schedule](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/)

## Rollout and recovery

1. Qualify the pinned runtime, encrypted filesystem and pressure signals on a dedicated host in the isolated test cluster.
2. Stop the disposable cell and verify a fresh off-host backup of its stopped source.
3. Switch the drained cell and verify admission, VM-backed sandboxes, readiness and operating overhead under Kata.
4. Make the Kata handler unavailable in the test cluster. Rehearse authorized same-volume rollback and verify writes acknowledged under Kata.
5. Return the disposable cell to Kata using the same stopped-source checks and verify a fresh Kata backup.
6. Fence the original host and restore the Kata backup on a qualified replacement while Kata stays selected.
7. Present recovery and latency proof, the occupancy estimate and host costs. Prove the proposed occupancy before any tenant rollout decision.

The seccomp profile follows its own acceptance work after the closed Job policy. The Kata qualification does not replace it.
