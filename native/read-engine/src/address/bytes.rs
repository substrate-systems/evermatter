//! Which Source keeps a file with given bytes (`duplicates.find_duplicate` as `sources_by_url._same_bytes` asks it).
//!
//! The page states the hash of its original, and the file must be at its place. No byte of the original is read: it can
//! be as large as one upload. A raw-protected Source is never named, whoever asks.

use std::os::unix::fs::MetadataExt;
use std::path::Path;

use super::{plain_path, Lookup, Source};
use crate::held::Root;
use crate::protocol::Reason;
use crate::read;

impl Lookup<'_> {
    /// The earliest Source that keeps a file with these bytes.
    pub(super) fn keeper(&self, sha256: &str) -> Result<Option<Source>, Reason> {
        // `lexstore._PAYLOAD_PATHS_SQL`.
        for path in self.candidates("SELECT path FROM pages WHERE payload_hash = ? ORDER BY mtime_ns, path", sha256)? {
            if self.silence.covers(&path) || !self.in_sources(&path)? || self.protected(&path)? {
                continue;
            }
            let Some(source) = self.source(path)? else { continue };
            // A page that holds the bytes as its own text has no file to give.
            let Some(original) = source.original.as_ref().filter(|original| original.sha256 == sha256) else { continue };
            if self.recorded(&source.path, &original.path)? {
                return Ok(Some(source));
            }
        }
        Ok(None)
    }

    /// `duplicates.original_recorded` for the original of the page at `page`. An original that is not simply there can be
    /// in shared storage, moved away or lost, and only Python can tell these apart.
    fn recorded(&self, page: &str, original: &str) -> Result<bool, Reason> {
        if !plain_path(original) || original.to_lowercase().ends_with(&self.state.relations_suffix) {
            return Err(Reason::PageUnported);
        }
        // An original outside the page's own folder is some other file.
        if folder(original) != folder(page) {
            return Ok(false);
        }
        // The store decides whether a note is there, not the file at its place.
        if original.to_lowercase().ends_with(".md") || !self.state.store_binding {
            return Err(Reason::PageUnported);
        }
        let root = Path::new(&self.reader.state.vault.root);
        // `originals.companion_paths`: the page beside the original states its hash. When that is another page, it can
        // state another one.
        let companion = format!("{original}.md");
        if companion != page && (self.reader.stored(&companion)? || read::present(&root.join(&companion))?) {
            return Err(Reason::PageUnported);
        }
        if in_place(root, original) { Ok(true) } else { Err(Reason::PageUnported) }
    }
}

fn folder(path: &str) -> &str {
    path.rsplit_once('/').map_or("", |(folder, _)| folder)
}

/// Whether the worker can open the file as the vault's own (`reserved_paths.inspect_generic_file`): no link and no other
/// mount is on the way, and the file has no second name.
fn in_place(root: &Path, path: &str) -> bool {
    // A pipe at the place of the file must not hold the engine.
    let found = Root::open(root).and_then(|root| root.file(path, libc::O_NONBLOCK)?.metadata());
    found.is_ok_and(|found| found.is_file() && found.nlink() == 1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn a_file_is_in_place_only_as_the_vaults_own() {
        let root = std::env::temp_dir().join(format!("evermatter-in-place-{}", std::process::id()));
        let shelf = root.join("Sources/Harbour Session");
        fs::create_dir_all(&shelf).unwrap();
        fs::write(shelf.join("plan.bin"), "plan").unwrap();
        fs::write(shelf.join("named twice.bin"), "plan").unwrap();
        fs::hard_link(shelf.join("named twice.bin"), shelf.join("second name.bin")).unwrap();
        std::os::unix::fs::symlink("plan.bin", shelf.join("link.bin")).unwrap();
        std::os::unix::fs::symlink("Harbour Session", root.join("Sources/Linked")).unwrap();
        assert!(in_place(&root, "Sources/Harbour Session/plan.bin"));
        for other in ["named twice.bin", "second name.bin", "link.bin", "lost.bin"] {
            assert!(!in_place(&root, &format!("Sources/Harbour Session/{other}")), "{other}");
        }
        assert!(!in_place(&root, "Sources/Linked/plan.bin"), "a linked folder");
        assert!(!in_place(&root, "Sources/Harbour Session"), "a folder");
        fs::remove_dir_all(&root).unwrap();
    }
}
