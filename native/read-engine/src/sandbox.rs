//! The process that compiles and runs one SELECT of a caller, and the engine's handle on it. Python's own is
//! `query_engine.sql_worker`.
//!
//! SQLite has no bound on some costs of a statement: the compile of nested common tables, one function call over a long
//! value, a sort between two checks of the clock. A process has: the engine waits for it as long as the request has
//! time and then kills it. The process is this same binary with no environment, no file but its standard streams, and
//! limits on its memory and its processor time. It never sees the store: the engine sends it the names and the columns
//! that the statement asks for, and of the rows only what the statement reads.
//!
//! The two speak JSON lines. A statement that the process does not answer is one that Python words the refusal of, so
//! the process then only ends.

use std::collections::{BTreeMap, HashSet};
use std::io::{self, BufRead, ErrorKind, Read, Write};
use std::os::fd::{AsRawFd, RawFd};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, ExitCode, Stdio};
use std::sync::{Arc, Mutex};

use rusqlite::config::DbConfig;
use rusqlite::hooks::{AuthAction, AuthContext, Authorization};
use rusqlite::types::ValueRef;
use rusqlite::{ffi, params_from_iter, Connection, Row};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::json::J;
use crate::protocol::Reason;
use crate::store::Control;

/// The argument that starts this process. No other caller has a use for it.
pub const COMMAND: &str = "run-statement";
/// What the address space of the process may hold (`sql_worker.ADDRESS_SPACE_BYTES`).
const ADDRESS_SPACE_BYTES: u64 = 1024 * 1024 * 1024;
/// What SQLite may hold in the process: the copies, and what the statement builds from them. Nothing goes to a file.
/// The process counts towards the memory of the service that the engine runs in, so this is far below its address space.
const HEAP_BYTES: u64 = 128 * 1024 * 1024;
/// The longest line that the engine reads from the process. A result is at most `governed_sql.MAX_RESULT_BYTES`.
const MAX_LINE_BYTES: usize = 4 * 1024 * 1024;
/// How often a wait for the process looks whether the request is still wanted, in milliseconds.
const LOOK_MS: i32 = 20;
/// `sql_policy.PROGRAM_COLUMNS`: EXPLAIN writes a program in eight columns, and a query plan in four.
const PROGRAM_COLUMNS: usize = 8;
/// `sql_worker._COMBINED_PLAN`: the lines of a query plan by which SQLite marks SELECTs that it combines.
const COMBINED: [&str; 4] = ["COMPOUND QUERY", "MERGE (", "SETUP", "RECURSIVE STEP"];

/// The statement and what holds for it, from `sql_policy`.
#[derive(Serialize, Deserialize)]
pub struct Start {
    pub sql: String,
    /// The functions that a statement may call, and the ones that stand for a table.
    pub functions: Vec<String>,
    pub table_functions: Vec<String>,
    /// `[category, value]` of the SQLite limits for the compile on empty tables, and for the run.
    pub discovery_limits: Vec<(i32, i32)>,
    pub run_limits: Vec<(i32, i32)>,
    pub cpu_seconds: u64,
}

#[derive(Serialize, Deserialize)]
pub enum Ask {
    /// The same table under each of `names`. A column has the type that it declares, or an empty text. No column of an
    /// `unread` table may be read: it is there because a table needs one, and the statement counts its rows.
    Table { names: Vec<String>, columns: Vec<(String, String)>, unread: bool },
    /// Rows of the last table.
    Rows(Vec<Vec<J>>),
    Run(Run),
}

/// How the rows fill the reply.
#[derive(Serialize, Deserialize)]
pub struct Run {
    /// The type of each column that the statement returns, where the compile found them.
    pub types: Vec<String>,
    /// The bytes of the reply beside the rows and their columns, and the most that all may take.
    pub beside: usize,
    pub most_bytes: usize,
    pub most_rows: usize,
}

