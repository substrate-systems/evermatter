//! `manage_memory_file` with the operation `list`: a folder in whole (`commands._list_directory_payload` with no limit).
//! `browse::list` holds the walk, the rows and the records. A folder too large for the time that is left refuses.

use crate::browse::list::Args;
use crate::browse::walk::UNSEEN;
use crate::protocol::Reason;
use crate::read::py_strip;

/// The listing of a folder that has no page.
pub fn whole(folder: String, recursive: bool, hidden: bool) -> Args {
    Args { folder, recursive, hidden, limit: None, after: None }
}

/// The folder as Python's reply names it. Python finds no folder by a path that a slash ends.
pub fn args(path: &str, recursive: bool, hidden: bool) -> Result<Args, Reason> {
    let folder = py_strip(path).replace('\\', "/").trim_start_matches('/').to_owned();
    if folder.ends_with('/') || (folder.is_empty() && !py_strip(path).is_empty()) {
        return Err(UNSEEN);
    }
    Ok(whole(folder, recursive, hidden))
}
