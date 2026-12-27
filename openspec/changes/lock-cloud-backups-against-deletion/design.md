## Context

- **Repository.** Each Cloud cell backs up with restic to `s3:<endpoint>/<bucket>/cells/<cell_id>`.
- **Keys.** Its key comes from a per-cell object-store key with list, read, write and delete in that prefix. Today the controller creates those keys with a parent key that holds `listKeys`, `writeKeys`, `deleteKeys`, `listFiles` and `deleteFiles`. That key is account-wide, because the provider allows key creation only on account-level keys.
- **Retention.** Restic's policy is `--keep-daily 7 --keep-weekly 4` (`--keep-hourly 24` added where hourly backups run), and `forget --prune` follows each backup.
- **Bucket contents.** The same bucket holds import and export staging objects under each cell's prefix. It has native versioning but no Object Lock.

## Goals / Non-Goals

**Goals**
- No running service, and no single leaked key, can remove a cell's backup data before a fixed retention date.
- Restic keeps working unchanged.
- Import and export staging objects keep their short lifetimes.

**Non-Goals**
- Confidentiality of backups. That is `contain-cloud-controller-compromise` D5.
- Protection against the hosting account owner closing the account.

## Decisions

### D1. A dedicated backup bucket

Object Lock's default retention applies to every new object in a bucket. If the lock covered the existing bucket, each staged import and each export would also stay for the retention period. That raises cost, and it keeps a tenant's export after the tenant deleted it.

The backups therefore move to a new bucket with Object Lock enabled and default retention set. The existing bucket keeps imports and exports.

### D2. Compliance mode, with locks kept 30 days ahead

- **Compliance mode.** No key can shorten or remove a version's retention in this mode, the account owner's included. Governance mode allows a bypass with a capability, and that capability would be one more key to protect.
- **Retention runs from creation, not from deletion.** The default retention sets each version's lock to its creation time plus N days. Restic keeps long-lived packs for stable data. A pack written 25 days ago with a 30-day default is locked for only 5 more days. If an attacker hides it today and the hide is noticed a week later, the pack is gone.
- **Locks are extended on a schedule.** Compliance mode allows a lock to be extended. A daily job extends due locks on current versions in the backup bucket, so a later hide preserves the lock margin.
  - The extender uses a bucket-scoped credential for lock maintenance. Compliance-mode deadlines can only move later.
  - It runs as its own small CronJob, with its own service account, in its own namespace, outside both the `exo-cell-*` namespaces and `cellctl`'s namespace. Admission, not RBAC, keeps `cellctl` out: `cellctl`'s ClusterRole can write Jobs and Secrets in any namespace, but its admission rule 1 refuses its writes outside `exo-cell-*`, apart from the few exceptions listed next. It has no CronJob permission and no Secret read. A chart check requires that the extender's namespace can never be one that admission rule 1 lets `cellctl` write: no `exo-cell-*` name, not `cellctl`'s own namespace, and not the local-storage reservation namespace.
  - The 23-day window assumes the scheduled runs keep the margin. A missed run can shorten that window by a day. Further missed runs can shorten it further. The watcher alerts when it sees a lock fall below the margin.
  - The key watcher raises that alert from outside the cluster, by checking the outcome rather than a heartbeat. Each run lists the current version of every name in the backup bucket. It raises `BACKUP_LOCK_MISSING` when one has no lock or a governance-mode lock, and `BACKUP_LOCK_SHORT` when its compliance-mode lock ends sooner than the margin. The two stay apart, so that a missing lock that stays active cannot hide a refused run's short locks, which the receiver would otherwise not email again. It raises `BACKUP_LOCK_LONG` when a lock ends more than R plus one day ahead, as a check of the extender's guard that does not trust the extender. So these alerts cover a missed run, a refused, failed or partial run, a skipped version and an upload without the default lock. A missed run that leaves every lock above the margin puts nothing at risk and raises nothing. The watcher's backup list key gains `readFileRetentions` for this.
  - Turn the watch on after the extender has completed its first pass and the log confirms its updates. A version with only its default 30-day lock falls inside the 23-day margin after 7 days.
  - Each scheduled run must reach every due version within its daily window W (6 hours). A lock counts down one day between windows. A run can reach a version up to W after the window opens. The threshold is therefore the margin plus one day plus W, or 24 days and 6 hours for a 23-day margin. Spread targets extend each version about every 4 days.
