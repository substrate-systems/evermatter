//! The worker's grant: the right to commit to one store, for a while.
//!
//! The worker holds a control connection of its own and renews the grant on it. The lease ends at its expiry, at a
//! `close`, and when that connection ends, so a worker that dies takes the right with it.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard};

use serde::Deserialize;

#[cfg(test)]
use self::tests::clock as libc;

use super::Refusal;
use crate::protocol::StoreRef;

/// The files of the vault's mutation boundary (`mutation_lock.VaultMutationCoordinator` in Python). The core takes the
/// boundary before the store's write lock, as every Python writer does.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Boundary {
    /// Held exclusively while the core writes.
    pub lock: PathBuf,
    /// Held shared while the core waits for the boundary or for the store's write lock behind it, so that background
    /// work steps aside or rolls back.
    pub waiters: PathBuf,
    /// The record of who holds the boundary, which only its holder writes. The core clears it.
    pub holder: PathBuf,
    /// The commit generation, a counter that every boundary-held change advances.
    pub generation: PathBuf,
}

/// The `grant` frame, without its `id` and `op`. A later one replaces it, on this or another connection.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Grant {
    pub store: StoreRef,
    /// The token of the worker's own writer lease. The gate's state must carry the same one at COMMIT.
    pub fencing_token: i64,
    /// Whether the worker follows this core's commits in its own caches (`foreign_commits.begin` in Python). Without
    /// that, a commit could leave the worker with a cached decision that it changed, so the core commits nothing.
    pub follows: bool,
    /// Whether a coordinator outside this machine gives the worker its lease. Another machine can then take it while the
    /// worker still counts on it, so each save asks the worker again before its commit.
    #[serde(rename = "coordinated")]
    pub _coordinated: bool,
    /// On `CLOCK_BOOTTIME`, in nanoseconds: an absolute time, so a frame that waited in a socket grants nothing more. The
    /// clock counts while the machine sleeps, and a lease of a coordinator runs out meanwhile.
    pub expires_ns: u64,
    /// The SQLite that the worker runs. The core opens no write connection beside one with the WAL-reset bug.
    pub sqlite_version: String,
    pub boundary: Boundary,
    /// The private directory of the audit journal, outside the vault.
    pub journal: PathBuf,
}

impl Grant {
    fn absolute(&self) -> bool {
        let boundary = &self.boundary;
        [&boundary.lock, &boundary.waiters, &boundary.holder, &boundary.generation, &self.journal]
            .iter()
            .all(|path| path.is_absolute())
    }

    fn covers(&self, store: &StoreRef) -> bool {
        self.store.root == store.root
            && self.store.store_id == store.store_id
            && self.store.instance_id == store.instance_id
            && boot_ns() < self.expires_ns
    }
}

#[derive(Default)]
pub struct Leases {
    held: Mutex<Option<(u64, Arc<Grant>)>>,
}

impl Leases {
    fn lock(&self) -> MutexGuard<'_, Option<(u64, Arc<Grant>)>> {
        self.held.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Take the grant that connection `session` sent, in place of any other. One that no longer follows ends the lease.
    pub fn take(&self, session: u64, grant: Grant) -> Result<(), Refusal> {
        if !grant.absolute() {
            return Err(crate::protocol::Reason::BadFrame.into());
        }
        if !wal_reset_fixed(&grant.sqlite_version) || !wal_reset_fixed(rusqlite::version()) {
            return Err(Refusal::SqliteUnfixed);
        }
        let follows = grant.follows;
        *self.lock() = follows.then(|| (session, Arc::new(grant)));
        if follows { Ok(()) } else { Err(Refusal::NotFollowed) }
    }

    /// The grant that covers `store` now.
    pub fn covering(&self, store: &StoreRef) -> Result<Arc<Grant>, Refusal> {
        match self.lock().as_ref() {
            Some((_, grant)) if grant.covers(store) => Ok(grant.clone()),
            _ => Err(Refusal::NoLease),
        }
    }

