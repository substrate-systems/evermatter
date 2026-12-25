//! The socket server: one thread per client connection, one frame at a time on each.

use std::cell::Cell;
use std::collections::BTreeMap;
use std::io;
use std::os::unix::io::AsRawFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{json, Map, Value};

use crate::ask::{self, Asked, Asks, Client};
use crate::browse;
use crate::connect;
use crate::curation;
use crate::dataset;
use crate::drift;
use crate::frame::{decode_object, FrameError, Line, Next, MAX_REQUEST_BYTES};
use crate::listing::KEPT;
use crate::progress;
use crate::lists;
use crate::map;
use crate::protocol::{Op, Reason, Reply, Request, Status, Timings, PROTOCOL_VERSION};
use crate::read;
use crate::recall;
use crate::records;
use crate::resident::Resident;
use crate::review;
use crate::review_state::approvals;
use crate::save::{Saves, CONFIRM};
use crate::search;
use crate::store::{Store, Window};
use crate::suggest;

/// The engine stops its own work this long before the client's budget runs out, so its reply arrives in time.
pub const REPLY_GRACE_MS: u64 = 500;

/// Concurrent client connections. The worker's pool holds a few; more means a leak, so the engine refuses.
pub const MAX_CONNECTIONS: usize = 64;

#[derive(Default)]
struct Counters {
    served: u64,
    not_served: BTreeMap<&'static str, u64>,
    error: BTreeMap<&'static str, u64>,
    asks: Asks,
}

pub struct Engine {
    store: Arc<Store>,
    saves: Saves,
    resident: Arc<Resident>,
    counters: Mutex<Counters>,
    connections: AtomicUsize,
    memory_grant_bytes: Option<u64>,
}

impl Engine {
    pub fn new(memory_grant_bytes: Option<u64>) -> Arc<Engine> {
        let store = Arc::new(Store::new());
        Arc::new(Engine {
            resident: Resident::new(store.clone(), memory_grant_bytes),
            store,
            saves: Saves::default(),
            counters: Mutex::new(Counters::default()),
            connections: AtomicUsize::new(0),
            memory_grant_bytes,
        })
    }