- **An extension is irreversible, so the extender fails closed.** In compliance mode, nobody can undo a lock date that was set too far ahead. A bug that set years instead of days would lock every version, and its storage cost, for years.
  - Three configured values drive the rest: the retention R (30 days), the margin M (23 days) and the run window W (6 hours). The bucket's default retention is R. Spread targets lie at or before R. The guard is R plus one day, which also allows conversion of a governance lock that already ends between R and the guard. The threshold is M plus one day plus W. The chart refuses a configuration where M plus one day plus W is not less than R. The key watcher keeps M in its pinned set. When M changes, update the chart and the pinned set to keep them in step.
  - The job stops pending work if it calculates a date more than R plus one day ahead (31 days). It sends no update with that date. Earlier updates and requests already in flight can still take effect. The extender holds no alert credential. The key watcher alerts the next time it sees a lock below the margin. The cause stays in the extender's log.
  - The guard does not trust the local clock alone. Before each run, the job compares local time with the provider's time from its authorization response. It refuses when they differ by more than five minutes, so a fast clock cannot set a lock far in the future; the run then fails as above.
  - An incomplete watch raises `BACKUP_LOCK_UNKNOWN` alongside any failures it observed. Only a complete watch can clear a lock alert.
  - The chart's R alone cannot stop a wrong R, because the target and the guard both follow it. So before any update the extender reads the bucket's default retention through the provider, and refuses (reason `retention`) when the chart's R is longer than the bucket's. A retention that the provider withholds or that does not parse is a refusal too, never "none". It proceeds when the bucket's retention is longer or absent: the key watcher already alerts on that drift, and refusing then would let whoever changed the bucket stop every extension. Terraform bounds the bucket's retention to 1-60 days, and the chart's schema bounds R the same way.
  - Its key is admin-tier custody under `make-cloud-cells-operator-resistant` D6.
