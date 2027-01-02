//! `evermatter-read`: the read engine process. The service manager starts it beside the worker and
//! the worker talks to it over a Unix domain socket (`evermatter.read_engine_client`).

#[cfg(not(unix))]
compile_error!("the read engine serves over a Unix domain socket; Windows has no engine yet");

mod ask;
mod backlinks;
mod calendar;
mod cells;
mod citations;
mod classes;
mod derive;
mod edge;
mod encoder;
mod engine;
mod evidence;
mod filters;
mod fold;
mod frame;
mod held;
mod journal;
mod json;
#[cfg(test)]
mod letters;
mod links;
mod list;
mod listing;
mod loose;
mod model;
mod moves;
mod note;
mod operand;
mod packs;
mod page;
mod pointer;
mod protocol;
mod prove;
mod read;
mod read_parts;
mod recall;
mod record;
mod records;
mod resident;
mod review;
mod rows;
mod save;
mod schema;
mod search;
mod settings;
mod sha256;
mod shown;
mod silence;
mod skill;
mod skill_files;
mod source;
mod store;
mod stored_links;
mod units;
mod yaml;

use std::io::Read;
use std::os::unix::fs::FileTypeExt;
use std::os::unix::net::UnixListener;
use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str = "usage: evermatter-read --socket PATH [--memory-grant-bytes N] [--watch-stdin]
       evermatter-read prove-operands COPY_OF_A_STORE_FILE
       evermatter-read prove-search-text PYTHON_VECTORS
       evermatter-read derive --store PATH --inputs PATH [--refused-at-most N] [--show]";

/// The release version. Only `pyproject.toml` carries it, so a release changes neither `Cargo.toml` nor `Cargo.lock`.
fn version() -> &'static str {
    include_str!("../pyproject.toml")
        .lines()
        .find_map(|line| line.strip_prefix("version = \"")?.split('"').next())
        .expect("pyproject.toml has a version line")
}

struct Options {
    socket: PathBuf,
    memory_grant_bytes: Option<u64>,
    watch_stdin: bool,
}

fn options() -> Result<Options, String> {
    let mut arguments = std::env::args_os().skip(1);
    let (mut socket, mut memory_grant_bytes, mut watch_stdin) = (None, None, false);
    while let Some(argument) = arguments.next() {
        match argument.to_str() {
            Some("--socket") => socket = arguments.next().map(PathBuf::from),
            Some("--memory-grant-bytes") => {
                let value = arguments
                    .next()
                    .and_then(|value| value.to_str().and_then(|text| text.parse().ok()));
                memory_grant_bytes =
                    Some(value.ok_or("--memory-grant-bytes takes a whole number of bytes")?);
            }
            Some("--watch-stdin") => watch_stdin = true,
            Some("--version") => {
                println!("evermatter-read {}", version());
                std::process::exit(0);
            }
            _ => return Err(format!("unknown argument {argument:?}")),
        }
    }
    let socket = socket.ok_or("--socket is required")?;
    if !socket.is_absolute() {
        return Err("--socket must be an absolute path".into());
    }
    Ok(Options {
        socket,
        memory_grant_bytes,
        watch_stdin,
    })
}

fn bind(path: &PathBuf) -> std::io::Result<UnixListener> {
    // A socket left by an engine that died is replaced; any other file at the path is not ours to remove.
    if let Ok(metadata) = std::fs::symlink_metadata(path) {
        if metadata.file_type().is_socket() {
            std::fs::remove_file(path)?;
        }
    }
    // SAFETY: umask has no preconditions. The socket is created owner-only; the old mask is restored.
    let previous = unsafe { libc::umask(0o077) };
    let listener = UnixListener::bind(path);
    // SAFETY: umask has no preconditions.
    unsafe { libc::umask(previous) };
    listener
}

fn main() -> ExitCode {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    if let [command, file] = arguments.as_slice() {
        let proof = match command.to_str() {
            Some("prove-operands") => Some(prove::run(file.as_ref())),
            Some("prove-search-text") => Some(search::prove_text(file.as_ref())),
            _ => None,
        };
        if let Some(proof) = proof {
            return match proof {
                Ok(true) => ExitCode::SUCCESS,
                Ok(false) => ExitCode::from(1),
                Err(message) => {
                    eprintln!("evermatter-read: {message}");
                    ExitCode::from(2)
                }
            };
        }
    }
    // Only this command takes text arguments; a path of the others may hold any bytes.
    if arguments.first().is_some_and(|name| name == "derive") {
        let rest: Result<Vec<String>, _> = arguments[1..].iter().map(|word| word.clone().into_string()).collect();
        let Ok(rest) = rest else {
            eprintln!("evermatter-read: derive takes arguments in UTF-8\n{USAGE}");
            return ExitCode::from(2);
        };
        return match derive::compare::run(&rest) {
            Ok(true) => ExitCode::SUCCESS,
            Ok(false) => ExitCode::from(1),
            Err(message) => {
                eprintln!("evermatter-read: {message}\n{USAGE}");
                ExitCode::from(2)
            }
        };
    }
    let options = match options() {
        Ok(options) => options,
        Err(message) => {
            eprintln!("evermatter-read: {message}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    let listener = match bind(&options.socket) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!(
                "evermatter-read: cannot listen on {}: {error}",
                options.socket.display()
            );
            return ExitCode::from(1);
        }
    };
    if options.watch_stdin {
        // The supervisor holds our stdin open. Its end, even by SIGKILL, ends the engine, so no engine
        // outlives the service manager that owns it.
        let socket = options.socket.clone();
        std::thread::spawn(move || {
            let mut sink = [0u8; 64];
            while matches!(std::io::stdin().read(&mut sink), Ok(read) if read > 0) {}
            let _ = std::fs::remove_file(&socket);
            std::process::exit(0);
        });
    }
    let engine = engine::Engine::new(options.memory_grant_bytes);
    match engine.serve(listener) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("evermatter-read: the listener failed: {error}");
            ExitCode::from(1)
        }
    }
}
