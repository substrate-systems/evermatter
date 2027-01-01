//! The file name that a title gives a new page (`vault.title_filename`, `vault.unique_vault_path`).

use std::collections::BTreeSet;

use rusqlite::Connection;
use serde::Deserialize;

use super::links::repr;
use super::{back, require};
use crate::derive::resolve::Names;
use crate::derive::unicode::{casefold, is_space, lower, nfc, nfkc, split_space, strip};
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;

#[derive(Deserialize)]
pub struct Naming {
    /// The characters that no file name holds on some system.
    reserved: String,
    /// The characters that a link reads as its own grammar.
    link_marks: String,
    /// The names that a system keeps for its devices.
    devices: BTreeSet<String>,
    pub(crate) max_chars: usize,
    /// How many bytes a name takes at most, with its ending.
    max_bytes: usize,
    /// The endings that make a page an overview, which other rules read.
    breadth: Vec<String>,
    /// Whether no two pages of the vault may have one name, whatever their folders.
    pub(crate) is_vault_wide: bool,
}

/// The name of a new page, and what Python tells the caller of a name that is not the title.
pub struct Named {
    pub stem: String,
    /// The same without the number, which Python asks about before it looks whether the name is held. None where `stem`
    /// has no number.
    pub plain: Option<String>,
    /// The name before the number that a held one adds, which Python's answer names as well.
    pub slug: String,
    pub warning: Option<String>,
}

const ENDING: &str = ".md";

impl Naming {
    /// The first name for `title` that no page holds, as its file name in `folder` or as its title. In a vault where a
    /// name is one page's, neither as its file name elsewhere, and then only the pages count that `holds_name` admits.
    /// It starts with `prefix`, such as `2026-03-`, which counts to the length of the name and not to `Named::slug`.
    pub fn free(
        &self,
        store: &Connection,
        names: &Names,
        folder: &str,
        prefix: &str,
        title: &str,
        holds_name: impl Fn(&str) -> Result<bool, Refusal>,
    ) -> Result<Named, Refusal> {
        // A title that nobody can read as it stands gives the call back, and Python names it by a slug.
        repr(title)?;
        let name = self.corrected(title);
        require(!name.is_empty(), ArgsUnported)?;
        let whole = format!("{prefix}{name}");
        let (planned, is_cut) = self.fitted(&whole, 1).ok_or_else(|| back(ArgsUnported))?;
        let beside = beside(store, folder)?;
        for number in 1.. {
            let (stem, _) = self.fitted(&whole, number).ok_or_else(|| back(ArgsUnported))?;
            let mut is_held = beside.contains(&casefold(&nfkc(&format!("{stem}{ENDING}"))));
            let titled = names.titled(&stem)?;
            if self.is_vault_wide {
                for path in titled.into_iter().chain(named(store, &stem)?) {
                    is_held |= holds_name(&path)?;
                }
            } else {
                is_held |= !titled.is_empty();
            }
            if !is_held {
                require(self.is_plain(&stem), ArgsUnported)?;
                let warning = self.warning(title, prefix, &name, (&planned, is_cut), &stem)?;
                let slug = planned[prefix.len()..].to_owned();
                return Ok(Named { plain: (number > 1).then_some(planned), stem, slug, warning });
            }
        }
        unreachable!("the numbers have no end")
    }

    /// Whether the name says nothing of its page.
    pub(super) fn is_plain(&self, stem: &str) -> bool {
        let name = lower(stem);
        !(self.breadth.iter().any(|ending| name.ends_with(ending.as_str()))
            || matches!(name.as_str(), "hub" | "index" | "log" | "skill")
            || name.starts_with(['_', '~'])
            || name.contains(".sync-conflict-"))
    }

    /// `sanitize_title_filename`: the title without what no file name holds, cut after a word.
    fn sanitized(&self, title: &str, most: usize) -> String {
        let is_gap = |c: char| is_space(c) || self.reserved.contains(c);
        let text = nfkc(&nfkc(title).replace(is_gap, " "));
        let mut name = split_space(&text).collect::<Vec<_>>().join(" ");
        if name.chars().count() > most {
            let head: String = name.chars().take(most + 1).collect();
            let kept = head.rfind(' ').filter(|&at| at > 0).map(|at| head[..at].to_owned());
            name = strip(&kept.unwrap_or_else(|| name.chars().take(most).collect())).to_owned();
        }
        let name = name.trim_end_matches(['.', ' ']);
        let device = lower(name.split('.').next().unwrap_or_default());
        if self.devices.contains(&device) { String::new() } else { name.to_owned() }
    }