- **How the extender runs.**
  - **Schedule and deadline.** The chart renders a daily UTC CronJob from `runAt` and passes that time and W to the extender. The provider's time plus the five-minute clock tolerance selects the latest daily window. The extender starts no listing of file versions or update at or after that window closes. The same deadline applies to retries. Only an explicit manual run starts a fresh window from the provider's time. The CronJob keeps scheduled Jobs from overlapping. The late creation grace and the Job's lifetime total at most 23 hours and 30 minutes. This leaves room for ordinary delays and clock tolerance. Kubernetes starts the lifetime when the Job controller processes the Job. After a long control-plane interruption, a stale Job can use the current day's window. Treat the margin as unverified until a complete pass after recovery and a clear watch.
  - **Clock.** It reads the provider's time from the `Date` header of its authorization response, and refuses when the local clock differs by more than five minutes.
  - **What it extends.** A current version is due if it has no lock, a governance lock, or a compliance lock that ends before the threshold. Count from the later of the run's start and its instant. An unfinished upload is skipped. A governance lock that ends beyond the guard is skipped and counted as refused. The run continues and reports a partial result.
  - **Spread targets.** The default target for a compliance lock lies between the provider's time plus the threshold plus one day and the provider's time plus R. A hash of the file ID and the run's instant chooses the target. Extending every due version to R would keep the first run's cohort, most of the bucket, due together every sixth day. Because the hash includes the run's instant, each run spreads its versions afresh, so a cohort dissolves within a few cycles instead of returning on fixed multiples, and a repeated call within one run sets the same date. The spread keeps the margin proof: every target lies beyond the threshold, so a version is due again only once its remaining time falls under the threshold, and the run that finds it due reaches it within W of its scheduled time. It costs more calls on average, all in a call class the provider does not charge for. When R lies less than one day beyond the threshold, the spread is empty and the target is the provider's time plus R, the latest date the guard allows less one day.
  - **Governance locks.** Use the later of the spread target and the existing governance deadline. Shortening a governance lock requires a capability the extender's key does not have.
  - **Guard.** Before each call, the date must lie at or before the provider's time plus R plus one day.
  - **Throughput.** It processes the listing page by page and holds at most one page's due versions. Updates run with a fixed parallelism from the chart (bounded in the schema), and a call that the provider refuses with a retryable status is retried with backoff. A version that the provider refuses for good is skipped and makes the run partial; it does not stop the run.
  - **Report.** The run ends with one log line: complete or partial, the reason when not complete, the number of due versions, the number extended, the number refused, and the elapsed time. The listing must end with an explicit null cursor. Readable retention with an explicit null mode and an absent or null deadline means a version has no lock. An extension counts only when the provider confirms the version and the requested compliance deadline. A failed run names one value-free reason: `clock`, `retention`, `guard`, `deadline`, `listing` or `provider`, or `internal` for an unexpected error, which adds only the error's class and code location.
  - **Place.** The extender is a second entrypoint of the key custodian's package and image (`infra/key-custodian`, image `evermatter-key-custodian`), imports nothing from `cellctl`, and runs in its own namespace (a schema constant, like the custodian's), with its own ServiceAccount (no token mounted, no RBAC), its own Secret with the extend-only key, a default-deny NetworkPolicy that allows only DNS and HTTPS egress outside the cluster, and the custodian's node selector. It sets no priority class: a node that cannot schedule it delays the run, and the key watcher's outcome alert covers that like any missed run. The schema refuses it enabled without a digest-pinned custodian image, and the chart refuses it when `cellStorage.local.reservationNamespace` names its namespace.
  - **Values.** R, M, W, `runAt` and the parallelism are chart values. The chart refuses M plus one day plus W at or above R. The key watcher keeps its own copy of M in its pinned set.
  - **First run.** Ship the extender disabled. Its start does not wait for the closed workload templates of `contain-cloud-controller-compromise` D3, nor for the retirement of writer keys that were reachable outside them.
    - An earlier version of this design waited for both. The reason was one shared run window: a leaked writer key can add enough objects to keep the run from other cells' files.
    - Without the extender no version is extended at all, so the lock of every long-lived pack runs out. A run that a flood cuts short still extends some versions, and `BACKUP_LOCK_SHORT` names the shortfall. Waiting therefore protects nobody.
    - A flood costs more storage with the extender than without it, because the extender renews the added objects until someone hides them. The growth alert of task 2.2 has to show it.
    - The closed templates keep their task 4.2 in that change. Task 2.6 here retires the older writer keys after it.

    Before enabling the extender, rehearse with the same capabilities on a disposable bucket with Object Lock and no default retention. The rehearsal uses R of 7 days, M of 3 days and W of 1 hour. It checks the provider clock, the restricted-key listing and update calls, an equal-date repeat, and whether the key can convert governance to compliance without shortening the lock.
  - **Residual.** A leaked extender key can set irreversible compliance locks on current and hidden versions beyond the job's date limit. The watcher lists only current versions. Hidden versions can stay past the expiry in a deletion record. Admin-tier custody protects the key.
- **30 days.** This margin covers the time to notice a mass deletion and recover from it.
- **Cost.** One retention update per current version each time its lock nears expiry, about 8 per version per month with spread targets. Retention updates are Class A calls and list calls are Class C. The provider charges nothing for either on pay-as-you-go accounts (task 1.2), so the extender's cost is the storage it keeps, not its calls.

### D3. Deletes hide; the lifecycle removes after the lock

- **What restic sees.** A delete through the S3 API on a versioned bucket hides the file and keeps its versions. Restic sees a normal delete, and its `prune` works on the visible files. Task 1.1 confirmed this with restic 0.19.1 over the S3 API: `init`, `backup`, `forget --prune`, `check`, `key add` and `key remove` all succeeded in compliance mode. Every delete, restic's lock files included, became a hidden version, and every upload carried the default lock.
- **Removal.** A lifecycle rule removes hidden (noncurrent) versions once their lock has expired. It never expires a current version, so live restic packs and the cell's escrow copy (`contain-cloud-controller-compromise` D5) stay until something hides them.
- **Minted keys are not limited.** Task 1.1 refuted the assumption that a minted key holds only a subset of its parent key's capabilities. A key without `writeBuckets` or a bypass capability minted keys with `writeBuckets`, `bypassGovernance`, `writeFileRetentions` and `readFiles`. A key with `writeBuckets` then removed the bucket's default retention, and the next upload carried no lock and could be deleted outright. No key could switch Object Lock off, or shorten or remove an existing lock.
  - So whoever can create keys can make new backups unlocked, or extend locks without bound. That stays true for the custodian after the account split, because there is no subset rule. `contain-cloud-controller-compromise` D9 therefore moves key creation out of the controller into a key custodian, and adds a key watcher outside the cluster that alerts on any other key and on any change to this bucket's settings.
  - A change to the default leaves each existing version's retention deadline in force. The next watch reports drift. Use the existing versions' deadlines to determine how much time remains to recover.