#[derive(Serialize, Deserialize)]
pub enum Told {
    /// The compile found no table of this name.
    Missing(String),
    Compiled(Compiled),
    /// `used` are the bytes that the reply takes of `Run::most_bytes`.
    Answer { columns: J, rows: Vec<J>, has_more: bool, used: usize },
}

/// What the statement reads of its tables.
#[derive(Serialize, Deserialize)]
pub struct Compiled {
    /// `[table, column]` in the order that SQLite meets them. An empty column is a read of the rows alone.
    pub reads: Vec<(String, String)>,
    /// The name and the declared type of each column that the statement returns, when SQLite can name them.
    pub shape: Option<Vec<(String, String)>>,
    /// Whether the statement combines SELECTs, whose columns SQLite types by one of them.
    pub compound: bool,
    /// How many times the statement opens a table.
    pub opened: usize,
}

/// The engine's side: one process for one statement, killed when this goes.
pub struct Sandbox<'a> {
    process: Child,
    input: ChildStdin,
    output: ChildStdout,
    control: &'a Control,
    /// What came after the last line that was read.
    held: Vec<u8>,
}

impl Drop for Sandbox<'_> {
    fn drop(&mut self) {
        // It may have ended by itself. It starts no process of its own, so nothing outlives it.
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

impl<'a> Sandbox<'a> {
    pub fn start(start: &Start, control: &'a Control) -> Result<Sandbox<'a>, Reason> {
        let failed = |_: io::Error| Reason::Sandbox;
        // Linux names the running file here even after a release replaced it.
        let engine: PathBuf =
            if cfg!(target_os = "linux") { "/proc/self/exe".into() } else { std::env::current_exe().map_err(failed)? };
        let mut process = Command::new(engine)
            .arg(COMMAND)
            .env_clear()
            .current_dir("/")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(failed)?;
        let (Some(input), Some(output)) = (process.stdin.take(), process.stdout.take()) else {
            unreachable!("both streams are pipes");
        };
        let mut sandbox = Sandbox { process, input, output, control, held: Vec::new() };
        // A write waits in `ready` alone, where the request can end it.
        // SAFETY: the descriptor is open for as long as `input` lives, and the call only sets its flags.
        if unsafe { libc::fcntl(sandbox.input.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) } != 0 {
            return Err(Reason::Sandbox);
        }
        sandbox.send(start)?;
        Ok(sandbox)
    }

    /// Wait until the process can take a byte or has one, while the request has time.
    fn ready(&self, stream: RawFd, events: i16) -> Result<(), Reason> {
        loop {
            if let Some(reason) = self.control.stop_reason() {
                return Err(reason);
            }
            let mut looked = libc::pollfd { fd: stream, events, revents: 0 };
            // SAFETY: one local descriptor record, for a stream that this handle keeps open.
            if unsafe { libc::poll(&mut looked, 1, LOOK_MS) } > 0 {
                return Ok(());
            }
        }
    }

    pub fn send(&mut self, message: &impl Serialize) -> Result<(), Reason> {
        let mut line = serde_json::to_vec(message).map_err(|_| Reason::Sandbox)?;
        line.push(b'\n');
        let mut left = line.as_slice();
        while !left.is_empty() {
            self.ready(self.input.as_raw_fd(), libc::POLLOUT)?;
            match self.input.write(left) {
                Ok(written) => left = &left[written..],
                Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::Interrupted) => {}
                Err(_) => return Err(Reason::StatementRefused),
            }
        }
        Ok(())
    }

    /// The next line of the process. It ends without one when it refuses the statement or passes a limit.
    pub fn told(&mut self) -> Result<Told, Reason> {
        let mut part = [0u8; 16 * 1024];
        loop {
            if let Some(end) = self.held.iter().position(|byte| *byte == b'\n') {
                let line: Vec<u8> = self.held.drain(..=end).collect();
                return serde_json::from_slice(&line).map_err(|_| Reason::Sandbox);
            }
            self.ready(self.output.as_raw_fd(), libc::POLLIN)?;
            match self.output.read(&mut part) {
                Ok(0) => return Err(Reason::StatementRefused),
                Ok(read) if self.held.len() + read <= MAX_LINE_BYTES => self.held.extend_from_slice(&part[..read]),
                Err(error) if error.kind() == ErrorKind::Interrupted => {}
                _ => return Err(Reason::Sandbox),
            }
        }
    }
}

/// The process itself.
pub fn run() -> ExitCode {
    match answer(io::stdin().lock(), io::stdout().lock()) {
        Some(()) => ExitCode::SUCCESS,
        None => ExitCode::FAILURE,
    }
}

/// Keep stricter limits that the process inherits. On Linux it runs nothing without each of these.
fn confine(cpu_seconds: u64) -> Option<()> {
    // SAFETY: the process has opened nothing yet, so every descriptor but the standard streams is an inherited one.
    #[cfg(target_os = "linux")]
    if unsafe { libc::syscall(libc::SYS_close_range, 3_u32, u32::MAX, 0_u32) } != 0 {
        return None;
    }
    #[cfg(not(target_os = "linux"))]
    for descriptor in 3..1024 {
        // SAFETY: as above.
        unsafe { libc::close(descriptor) };
    }
    let limits = [
        (libc::RLIMIT_AS, ADDRESS_SPACE_BYTES),
        (libc::RLIMIT_FSIZE, 0),
        (libc::RLIMIT_CORE, 0),
        (libc::RLIMIT_CPU, cpu_seconds),
    ];
    for (resource, most) in limits {
        let mut held = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        // SAFETY: both calls read or write one local record.
        let taken = unsafe {
            libc::getrlimit(resource, &mut held) == 0 && {
                let bound = most.min(held.rlim_cur).min(held.rlim_max);
                libc::setrlimit(resource, &libc::rlimit { rlim_cur: bound, rlim_max: bound }) == 0
            }
        };
        if !taken && cfg!(target_os = "linux") {
            return None;
        }
    }
    Some(())
}

fn next<T: DeserializeOwned>(input: &mut impl BufRead) -> Option<T> {
    let mut line = String::new();
    input.read_line(&mut line).ok()?;
    serde_json::from_str(&line).ok()
}

fn tell(output: &mut impl Write, told: &Told) -> Option<()> {
    serde_json::to_writer(&mut *output, told).ok()?;
    output.write_all(b"\n").ok()?;
    output.flush().ok()
}

/// The columns of each table, by its name.
type Tables = BTreeMap<String, Vec<String>>;

fn answer(mut input: impl BufRead, mut output: impl Write) -> Option<()> {
    let start: Start = next(&mut input)?;
    confine(start.cpu_seconds)?;
    let mut conn = open()?;
    set_limits(&conn, &start.discovery_limits);
    let mut tables = Tables::new();
    loop {
        let compiled = compile(&mut conn, &start, &tables)?;
        tell(&mut output, &compiled)?;
        if matches!(compiled, Told::Compiled(_)) {
            break;
        }
        let Ask::Table { names, columns, .. } = next(&mut input)? else { return None };
        create(&conn, &names, &columns, &mut tables)?;
    }
    drop(conn);

    let mut conn = open()?;
    let (mut copied, mut unread, mut last) = (Tables::new(), HashSet::new(), Vec::new());
    let run = loop {
        match next(&mut input)? {
            Ask::Table { names, columns, unread: marks } => {
                create(&conn, &names, &columns, &mut copied)?;
                if marks {
                    for name in &names {
                        unread.extend(columns.iter().map(|(column, _)| (name.clone(), column.clone())));
                    }
                }
                let places = vec!["?"; columns.len()].join(",");
                last = names.iter().map(|name| format!("INSERT INTO {} VALUES ({places})", quote(name))).collect();
            }
            Ask::Rows(rows) => insert(&conn, &last, &rows)?,
            Ask::Run(run) => break run,
        }
    };
    tell(&mut output, &rows(&mut conn, &start, &run, &tables, copied, unread)?)
}

fn open() -> Option<Connection> {
    let conn = Connection::open_in_memory().ok()?;
    // `sql_policy.strict_names`: a double-quoted name is only ever a name.
    for config in [DbConfig::SQLITE_DBCONFIG_DQS_DML, DbConfig::SQLITE_DBCONFIG_DQS_DDL] {
        conn.set_db_config(config, false).ok()?;
    }
    let bounds = format!("PRAGMA temp_store=MEMORY; PRAGMA journal_mode=OFF; PRAGMA hard_heap_limit={HEAP_BYTES};");
    conn.execute_batch(&bounds).ok()?;
    Some(conn)
}

fn set_limits(conn: &Connection, limits: &[(i32, i32)]) {
    for (category, value) in limits {
        // SAFETY: the handle lives as long as `conn`. SQLite ignores a category that it does not know.
        unsafe { ffi::sqlite3_limit(conn.handle(), *category, *value) };
    }
}

fn quote(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}

fn create(conn: &Connection, names: &[String], columns: &[(String, String)], tables: &mut Tables) -> Option<()> {
    let declared: Vec<String> = columns.iter().map(|(name, kind)| format!("{} {kind}", quote(name))).collect();
    for name in names {
        conn.execute(&format!("CREATE TABLE {}({})", quote(name), declared.join(",")), []).ok()?;
        tables.insert(name.clone(), columns.iter().map(|(name, _)| name.clone()).collect());
    }
    Some(())
}

fn cell(value: &J) -> Option<ValueRef<'_>> {
    Some(match value {
        J::Null => ValueRef::Null,
        J::Int(value) => ValueRef::Integer(*value),
        J::Float(value) => ValueRef::Real(*value),
        J::Str(text) => ValueRef::Text(text.as_bytes()),
        _ => return None,
    })
}

