//! The socket server: one thread per client connection, one frame at a time on each.

use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::io::{self, BufRead, BufReader};
use std::os::unix::io::{AsRawFd, RawFd};
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{json, Map, Value};

use crate::frame::{decode_object, read_frame, write_frame, FrameError, MAX_REQUEST_BYTES};
use crate::protocol::{Op, Reason, Reply, Request, Status, Timings, PROTOCOL_VERSION};
use crate::read;
use crate::records;
use crate::review::approvals;
use crate::save::Saves;
use crate::store::{Store, Window};

/// The engine stops its own work this long before the client's budget runs out, so its reply arrives in time.
pub const REPLY_GRACE_MS: u64 = 500;

/// Concurrent client connections. The worker's pool holds a few; more means a leak, so the engine refuses.
pub const MAX_CONNECTIONS: usize = 64;

#[derive(Default)]
struct Counters {
    served: u64,
    not_served: BTreeMap<&'static str, u64>,
    error: BTreeMap<&'static str, u64>,
}

pub struct Engine {
    store: Arc<Store>,
    saves: Saves,
    counters: Mutex<Counters>,
    connections: AtomicUsize,
    memory_grant_bytes: Option<u64>,
}

impl Engine {
    pub fn new(memory_grant_bytes: Option<u64>) -> Arc<Engine> {
        Arc::new(Engine {
            store: Arc::new(Store::new()),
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
                let mut stream = stream;
                let _ = engine.write(&mut stream, &engine.refuse(None, Reason::Busy));
                continue;
            }
            std::thread::spawn(move || {
                engine.connection(stream);
                engine.connections.fetch_sub(1, Ordering::AcqRel);
            });
        }
        Ok(())
    }

    fn connection(&self, stream: UnixStream) {
        let Ok(read_half) = stream.try_clone() else {
            return;
        };
        let mut reader = BufReader::new(read_half);
        let mut writer = stream;
        let mut greeted = false;
        let session = self.saves.session();
        loop {
            let body = match read_frame(&mut reader, MAX_REQUEST_BYTES) {
                Ok(Some(body)) => body,
                Ok(None) | Err(FrameError::Io(_)) => return,
                Err(_) => {
                    let _ = self.write(&mut writer, &self.refuse(None, Reason::BadFrame));
                    return;
                }
            };
            let received = Instant::now();
            let Ok(frame) = decode_object(&body) else {
                let _ = self.write(&mut writer, &self.refuse(None, Reason::BadFrame));
                return;
            };
            let id = frame.get("id").and_then(Value::as_str).map(str::to_owned);
            let op = frame
                .get("op")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned();
            if !greeted && op != "hello" {
                let _ = self.write(&mut writer, &self.refuse(id, Reason::HandshakeRequired));
                return;
            }
            if op == "confirm" {
                continue; // the answer to a question of a save that ended without it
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
                    let (reader, whole) = (RefCell::new(&mut reader), Cell::new(true));
                    let reply = session.save(id, frame, &self.store, received, &|question, until| {
                        let answer = ask(&mut reader.borrow_mut(), question, until);
                        whole.set(answer.is_ok());
                        answer.ok().flatten()
                    });
                    (json_bytes(&reply), whole.get())
                }
                // A reply goes straight to bytes: its `reply` keeps the field order the engine rendered.
                _ => match Request::parse(frame) {
                    Ok(request) => (
                        json_bytes(&self.handle(request, received, writer.as_raw_fd())),
                        true,
                    ),
                    Err(reason) => (json_bytes(&self.refuse(id, reason)), false),
                },
            };
            if write_frame(&mut writer, &answer).is_err() || !keep {
                return;
            }
        }
    }

    fn write(&self, stream: &mut UnixStream, value: &Value) -> io::Result<()> {
        let body = serde_json::to_vec(value).map_err(io::Error::other)?;
        write_frame(stream, &body)
    }

    fn count(&self, reply: &Reply) {
        let mut counters = self
            .counters
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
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
        self.count(&reply);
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
            "connections": self.connections.load(Ordering::Acquire),
            "saves": self.saves.status(),
            "counters": {"served": counters.served, "not_served": counters.not_served, "error": counters.error},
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

    fn handle(&self, request: Request, received: Instant, door: RawFd) -> Reply {
        let cpu_started = thread_cpu_ms();
        let window_ms = request
            .budget_ms
            .saturating_sub(request.guard_reserve_ms)
            .saturating_sub(REPLY_GRACE_MS);
        let deadline = received + Duration::from_millis(window_ms);
        let admitted = admit(&request, deadline);
        let mut reply = if window_ms == 0 {
            Reply::refused(Some(request.id.clone()), Reason::Deadline, None)
        } else if let Err(reason) = admitted {
            Reply::refused(Some(request.id.clone()), reason, None)
        } else {
            match self.store.begin(&request.store, deadline, Some(door)) {
                // The window drops at the end of this arm, before the reply is written.
                Ok(mut window) => {
                    let revision = window.commit_seq;
                    let admitted = admitted.ok().flatten();
                    match run(&request, admitted.as_ref(), &mut window) {
                        Ok(reply) => reply,
                        Err(reason) => Reply::refused(Some(request.id.clone()), reason, revision),
                    }
                }
                Err(reason) => Reply::refused(Some(request.id.clone()), reason, None),
            }
        };
        reply.timings = Timings {
            wall_ms: received.elapsed().as_secs_f64() * 1000.0,
            cpu_ms: (thread_cpu_ms() - cpu_started).max(0.0),
        };
        self.count(&reply);
        reply
    }
}