    /// `corrected_title_name`: the same without the marks of a link and without dots at the start.
    pub(crate) fn corrected(&self, title: &str) -> String {
        let mut name = self.sanitized(title, self.max_chars);
        if name.contains(|c| self.link_marks.contains(c)) {
            name = self.sanitized(&name.replace(|c| self.link_marks.contains(c), " "), self.max_chars);
        }
        if name.starts_with('.') {
            name = self.sanitized(name.trim_start_matches(['.', ' ']), self.max_chars);
        }
        name
    }

    /// `fit_filename`: the name with its number under the cap, and whether the name was cut. None where nothing fits.
    pub(crate) fn fitted(&self, name: &str, number: usize) -> Option<(String, bool)> {
        let tail = match number {
            1 => String::new(),
            _ if self.is_vault_wide => format!(" ({number})"),
            _ => format!("-{number}"),
        };
        let most = self.max_bytes.checked_sub(tail.len() + ENDING.len())?;
        let mut shown = name;
        if name.len() > most {
            let end = (0..=most).rev().find(|&end| name.is_char_boundary(end))?;
            shown = name[..end].trim_end_matches(['.', ' ']);
        }
        (!shown.is_empty()).then(|| (format!("{shown}{tail}"), shown != name))
    }

    /// `filename_adjusted_warning`, with the planned name and whether the bytes that a name may take cut it.
    fn warning(
        &self,
        title: &str,
        prefix: &str,
        name: &str,
        (planned, is_cut): (&str, bool),
        stem: &str,
    ) -> Result<Option<String>, Refusal> {
        let given = nfc(title);
        let given = strip(&given);
        if stem.strip_prefix(prefix) == Some(given) {
            return Ok(None);
        }
        let is_cut = is_cut
            || self.sanitized(title, self.max_chars) != self.sanitized(title, usize::MAX);
        let mut reasons = Vec::new();
        if name != given {
            match given.strip_prefix(name) {
                Some(_) if is_cut => {}
                Some(rest) if rest.trim_matches(['.', ' ']).is_empty() => {
                    reasons.push("a trailing dot or space was removed")
                }
                _ => reasons.push("characters that a file name or a link cannot hold were changed"),
            }
        }
        let is_numbered = stem != planned;
        let is_whole = stem.strip_prefix(planned).is_some_and(|rest| rest.starts_with('-') || rest.starts_with(" ("));
        if is_cut || is_numbered && !is_whole {
            reasons.push("the name was shortened to fit the length limit");
        }
        if is_numbered {
            reasons.push("a number was added because another page already holds that name or title");
        }
        let (shown, reasons) = (repr(stem)?, reasons.join("; "));
        Ok(Some(format!(
            "FILENAME_ADJUSTED: the file name is {shown} ({reasons}); the title is stored as given. Link to this note \
             by that name."
        )))
    }
}

/// The pages anywhere in the vault that have this file name.
pub(crate) fn named(store: &Connection, stem: &str) -> Result<Vec<String>, Refusal> {
    let mut rows = store.prepare("SELECT path FROM store_path_keys WHERE name_key = ?")?;
    let rows = rows.query_map([casefold(&nfc(stem))], |row| row.get(0))?;
    Ok(rows.collect::<Result<_, _>>()?)
}

/// The names in `folder`, whichever way the store spells the folder, and the ones that its moved pages left, in the
/// form in which a path check reads them.
pub(crate) fn beside(store: &Connection, folder: &str) -> Result<BTreeSet<String>, Refusal> {
    let folder = casefold(&nfc(folder));
    let mut found = BTreeSet::new();
    let mut rows = store.prepare(
        "SELECT path, path_key FROM store_path_keys WHERE path_key > ?1 || '/' AND path_key < ?1 || '0'",
    )?;
    let mut rows = rows.query([&folder])?;
    let depth = folder.matches('/').count() + 1;
    while let Some(row) = rows.next()? {
        let key = row.get_ref(1)?.as_str().map_err(rusqlite::Error::from)?;
        // Of the letters outside ASCII, some have another form that a path check takes for the same.
        let name = if key.is_ascii() {
            key.split('/').nth(depth).unwrap_or_default().to_owned()
        } else {
            let path = row.get_ref(0)?.as_str().map_err(rusqlite::Error::from)?;
            casefold(&nfkc(path.split('/').nth(depth).unwrap_or_default()))
        };
        found.insert(name);
    }
    let mut left = store.prepare("SELECT prior_path FROM prior_paths")?;
    let mut left = left.query([])?;
    while let Some(row) = left.next()? {
        let path = row.get_ref(0)?.as_str().map_err(rusqlite::Error::from)?;
        if let Some((held, name)) = path.rsplit_once('/') {
            if casefold(&nfc(held)) == folder {
                let name = casefold(&nfc(name));
                found.insert(casefold(&nfkc(&format!("{}{ENDING}", name.strip_suffix(ENDING).unwrap_or(&name)))));
            }
        }
    }
    Ok(found)
}