/// Each table gets the same rows in the same order, so SQLite gives them the same row ids.
fn insert(conn: &Connection, into: &[String], rows: &[Vec<J>]) -> Option<()> {
    for insert in into {
        let mut statement = conn.prepare_cached(insert).ok()?;
        for row in rows {
            let cells: Vec<_> = row.iter().map(cell).collect::<Option<_>>()?;
            statement.execute(params_from_iter(cells)).ok()?;
        }
    }
    Some(())
}

/// What the authorizer saw of a compile.
#[derive(Default)]
struct Seen {
    selects: bool,
    reads: Vec<(String, String)>,
}

/// `sql_policy.authorizer`: SELECT, reads of `tables`, the functions of the list, and common tables with their
/// recursion. It denies every other action.
fn authorize(
    conn: &mut Connection, start: &Start, tables: &Tables, unread: &HashSet<(String, String)>, seen: &Arc<Mutex<Seen>>,
) -> Option<()> {
    // A read of rows alone names no database when it reads a common table, and also when it reads a module of SQLite.
    let modules: HashSet<String> = all(conn, "PRAGMA module_list", |row| row.get(0)).ok()?;
    let tables: HashSet<String> = tables.keys().cloned().collect();
    let functions: HashSet<String> = start.functions.iter().cloned().collect();
    let (table_functions, unread, seen) = (start.table_functions.clone(), unread.clone(), Arc::clone(seen));
    let decide = move |context: AuthContext<'_>| {
        let mut seen = seen.lock().expect("one thread compiles");
        let allowed = match context.action {
            AuthAction::Select => {
                seen.selects = true;
                true
            }
            AuthAction::Read { table_name, column_name } if tables.contains(table_name) => {
                let read = (table_name.to_owned(), column_name.to_owned());
                let allowed = !unread.contains(&read);
                if allowed {
                    seen.reads.push(read);
                }
                allowed
            }
            AuthAction::Read { table_name, .. } if table_functions.iter().any(|name| name == table_name) => true,
            AuthAction::Read { table_name, column_name: "" } if context.database_name.is_none() => {
                let name = table_name.to_lowercase();
                !name.is_empty()
                    && !name.starts_with("sqlite_")
                    && !name.starts_with("pragma_")
                    && !modules.contains(&name)
            }
            AuthAction::Function { function_name } => functions.contains(&function_name.to_ascii_lowercase()),
            AuthAction::Recursive => true,
            _ => false,
        };
        if allowed { Authorization::Allow } else { Authorization::Deny }
    };
    conn.authorizer(Some(decide)).ok()
}