/// What an operation decided before any store work.
enum Admitted {
    Read(Box<read::Admitted>),
    Records(Box<records::Admitted>),
    Reviews(Box<approvals::Admitted>),
}

/// The decisions an operation takes before any store work: a read that is not the owner's, or not a
/// shape the port renders, refuses here. An unported operation has none and refuses in its window.
fn admit(request: &Request, deadline: Instant) -> Result<Option<Admitted>, Reason> {
    match request.op {
        Op::Read => read::admit(request, deadline).map(|admitted| Some(Admitted::Read(Box::new(admitted)))),
        Op::Records => records::admit(request).map(|admitted| Some(Admitted::Records(Box::new(admitted)))),
        Op::Reviews => approvals::admit(request, deadline).map(|admitted| Some(Admitted::Reviews(Box::new(admitted)))),
        Op::Recall | Op::Search => Ok(None),
    }
}

/// Serve one operation inside its window. An operation that is not ported refuses once its window is open.
fn run(request: &Request, admitted: Option<&Admitted>, window: &mut Window) -> Result<Reply, Reason> {
    window.check()?;
    match admitted {
        Some(Admitted::Read(admitted)) => read::serve(request, admitted, window),
        Some(Admitted::Records(admitted)) => records::serve(request, admitted, window),
        Some(Admitted::Reviews(admitted)) => approvals::serve(request, admitted, window),
        None => Err(Reason::NotPorted),
    }
}

/// Ask the client one question in the middle of its request. None when no answer comes until `until`. An error leaves the
/// stream inside a frame, or ended.
fn ask(
    reader: &mut BufReader<UnixStream>, question: &Value, until: Instant,
) -> Result<Option<Map<String, Value>>, FrameError> {
    write_frame(&mut reader.get_ref(), &json_bytes(question)).map_err(FrameError::Io)?;
    let left = until.saturating_duration_since(Instant::now()).max(Duration::from_millis(1));
    reader.get_ref().set_read_timeout(Some(left)).map_err(FrameError::Io)?;
    let answer = match reader.fill_buf() {
        Err(error) if matches!(error.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => Ok(None),
        _ => read_frame(reader, MAX_REQUEST_BYTES)
            .and_then(|body| body.ok_or(FrameError::Truncated))
            .and_then(|body| decode_object(&body))
            .map(Some),
    };
    reader.get_ref().set_read_timeout(None).map_err(FrameError::Io)?;
    answer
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
