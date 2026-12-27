//! Three lists for the vault's owner: a folder in whole (`manage_memory_file` with `list`), the trash (`trash-list`),
//! and the held items (`review_memory` with `held`).
//!
//! Python is the oracle (`commands.op_list_directory`, `commands.op_list_trash` and `held_operation.listing`). The path
//! rules and the walk are those of `browse`, so the frame carries `state.browse`, and `state.lists` holds the names, the
//! limits and the sentences that only these lists use (`read_engine_lists_state.lists_frame_state`).

mod folder;
mod trash;
mod waiting;

use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::browse::walk::{Rules, Tree};
use crate::browse::{self, list, Vault};
use crate::protocol::{Reason, Reply, Request};
use crate::read;
use crate::review::request::{admit_vault, served};
use crate::store::{Window, STORE_FILE};

/// The doors that these lists come in by.
const DOORS: [&str; 1] = ["mcp"];

/// The arguments of `op_manage_memory_file` that a list reads. Any other that is given is Python's to judge, a null and
/// an empty one too: it has an error for some of them.
#[derive(Debug, Deserialize)]
#[serde(tag = "operation", rename_all = "kebab-case", deny_unknown_fields)]
enum Files {
    List {
        #[serde(default)]
        path: String,
        #[serde(default)]
        recursive: bool,
        #[serde(default)]
        include_hidden: bool,
    },
    TrashList {
        date: Option<String>,
    },
}

/// The arguments of `op_review_memory` that the held list reads.
#[derive(Debug, Deserialize)]
#[serde(tag = "mode", rename_all = "kebab-case", deny_unknown_fields)]
enum Review {
    Held { limit: Option<i64> },
}

/// `state.lists` (`read_engine_lists_state.lists_frame_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    trash: trash::Names,
    held: waiting::Names,
}

enum Work {
    Folder(list::Args),
    Trash { names: trash::Names, date: Option<String> },
    Held { names: waiting::Names, most: usize },
}

pub struct Admitted {
    browse: browse::State,
    read: read::State,
    root: PathBuf,
    work: Work,
}

/// The tool is told by the argument that selects its work: `operation`, or `mode`. A call without either is Python's.
fn work(request: &Request) -> Result<Work, Reason> {
    let state = || {
        request.state.get("lists").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)
    };
    if request.args.get("mode").is_some() {
        let Review::Held { limit } = Review::deserialize(&request.args).map_err(|_| Reason::ArgsUnported)?;
        let names = state()?.held;
        let most = names.shown(limit)?;
        return Ok(Work::Held { names, most });
    }
    match Files::deserialize(&request.args).map_err(|_| Reason::ArgsUnported)? {
        Files::List { path, recursive, include_hidden } => {
            folder::args(&path, recursive, include_hidden).map(Work::Folder)
        }
        Files::TrashList { date } => Ok(Work::Trash { names: state()?.trash, date }),
    }
}

pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let browse: browse::State =
        request.state.get("browse").and_then(|sent| Deserialize::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    let work = work(request)?;
    admit_vault(&read)?;
    if browse.layout.kind != read.vault.layout || read.vault.managed_prefix.trim_end_matches('/') != browse.layout.managed() {
        return Err(Reason::VaultLayout);
    }
    if !browse.release.whole {
        return Err(Reason::NotOwner);
    }
    if browse.private_names {
        return Err(Reason::Surface);
    }
    let root = PathBuf::from(&read.vault.root);
    Ok(Admitted { browse, read, root, work })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let conn = window.read(Path::new(STORE_FILE))?;
    let release = &admitted.browse.release;
    let vault = Vault {
        state: &admitted.browse,
        conn,
        tree: Tree::open(&admitted.root, &control)?,
        collections: browse::collections(conn, &release.pending_key, &control)? || release.asks,
        rules: Rules::new(&admitted.browse, &admitted.read.vault.layer_roots)?,
    };
    let (reply, records) = match &admitted.work {
        Work::Folder(args) => list::serve(&vault, args)?,
        Work::Trash { names, date } => trash::serve(&vault, names, date.as_deref())?,
        Work::Held { names, most } => waiting::serve(&vault, names, *most)?,
    };
    // A policy or a tombstone that landed while the files were read would decide them anew.
    read::governance_inert(&admitted.read.vault)?;
    Ok(served(request, reply, records, window.commit_seq))
}