    /// Accept connections until the listener fails. Each connection runs on its own thread.
    pub fn serve(self: &Arc<Engine>, listener: UnixListener) -> io::Result<()> {
        for stream in listener.incoming() {
            let stream = match stream {
                Ok(stream) => stream,
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) => return Err(error),
            };
            if !same_user(&stream) {
                continue;
            }
            let engine = self.clone();
            if engine.connections.fetch_add(1, Ordering::AcqRel) >= MAX_CONNECTIONS {
                engine.connections.fetch_sub(1, Ordering::AcqRel);
                let _ = Line::new(stream).send(&json_bytes(&engine.refuse(None, Reason::Busy)));
                continue;
            }
            std::thread::spawn(move || {
                engine.connection(&Line::new(stream));
                engine.connections.fetch_sub(1, Ordering::AcqRel);
            });
        }
        Ok(())
    }

    fn connection(&self, line: &Line) {
        let mut greeted = false;
        let session = self.saves.session();
        loop {
            let body = match line.next(MAX_REQUEST_BYTES, None) {
                Ok(Next::Frame(body)) => body,
                Ok(Next::Ended | Next::Late) | Err(FrameError::Io(_)) => return,
                Err(_) => {
                    let _ = line.send(&json_bytes(&self.refuse(None, Reason::BadFrame)));
                    return;
                }
            };
            let received = Instant::now();
            let Ok(frame) = decode_object(&body) else {
                let _ = line.send(&json_bytes(&self.refuse(None, Reason::BadFrame)));
                return;
            };
            let id = frame.get("id").and_then(Value::as_str).map(str::to_owned);
            let op = frame
                .get("op")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned();
            if !greeted && op != "hello" {
                let _ = line.send(&json_bytes(&self.refuse(id, Reason::HandshakeRequired)));
                return;
            }
            if op == ask::ANSWER || op == CONFIRM {
                // It came after its question's time. The request or the save has had its reply.
                continue;
            }
            let (answer, keep) = match op.as_str() {
                "hello" if frame.get("v").and_then(Value::as_u64) == Some(PROTOCOL_VERSION) => {
                    greeted = true;
                    (json_bytes(&self.hello(id)), true)
                }
                "hello" => (json_bytes(&self.refuse(id, Reason::VersionMismatch)), false),
                "status" => (json_bytes(&self.status(id)), true),
                "close" | "reopen" => match frame.get("epoch").and_then(Value::as_i64) {
                    Some(epoch) => (json_bytes(&self.control(id, &op, epoch)), true),
                    None => (json_bytes(&self.refuse(id, Reason::BadFrame)), false),
                },
                "grant" => (json_bytes(&session.grant(id, frame)), true),
                "save" => {
                    let whole = Cell::new(true);
                    let reply = session.save(id, frame, &self.store, received, &|question, until| {
                        let answer = confirmed(line, question, until);
                        whole.set(answer.is_ok());
                        answer.ok().flatten()
                    });
                    (json_bytes(&reply), whole.get())
                }
                // A reply goes straight to bytes: its `reply` keeps the field order the engine rendered.
                _ => match Request::parse(frame) {
                    Ok(request) => (json_bytes(&self.handle(request, received, line)), true),
                    Err(reason) => (json_bytes(&self.refuse(id, reason)), false),
                },
            };
            if line.send(&answer).is_err() || !keep {
                return;
            }
        }
    }

    fn count(&self, reply: &Reply, asked: Option<Asked>) {
        let mut counters = self
            .counters
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some(asked) = asked {
            counters.asks.add(asked);
        }
        match reply.reason {
            None => counters.served += 1,
            Some(reason) if reply.status == Status::NotServed => {
                *counters.not_served.entry(reason.as_str()).or_default() += 1
            }
            Some(reason) => *counters.error.entry(reason.as_str()).or_default() += 1,
        }
    }

    fn refuse(&self, id: Option<String>, reason: Reason) -> Value {
        let reply = Reply::refused(id, reason, None);
        self.count(&reply, None);
        serde_json::to_value(reply).unwrap_or(Value::Null)
    }

    fn store_state(&self) -> Value {
        let snapshot = self.store.snapshot();
        json!({
            "state": if snapshot.epoch.is_some() { "open" } else { "closed" },
            "epoch": snapshot.epoch,
            "active_windows": snapshot.active_windows,
            "pooled_connections": snapshot.pooled_connections,
        })
    }

    fn hello(&self, id: Option<String>) -> Value {
        json!({
            "id": id, "op": "hello", "status": "ok", "v": PROTOCOL_VERSION,
            "engine": {"version": crate::version(), "pid": std::process::id()},
            "store": self.store_state(),
            "memory_grant_bytes": self.memory_grant_bytes,
        })
    }

    fn status(&self, id: Option<String>) -> Value {
        let counters = self
            .counters
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        json!({
            "id": id, "op": "status", "status": "ok",
            "store": self.store_state(),
            "resident": self.resident.report(),
            "listing": KEPT.state(),
            "connections": self.connections.load(Ordering::Acquire),
            "saves": self.saves.status(),
            "counters": {"served": counters.served, "not_served": counters.not_served, "error": counters.error},
            "asks": counters.asks.report(),
            "memory_grant_bytes": self.memory_grant_bytes,
        })
    }

    /// `close` returns only after the save lease and every window ended and every connection closed: the ack is the
    /// proof.
    fn control(&self, id: Option<String>, op: &str, epoch: i64) -> Value {
        if op == "close" {
            self.saves.close();
            self.store.close();
        } else {
            self.store.reopen(epoch);
        }
        json!({"id": id, "op": op, "status": "ok", "epoch": epoch, "store": self.store_state()})
    }

    fn handle(&self, request: Request, received: Instant, line: &Line) -> Reply {
        let cpu_started = thread_cpu_ms();
        let window_ms = request
            .budget_ms
            .saturating_sub(request.guard_reserve_ms)
            .saturating_sub(REPLY_GRACE_MS);
        let deadline = received + Duration::from_millis(window_ms);
        let client = Client::new(line, &request, deadline);
        let mut reply = if window_ms == 0 {
            Reply::refused(Some(request.id.clone()), Reason::Deadline, None)
        } else {
            self.attempt(&request, deadline, &client, line)
        };
        // The first request of an engine finds nothing in memory, and one that began beside a commit reads an older state
        // than another already did. A second look in a window of its own answers both.
        if reply.reason == Some(Reason::Warming) && self.resident.settled(deadline) {
            reply = self.attempt(&request, deadline, &client, line);
        }
        reply.timings = Timings {
            wall_ms: received.elapsed().as_secs_f64() * 1000.0,
            cpu_ms: (thread_cpu_ms() - cpu_started).max(0.0),
        };
        if !request.rehearsal {
            self.count(&reply, client.asked());
        }
        reply
    }

    fn attempt(&self, request: &Request, deadline: Instant, client: &Client, line: &Line) -> Reply {
        let refused = |reason, revision| Reply::refused(Some(request.id.clone()), reason, revision);
        let admitted = match admit(request, deadline, &self.resident) {
            Ok(admitted) => admitted,
            Err(reason) => return refused(reason, None),
        };
        // The window drops here, before the reply is written.
        match self.store.begin(&request.store, deadline, Some(line.fd())) {
            Ok(mut window) => {
                let revision = window.commit_seq;
                run(request, &admitted, &mut window, &self.resident, client).unwrap_or_else(|reason| refused(reason, revision))
            }
            Err(reason) => refused(reason, None),
        }
    }
}