/// Every row that a query finds, each as `read` gives it.
fn all<T, C: FromIterator<T>>(
    conn: &Connection, sql: &str, read: impl FnMut(&Row) -> rusqlite::Result<T>,
) -> rusqlite::Result<C> {
    let mut statement = conn.prepare(sql)?;
    let rows = statement.query_map([], read)?;
    rows.collect()
}

/// One instruction of a program: its name and its first three operands.
type Step = (String, i64, i64, i64);

/// The program of the statement, or none for a text that is no statement of its own.
fn program(conn: &Connection, sql: &str) -> rusqlite::Result<Option<Vec<Step>>> {
    let mut statement = conn.prepare(&format!("EXPLAIN {sql}"))?;
    if statement.column_count() != PROGRAM_COLUMNS {
        return Ok(None);
    }
    let steps = statement.query_map([], |row| Ok((row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?)))?;
    steps.collect::<rusqlite::Result<_>>().map(Some)
}

/// `sql_policy.program_reads`: every table that the program opens and every column that it takes from one, and how many
/// times it opens a table. The authorizer misses some reads, such as the shared columns of a NATURAL JOIN.
fn program_reads(conn: &Connection, program: &[Step], tables: &Tables) -> Option<(Vec<(String, String)>, usize)> {
    let sql = "SELECT rootpage,name FROM sqlite_schema WHERE type='table'";
    let roots: BTreeMap<i64, String> = all(conn, sql, |row| Ok((row.get(0)?, row.get(1)?))).ok()?;
    let opened: Vec<(i64, &String)> = program
        .iter()
        .filter(|(code, _, _, database)| code == "OpenRead" && *database == 0)
        .filter_map(|(_, cursor, root, _)| Some((*cursor, roots.get(root).filter(|name| tables.contains_key(*name))?)))
        .collect();
    let mut reads: Vec<(String, String)> = opened.iter().map(|(_, table)| ((*table).clone(), String::new())).collect();
    for (_, cursor, column, _) in program.iter().filter(|(code, ..)| code == "Column") {
        for (_, table) in opened.iter().filter(|(open, _)| open == cursor) {
            if let Some(name) = usize::try_from(*column).ok().and_then(|at| tables[*table].get(at)) {
                reads.push(((*table).clone(), name.clone()));
            }
        }
    }
    Some((reads, opened.len()))
}