- **The per-cell keys.** In compliance mode, no key can remove a locked version. A per-cell key may therefore keep the delete capability that restic needs, because on a locked version that delete only hides. Task 1.1 confirmed that restic's deletes through a per-cell key became hidden versions. The controller keeps only a list-only key for this bucket, so it removes nothing here directly.
- **A deleted cell.** The key custodian hides the cell's files with its per-cell key, then deletes the key. It does this only on a deletion record that Substrate signed, after a grace period (`contain-cloud-controller-compromise` D9). The lifecycle rule removes the versions once their retention ends.
  - *Amendment, 2026-11-09.* `automate-cell-storage-deletion` D2 changes the order. The custodian deletes the cell's key once the namespace is gone. After the grace, a short-lived purge key, with only `listFiles` and `writeFiles`, hides the files.

### D4. Recovery from a mass deletion

A runbook procedure lists a cell's file versions as of a point in time and restores the hidden versions of its repository. It then checks the repository with `restic check`. A rehearsal proves the procedure on a disposable cell whose repository was deleted.

### D5. Migration

0. The locked bucket lives in the cell-data member account that `contain-cloud-controller-compromise` D9 phase 1 creates. The custodian's key belongs to that account. The other platform buckets stay in the current account, out of reach of any key that the custodian can create.
1. New cells start in the locked bucket.
2. Each existing cell copies its repository with `restic copy` into a new repository in the new bucket, one cell at a time. The new repository has a new master key and the cell-held password (`contain-cloud-controller-compromise` D5), so this one move also retires the platform password.
3. Each cell then switches its repository.
4. The old repository stays until the cell's newest copied snapshot is 30 days old. Then the cell hides it with its old per-cell key, and the operator's infrastructure tooling deletes that key.

## Risks / Trade-offs

- **Cost.** Hidden versions stay for 30 days, so storage grows by about 30 days of each repository's deletions. Task 1.2 measured this on the largest real cell on 2026-11-02, at the provider's published price of $6.95 per TB-month with no minimum storage duration:
  - The repository held 9.67 GB in 733 files, and it received about 188 MB of uploads a day.
  - At the ceiling, where each day's deletions equal its uploads, the lock keeps about 5.6 GB more per cell, or $0.04 a month.
  - For 1,000 cells of that size, that is at most about $39 a month on top of about $67 a month of base storage.
  - Calls add nothing, because the provider does not charge for the call classes the extender uses.
- **Scale.** The product's load target is 10,000 tenants and up to 10 million current versions. Spread targets extend about a quarter of those versions per day. With the default six-hour W, completing within half of W requires about 232 confirmed updates per second plus listing. The watch needs at least 17 cell-prefix requests per second to cover 10,000 cells in ten minutes. The first run and a large migration can need more. A complete run at rollout inventory and a clear watch establish the margin.
- **Parallel listing.** Before 2,000 cells, switch both jobs to parallel listing by cell prefix. Each run starts at the bucket root. Delimiter pages enumerate the root and `cells/`. Flat pages under each discovered prefix cover the files there. This includes root objects and prefixes outside `cells/`. Bound open prefixes and keep all listing and update calls within the extender's worker limit. The watch's shared deadline bounds its partitioned listing. A watch that cannot finish reports `BACKUP_LOCK_UNKNOWN` and keeps observed lock alerts. After a disposable bucket proves the same current version set as flat listing, measure both jobs at the fleet target. The watch must finish within ten minutes. The extender must finish within half of W, including the due updates. Switch only with the qualified custodian image digest and watcher code.
- **A mistaken backup cannot be removed early.** That is the point of compliance mode. The same rule holds a deleted tenant's backups until retention ends, and the deletion record states that date.
- **Enabling Object Lock.** Whether the provider allows Object Lock on an existing bucket does not matter, because D1 uses a new bucket.

## Open Questions

- The margin, if task 1.2 shows that 30 days of hidden versions and daily extensions cost too much.