/// An operation whose decisions before any store work are taken.
enum Admitted {
    Browse(Box<browse::Admitted>),
    Map(Box<map::Admitted>),
    Connect(Box<connect::Admitted>),
    Drift(Box<drift::Admitted>),
    Lists(Box<lists::Admitted>),
    Read(Box<read::Admitted>),
    Records(Box<records::Admitted>),
    Reviews(Box<approvals::Admitted>),
    Search(search::Admitted),
    Recall(recall::Admitted),
    Progress(Box<progress::Admitted>),
    Dataset(Box<dataset::Admitted>),
    Suggest(Box<suggest::Admitted>),
    Address(Box<crate::address::Admitted>),
    Review(review::Admitted),
    Audit(Box<crate::audit::Admitted>),
    Curation(Box<curation::Admitted>),
    RegistryReads(Box<crate::registry_reads::Admitted>),
}

/// The decisions an operation takes before any store work: a request that is not the owner's, or not a
/// shape the port renders, refuses here.
fn admit(request: &Request, deadline: Instant, resident: &Arc<Resident>) -> Result<Admitted, Reason> {
    match request.op {
        Op::Browse => browse::admit(request).map(|admitted| Admitted::Browse(Box::new(admitted))),
        Op::Map => map::admit(request).map(|admitted| Admitted::Map(Box::new(admitted))),
        Op::Connect => connect::admit(request, deadline).map(|admitted| Admitted::Connect(Box::new(admitted))),
        Op::Drift => drift::admit(request).map(|admitted| Admitted::Drift(Box::new(admitted))),
        Op::Lists => lists::admit(request).map(|admitted| Admitted::Lists(Box::new(admitted))),
        Op::Read => read::admit(request, deadline).map(|admitted| Admitted::Read(Box::new(admitted))),
        Op::Records => records::admit(request).map(|admitted| Admitted::Records(Box::new(admitted))),
        Op::Reviews => approvals::admit(request, deadline).map(|admitted| Admitted::Reviews(Box::new(admitted))),
        Op::Search => search::admit(request, resident).map(Admitted::Search),
        Op::Recall => recall::admit(request).map(Admitted::Recall),
        Op::Progress => progress::admit(request).map(|admitted| Admitted::Progress(Box::new(admitted))),
        Op::Dataset => dataset::admit(request).map(|admitted| Admitted::Dataset(Box::new(admitted))),
        Op::Suggest => suggest::admit(request).map(|admitted| Admitted::Suggest(Box::new(admitted))),
        Op::Address => crate::address::admit(request).map(|admitted| Admitted::Address(Box::new(admitted))),
        Op::Review => review::admit(request, resident).map(Admitted::Review),
        Op::Audit => crate::audit::admit(request).map(|admitted| Admitted::Audit(Box::new(admitted))),
        Op::Curation => curation::admit(request).map(|admitted| Admitted::Curation(Box::new(admitted))),
        Op::RegistryReads => {
            crate::registry_reads::admit(request).map(|admitted| Admitted::RegistryReads(Box::new(admitted)))
        }
    }
}