    /// Connection `session` ended, and a grant that it sent ends with it.
    pub fn ended(&self, session: u64) {
        let mut held = self.lock();
        if held.as_ref().is_some_and(|(holder, _)| *holder == session) {
            *held = None;
        }
    }

    pub fn close(&self) {
        *self.lock() = None;
    }

    pub fn held(&self) -> bool {
        self.lock().as_ref().is_some_and(|(_, grant)| boot_ns() < grant.expires_ns)
    }
}

/// Whether this SQLite carries the fix of the WAL-reset bug (`connection.wal_reset_fixed` in Python). Without it, two
/// processes that write or checkpoint at the same instant can, rarely, damage the store.
fn wal_reset_fixed(version: &str) -> bool {
    let mut parts = version.split('.').map(|part| part.parse::<u32>());
    let (Some(Ok(major)), Some(Ok(minor)), Some(Ok(patch))) = (parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    match (major, minor) {
        (3, 44) => patch >= 6,
        (3, 50) => patch >= 7,
        _ => (major, minor, patch) >= (3, 51, 3),
    }
}

/// The time since the machine started, its sleep included (`writer_lease.boot_clock`).
pub fn boot_ns() -> u64 {
    #[cfg(target_os = "linux")]
    const CLOCK: libc::clockid_t = libc::CLOCK_BOOTTIME;
    #[cfg(not(target_os = "linux"))]
    const CLOCK: libc::clockid_t = libc::CLOCK_MONOTONIC;
    let mut now = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: `now` is a valid timespec that the call writes into.
    if unsafe { libc::clock_gettime(CLOCK, &mut now) } != 0 {
        return u64::MAX; // an unreadable clock ends every lease
    }
    now.tv_sec as u64 * 1_000_000_000 + now.tv_nsec as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;
    use std::process::Command;

    pub(super) mod clock {
        use std::cell::Cell;

        #[cfg(target_os = "linux")]
        pub use ::libc::CLOCK_BOOTTIME;
        #[cfg(not(target_os = "linux"))]
        pub use ::libc::CLOCK_MONOTONIC;
        pub use ::libc::{clockid_t, timespec};

        thread_local! {
            pub(super) static BOOT_NS: Cell<Option<u64>> = const { Cell::new(None) };
        }

        /// Freeze only this thread's boot clock so a test can hit the exact expiry without a scheduling race.
        pub unsafe fn clock_gettime(id: clockid_t, now: *mut timespec) -> ::libc::c_int {
            #[cfg(target_os = "linux")]
            let boot = CLOCK_BOOTTIME;
            #[cfg(not(target_os = "linux"))]
            let boot = CLOCK_MONOTONIC;
            if let Some(ns) = BOOT_NS.get().filter(|_| id == boot) {
                // SAFETY: the caller passes a writable timespec, just as for libc::clock_gettime.
                unsafe { now.write(timespec { tv_sec: (ns / 1_000_000_000) as _, tv_nsec: (ns % 1_000_000_000) as _ }) };
                return 0;
            }
            // SAFETY: the arguments have the same contract as the libc call.
            unsafe { ::libc::clock_gettime(id, now) }
        }
    }

    #[derive(Deserialize)]
    struct Sample {
        now_ns: u64,
        age_ns: u64,
        live: bool,
    }

    #[derive(Deserialize)]
    struct Boot {
        granted_ns: u64,
        expires_ns: u64,
        samples: Vec<Sample>,
    }

    #[derive(Deserialize)]
    struct PythonClock {
        real_ns: u64,
        boots: Vec<Boot>,
    }

    #[test]
    fn a_worker_and_core_agree_how_old_a_grant_is_on_each_boot() {
        // The worker grants in seconds and the save frame carries integer nanoseconds. Read the actual Python clock
        // once, then step both processes through exact boundaries on two simulated boots.
        let script = r#"
import json
from types import SimpleNamespace
from evermatter import read_gate

ns = 1_000_000_000
real_ns = int(read_gate.boot_clock() * ns)
boots = []
for uptime in (64, 8):
    tick = uptime * ns
    read_gate.time = SimpleNamespace(
        CLOCK_BOOTTIME=7, clock_gettime=lambda clock: tick / ns, monotonic=lambda: 0,
    )
    granted = read_gate.boot_clock()
    lease = read_gate.Lease(slots=1, expires=granted + 2, fencing_token=1)
    expires_ns = int(lease.expires * ns)
    samples = []
    for tick in (expires_ns - 1, expires_ns, expires_ns + 1):
        samples.append(dict(now_ns=tick, age_ns=round((read_gate.boot_clock() - granted) * ns), live=lease.live()))
    boots.append(dict(granted_ns=int(granted * ns), expires_ns=expires_ns, samples=samples))
print(json.dumps(dict(real_ns=real_ns, boots=boots)))
"#;
        let before = boot_ns();
        let output = Command::new("python3")
            .arg("-c")
            .arg(script)
            .env("PYTHONPATH", Path::new(env!("CARGO_MANIFEST_DIR")).join("../../src"))
            .output()
            .expect("python3 is needed to compare the worker's lease clock");
        let after = boot_ns();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
        let python: PythonClock = serde_json::from_slice(&output.stdout).unwrap();
        // Python reads the same running clock between the two core calls, with floating-point rounding in seconds.
        assert!((before.saturating_sub(1_000)..=after.saturating_add(1_000)).contains(&python.real_ns));

        let store: StoreRef = serde_json::from_value(serde_json::json!({
            "root": "/vault", "store_id": "store", "instance_id": "instance",
            "gate": {"lock": "/runtime/read.lock", "state": "/runtime/read.json"}, "files": {},
        })).unwrap();
        for boot in python.boots {
            clock::BOOT_NS.set(Some(boot.granted_ns));
            let leases = Leases::default();
            assert!(!leases.held(), "a fresh process has no grant from the previous boot");
            let runtime = Path::new("/runtime");
            let grant = Grant {
                store: store.clone(),
                fencing_token: 1,
                follows: true,
                _coordinated: false,
                expires_ns: boot.expires_ns,
                sqlite_version: rusqlite::version().to_owned(),
                boundary: Boundary {
                    lock: runtime.join("write.lock"),
                    waiters: runtime.join("waiters"),
                    holder: runtime.join("holder"),
                    generation: runtime.join("generation"),
                },
                journal: runtime.join("journal"),
            };
            leases.take(1, grant).unwrap();
            for sample in boot.samples {
                clock::BOOT_NS.set(Some(sample.now_ns));
                assert_eq!(boot_ns().checked_sub(boot.granted_ns), Some(sample.age_ns));
                assert_eq!(leases.held(), sample.live, "reported lease at {}", sample.now_ns);
                assert_eq!(
                    leases.covering(&store).map(|grant| grant.fencing_token),
                    if sample.live { Ok(1) } else { Err(Refusal::NoLease) },
                    "write grant at {}", sample.now_ns
                );
            }
        }
        clock::BOOT_NS.set(None);
    }

    /// A version that is read wrong lets a second writer beside a SQLite that can damage the store.
    #[test]
    fn a_sqlite_with_the_wal_reset_bug_is_refused_and_a_backport_is_not() {
        for fixed in ["3.51.3", "3.52.0", "4.0.0", "3.50.7", "3.44.6", "3.44.12"] {
            assert!(wal_reset_fixed(fixed), "{fixed}");
        }
        for broken in ["3.51.2", "3.50.4", "3.50.6", "3.49.9", "3.44.5", "3.45.99", "3.51", "", "3.x.9"] {
            assert!(!wal_reset_fixed(broken), "{broken}");
        }
        assert!(wal_reset_fixed(rusqlite::version()), "the engine's own SQLite");
    }
}