/// Compile the statement on the empty tables and learn what it reads, or which table is missing.
fn compile(conn: &mut Connection, start: &Start, tables: &Tables) -> Option<Told> {
    const NO_SUCH_TABLE: &str = "no such table: ";
    let seen = Arc::new(Mutex::new(Seen::default()));
    authorize(conn, start, tables, &HashSet::new(), &seen)?;
    let compiled = program(conn, &start.sql);
    conn.authorizer(None::<fn(AuthContext<'_>) -> Authorization>).ok()?;
    let program = match compiled {
        Ok(program) => program?,
        Err(
            rusqlite::Error::SqlInputError { msg: message, .. } | rusqlite::Error::SqliteFailure(_, Some(message)),
        ) => return Some(Told::Missing(message.strip_prefix(NO_SUCH_TABLE)?.to_owned())),
        Err(_) => return None,
    };
    let Seen { selects, mut reads } = std::mem::take(&mut *seen.lock().expect("one thread compiles"));
    if !selects {
        return None;
    }
    let (found, opened) = program_reads(conn, &program, tables)?;
    reads.extend(found);
    let mut known = HashSet::new();
    reads.retain(|read| known.insert(read.clone()));
    let (compound, shape) = (compound(conn, &start.sql), shape(conn, &start.sql));
    Some(Told::Compiled(Compiled { reads, shape, compound, opened }))
}

/// `sql_worker._shape`
fn shape(conn: &Connection, sql: &str) -> Option<Vec<(String, String)>> {
    conn.execute(&format!("CREATE TEMP VIEW \"__shape\" AS {sql}"), []).ok()?;
    all(conn, "PRAGMA temp.table_info(\"__shape\")", |row| Ok((row.get(1)?, row.get(2)?))).ok()
}

/// `sql_worker._compound`: a plan that SQLite cannot show proves no column's unit.
fn compound(conn: &Connection, sql: &str) -> bool {
    let plan: rusqlite::Result<Vec<String>> = all(conn, &format!("EXPLAIN QUERY PLAN {sql}"), |row| row.get(3));
    plan.map_or(true, |lines| lines.iter().any(|line| COMBINED.iter().any(|start| line.starts_with(start))))
}

/// Run the statement on the copies (`sql_worker._Run`).
fn rows(
    conn: &mut Connection, start: &Start, run: &Run, tables: &Tables, mut copied: Tables,
    unread: HashSet<(String, String)>,
) -> Option<Told> {
    let mut compiled = program(conn, &start.sql);
    if compiled.is_err() {
        // The statement names a table that it never reads, such as one in a common table that it does not use. That one
        // stays empty.
        for (name, columns) in tables {
            if !copied.contains_key(name) {
                let columns: Vec<_> = columns.iter().map(|column| (column.clone(), String::new())).collect();
                create(conn, std::slice::from_ref(name), &columns, &mut copied)?;
            }
        }
        compiled = program(conn, &start.sql);
    }
    let (reads, _) = program_reads(conn, &compiled.ok()??, &copied)?;
    if reads.iter().any(|read| unread.contains(read)) {
        return None;
    }
    conn.execute_batch("PRAGMA query_only=ON").ok()?;
    set_limits(conn, &start.run_limits);
    authorize(conn, start, tables, &unread, &Arc::default())?;

    let mut statement = conn.prepare(&start.sql).ok()?;
    let names: Vec<String> = statement.column_names().map(str::to_owned).collect();
    let typed = run.types.len() == names.len();
    let columns = names.iter().enumerate().map(|(at, name)| {
        J::obj([("name", J::str(name)), ("type", J::str(if typed { run.types[at].as_str() } else { "expression" }))])
    });
    let columns = J::Arr(columns.collect());
    let empty = J::obj([
        ("columns", columns.clone()), ("rows", J::Arr(Vec::new())), ("returned", J::Int(0)), ("has_more", J::Bool(false)),
    ]);
    let (mut used, mut shown, mut has_more) = (empty.spaced_bytes() + run.beside, Vec::new(), false);
    let mut found = statement.query([]).ok()?;
    while let Some(row) = found.next().ok()? {
        if shown.len() == run.most_rows {
            has_more = true;
            break;
        }
        let value = |at| match row.get_ref(at).ok()? {
            ValueRef::Null => Some(J::Null),
            ValueRef::Integer(value) => Some(J::Int(value)),
            ValueRef::Real(value) => value.is_finite().then_some(J::Float(value)),
            ValueRef::Text(text) => std::str::from_utf8(text).ok().map(J::str),
            ValueRef::Blob(_) => None,
        };
        let values = J::Arr((0..names.len()).map(value).collect::<Option<_>>()?);
        let size = values.spaced_bytes() + 2;
        if used + size > run.most_bytes {
            if shown.is_empty() {
                return None;
            }
            has_more = true;
            break;
        }
        used += size;
        shown.push(values);
    }
    Some(Told::Answer { columns, rows: shown, has_more, used })
}