/// Serve one admitted operation inside its window.
fn run(
    request: &Request,
    admitted: &Admitted,
    window: &mut Window,
    resident: &Arc<Resident>,
    client: &Client,
) -> Result<Reply, Reason> {
    window.check()?;
    match admitted {
        Admitted::Browse(admitted) => browse::serve(request, admitted, window),
        Admitted::Map(admitted) => map::serve(request, admitted, window),
        Admitted::Connect(admitted) => connect::serve(request, admitted, window),
        Admitted::Drift(admitted) => drift::serve(request, admitted, window),
        Admitted::Lists(admitted) => lists::serve(request, admitted, window),
        Admitted::Read(admitted) => read::serve(request, admitted, window),
        Admitted::Records(admitted) => records::serve(request, admitted, window),
        Admitted::Reviews(admitted) => approvals::serve(request, admitted, window),
        Admitted::Search(admitted) => search::serve(request, admitted, window, resident),
        Admitted::Recall(admitted) => recall::serve(request, admitted, window, resident, client),
        Admitted::Progress(admitted) => progress::serve(request, admitted, window),
        Admitted::Dataset(admitted) => dataset::serve(request, admitted, window),
        Admitted::Suggest(admitted) => suggest::serve(request, admitted, window, resident),
        Admitted::Address(admitted) => crate::address::serve(request, admitted, window),
        Admitted::Review(admitted) => review::serve(request, admitted, window, resident),
        Admitted::Audit(admitted) => crate::audit::serve(request, admitted, window, resident),
        Admitted::Curation(admitted) => curation::serve(request, admitted, window),
        Admitted::RegistryReads(admitted) => crate::registry_reads::serve(request, admitted, window),
    }
}

/// Ask the worker to confirm a save that is inside its transaction. None when no answer comes until `until`. After an
/// error the connection is of no more use.
fn confirmed(line: &Line, question: &Value, until: Instant) -> Result<Option<Map<String, Value>>, FrameError> {
    line.send(&json_bytes(question)).map_err(FrameError::Io)?;
    match line.next(MAX_REQUEST_BYTES, Some(until))? {
        Next::Frame(body) => decode_object(&body).map(Some),
        Next::Ended => Err(FrameError::Truncated),
        Next::Late => Ok(None),
    }
}

/// A frame body. Serialising the engine's own values cannot fail; `null` keeps the connection's
/// one-reply-per-frame rule if it ever did.
fn json_bytes(value: &impl Serialize) -> Vec<u8> {
    serde_json::to_vec(value).unwrap_or_else(|_| b"null".to_vec())
}

pub(crate) fn thread_cpu_ms() -> f64 {
    let mut spent = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: `spent` is a valid timespec the call writes into.
    if unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &mut spent) } != 0 {
        return 0.0;
    }
    spent.tv_sec as f64 * 1000.0 + spent.tv_nsec as f64 / 1_000_000.0
}

/// Only a peer running as this user may talk to the engine. The socket's private directory already
/// refuses others; this holds if that directory's mode is ever wrong.
#[cfg(target_os = "linux")]
fn same_user(stream: &UnixStream) -> bool {
    let mut credentials = libc::ucred {
        pid: 0,
        uid: u32::MAX,
        gid: u32::MAX,
    };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    // SAFETY: the buffer and its length describe `credentials`, which outlives the call.
    let read = unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut credentials as *mut libc::ucred).cast(),
            &mut length,
        )
    };
    // SAFETY: geteuid has no preconditions.
    read == 0 && credentials.uid == unsafe { libc::geteuid() }
}

#[cfg(not(target_os = "linux"))]
fn same_user(stream: &UnixStream) -> bool {
    let (mut uid, mut gid) = (u32::MAX, u32::MAX);
    // SAFETY: both out-pointers are valid for the call.
    let read = unsafe { libc::getpeereid(stream.as_raw_fd(), &mut uid, &mut gid) };
    // SAFETY: geteuid has no preconditions.
    read == 0 && uid == unsafe { libc::geteuid() }
}
