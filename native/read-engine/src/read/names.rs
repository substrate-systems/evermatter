//! Bare names that can also spell a path (`page_names.resolve_page`).

use std::path::Path;

use super::{name_of, present, py_strip, served_path, skill, spellings, Name, Reader, Reason, State};

/// Python strips a name before looking it up. Keep the original spelling for a refusal.
pub(super) fn lookup(page: &str, state: &State) -> Result<Name, Reason> {
    let raw = py_strip(page);
    if raw != page && !raw.contains('/') {
        if let name @ Name::Bare(_) = name_of(raw, state)? {
            return Ok(name);
        }
    }
    name_of(page, state)
}

impl Reader<'_> {
    /// A file directly under the managed root wins even over another page's title.
    /// Check the store and disk together so a loose file at an earlier spelling still wins.
    pub(super) fn bare_file(&self, raw: &str) -> Result<Option<String>, Reason> {
        let root = Path::new(&self.state.vault.root);
        for path in spellings(raw, self.state) {
            if self.stored(&path)? {
                // `get_page.missing_path_for` adds .md only where there is no other extension.
                if (raw.ends_with(".md") || !raw.contains('.'))
                    && path.ends_with(".md") && served_path(&path, self.state) && !skill::is_file(&path)
                {
                    return Ok(Some(path));
                }
                return Err(Reason::NameUnresolved);
            }
            let file = root.join(path);
            if !file.is_dir() && present(&file)? {
                return Err(Reason::NameUnresolved);
            }
        }
        Ok(None)
    }

    /// The lineage lookup drops .md before looking for a title, so a prior stem can
    /// take precedence over a title that includes the extension.
    pub(super) fn no_prior_stem(&self, stem: &str) -> Result<bool, Reason> {
        if self.conn.query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)", [], |r| r.get(0))
            .map_err(self.fail(Reason::StoreError))?
        {
            return Ok(false);
        }
        Ok(!self.has_table("prior_paths")?
            || self.paths("SELECT path FROM prior_paths WHERE prior_stem = ?", stem)?.is_empty())
    }
}
