//! The symbols of an export (`symbols.py`, `export._symbolise`): a link or an identity that names a selected part is
//! written as `@<part id>`, and each one that names anything else is a finding.
//!
//! A link that this module would call selected and Python would not takes a name out of the vault. So a link is
//! selected only when it is the exact path of a selected page or the id that this page alone holds.

use std::collections::BTreeMap;
use std::io::ErrorKind;

use rusqlite::Connection;
use serde::Deserialize;

use super::yaml_text::field_path;
use crate::derive::names::unquoted;
use crate::derive::text::{mask_code, wikilinks};
use crate::derive::unicode::{is_digit, is_space, strip};
use crate::derive::value::V;
use crate::held::Root;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, PageUnported};
use crate::save::Refusal;

/// The starts of each kind of reference (`context_refs.spellings`), in each scheme.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Schemes {
    memory: Vec<String>,
    vault: Vec<String>,
    source: Vec<String>,
}

/// `context_refs.parse_ref`: what follows the start of a reference, in any letter case.
fn after<'a>(value: &'a str, starts: &[String]) -> Option<&'a str> {
    let is_start = |start: &&String| value.get(..start.len()).is_some_and(|head| head.eq_ignore_ascii_case(start));
    starts.iter().find(is_start).map(|start| &value[start.len()..])
}

impl Schemes {
    /// `memory_refs.parse_memory_ref`.
    pub fn memory(&self, value: &str) -> Result<Option<String>, Refusal> {
        after(strip(value), &self.memory).map_or(Ok(None), uuid)
    }

    /// `memory_refs.has_ref_prefix`.
    fn is_memory(&self, value: &str) -> bool {
        after(strip(value), &self.memory).is_some()
    }

    /// `memory_refs._path_of_reference`.
    fn path(&self, raw: &str) -> String {
        if let Some(rest) = after(raw, &self.vault) {
            return unquoted(rest);
        }
        let Some(rest) = after(raw, &self.source) else { return raw.to_owned() };
        let path = unquoted(rest);
        if path.to_lowercase().ends_with(".md") { path } else { path + ".md" }
    }
}

/// `memory_refs.normalize_id`, which reads a UUID as `uuid.UUID` does. A text that only Python's `int` can judge goes back.
pub fn uuid(value: &str) -> Result<Option<String>, Refusal> {
    let bare = strip(value).replace("urn:", "").replace("uuid:", "");
    let digits = bare.trim_matches(['{', '}']).replace('-', "");
    if digits.chars().count() != 32 {
        return Ok(None);
    }
    if digits.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        let digits = digits.to_ascii_lowercase();
        let parts = [&digits[..8], &digits[8..12], &digits[12..16], &digits[16..20], &digits[20..]];
        return Ok(Some(parts.join("-")));
    }
    let is_of_a_number = |c: char| c.is_ascii_hexdigit() || matches!(c, '_' | '+' | 'x' | 'X') || is_space(c) || is_digit(c);
    require(!digits.chars().all(is_of_a_number), ArgsUnported)?;
    Ok(None)
}

/// `vault.split_wikilink_target`: the page of a link and its anchor.
pub fn split_target(target: &str) -> (String, String) {
    let mut target = strip(target);
    if target.len() >= 4 && target.starts_with("[[") && target.ends_with("]]") {
        target = strip(&target[2..target.len() - 2]);
    }
    let target = strip(target.split('|').next().unwrap_or_default());
    let (page, anchor) = target.split_at(target.find('#').unwrap_or(target.len()));
    (page.trim_end_matches(is_space).to_owned(), anchor.to_owned())
}

pub fn symbol_of(id: &str) -> String {
    format!("@{id}")
}

/// Where the pages of the vault are, and which of them are selected.
pub struct Places<'a> {
    pub store: &'a Connection,
    pub root: &'a Root,
    pub schemes: &'a Schemes,
    /// `kbdir.managed_join("")`.
    pub managed: &'a str,
    /// Each selected page, with its part's id and its own identity.
    pub pages: BTreeMap<String, (String, Option<String>)>,
    /// The part of each selected identity.
    pub identities: BTreeMap<String, String>,
}

impl Places<'_> {
    /// `page_names.path_spellings`.
    fn spellings(&self, raw: &str) -> Vec<String> {
        let stem = raw.strip_suffix(".md").unwrap_or(raw);
        let of = |base: &str| [format!("{base}{raw}"), format!("{base}{stem}.md")];
        let mut found: Vec<String> = Vec::new();
        for spelling in of("").into_iter().chain(of(self.managed)) {
            if !found.contains(&spelling) {
                found.push(spelling);
            }
        }
        found
    }

    /// Whether the store or the disk has a file there. What cannot be looked at goes back.
    fn holds(&self, path: &str) -> Result<bool, Refusal> {
        let stored = "SELECT EXISTS(SELECT 1 FROM store_pages WHERE path = ?)";
        if self.store.query_row(stored, [path], |row| row.get(0))? {
            return Ok(true);
        }
        match self.root.look(path) {
            Ok(found) => Ok(found.is_file()),
            Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => Ok(false),
            Err(_) => Err(back(PageUnported)),
        }
    }

    /// `export._exact_page`: the page that a path or an address names, when no other file answers to it before.
    pub fn exact(&self, page: &str) -> Result<Option<String>, Refusal> {
        for spelling in self.spellings(&self.schemes.path(strip(page))) {
            if self.holds(&spelling)? {
                return Ok(Some(spelling));
            }
        }
        Ok(None)
    }

    /// `memory_refs.owners_by_id_without_walk` for one id. A page that waits for its rows goes back.
    pub fn owners(&self, id: &str) -> Result<Vec<String>, Refusal> {
        let waits = "SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE operation = 'derive' AND (claim IS NULL \
                     OR claim = ?1 OR path IN (SELECT path FROM identities WHERE exomem_id = ?1)))";
        let waits: bool = self.store.query_row(waits, [id], |row| row.get(0))?;
        require(!waits, DerivationBehind)?;
        let mut rows =
            self.store.prepare("SELECT path FROM identities WHERE status = 'valid' AND exomem_id = ? ORDER BY path")?;
        let owners = rows.query_map([id], |row| row.get(0))?.collect::<Result<_, _>>()?;
        Ok(owners)
    }

    /// The id of the selected part that a link names.
    fn part_of(&self, page: &str) -> Result<Option<String>, Refusal> {
        if let Some(identity) = self.schemes.memory(page)? {
            if !self.identities.contains_key(&identity) {
                return Ok(None);
            }
            let owners = self.owners(&identity)?;
            let [owner] = owners.as_slice() else { return Ok(None) };
            let selected = self.pages.get(owner).filter(|(_, own)| own.as_ref() == Some(&identity));
            return Ok(selected.map(|(id, _)| id.clone()));
        }
        if self.schemes.is_memory(page) {
            return Ok(None);
        }
        let named = self.spellings(&self.schemes.path(strip(page)));
        if !named.iter().any(|spelling| self.pages.contains_key(spelling)) {
            return Ok(None);
        }
        let found = self.exact(page)?;
        // A selected page that is gone meanwhile, or another file under the same words, is Python's to judge.
        let selected = found.and_then(|path| self.pages.get(&path)).ok_or_else(|| back(PageUnported))?;
        Ok(Some(selected.0.clone()))
    }

    fn identity_of(&self, value: &str) -> Result<Option<String>, Refusal> {
        let identity = match self.schemes.memory(value)? {
            None => uuid(value)?,
            found => found,
        };
        Ok(identity.and_then(|identity| self.identities.get(&identity).cloned()))
    }

    /// `symbols.symbolise_prose`: the text with a symbol for each link to a selected part, and the line and the page of
    /// each other link.
    pub fn prose(&self, text: &str) -> Result<(String, Vec<(usize, String)>), Refusal> {
        let letters: Vec<char> = text.chars().collect();
        let (mut out, mut at, mut outside) = (String::with_capacity(text.len()), 0, Vec::new());
        let (mut line, mut counted) = (1, 0);
        // Code is spaces in the text that decides where a link and its target end.
        let masked = if text.contains("[[") { mask_code(&letters) } else { Vec::new() };
        for link in wikilinks(&masked) {
            let start = link.span.0 + 2;
            let end = start + masked[start..link.span.1 - 2].iter().take_while(|&&c| c != '|').count();
            let (page, anchor) = split_target(&link.target);
            line += letters[counted..link.span.0].iter().filter(|&&c| c == '\n').count();
            counted = link.span.0;
            match self.part_of(&page)? {
                None => outside.push((line, page)),
                Some(id) => {
                    out.extend(&letters[at..start]);
                    out.push_str(&symbol_of(&id));
                    out.push_str(&anchor);
                    at = end;
                }
            }
        }
        out.extend(&letters[at..]);
        Ok((out, outside))
    }

    /// `symbols.map_prose`: each text of a header that opens a link, with its place.
    pub fn fields(&self, value: V, place: &str, outside: &mut Vec<(String, String)>) -> Result<V, Refusal> {
        Ok(match value {
            V::Map(entries) => {
                let mut mapped = Vec::with_capacity(entries.len());
                for (key, child) in entries {
                    let here = field_path(place, key.as_str().ok_or_else(|| back(PageUnported))?);
                    mapped.push((key, self.fields(child, &here, outside)?));
                }
                V::Map(mapped)
            }
            V::Seq(items) => {
                let each = items.into_iter().enumerate();
                V::Seq(each.map(|(at, item)| self.fields(item, &format!("{place}[{at}]"), outside)).collect::<Result<_, _>>()?)
            }
            V::Str(text) if text.contains("[[") => {
                let (text, links) = self.prose(&text)?;
                outside.extend(links.into_iter().map(|(_, page)| (place.to_owned(), page)));
                V::Str(text)
            }
            other => other,
        })
    }

    /// `symbols.symbolise_manifest`: the references and the capture method of a manifest. It returns the place and the
    /// value of each one that names no selected part.
    pub fn manifest(&self, front: &mut V) -> Result<Vec<(String, String)>, Refusal> {
        let mut outside = Vec::new();
        let fields = member(front, "item_schema").and_then(|schema| member(schema, "fields"));
        for (name, spec) in entries(fields) {
            let place = format!("item_schema.fields.{name}");
            self.reference(spec, &place, &mut outside)?;
            let properties = member(spec, "items").and_then(|items| member(items, "properties"));
            for (name, spec) in entries(properties) {
                self.reference(spec, &format!("{place}.items.properties.{name}"), &mut outside)?;
            }
        }
        if let Some(V::Str(method)) = member(front, "capture").and_then(|capture| member(capture, "method")) {
            match self.part_of(&split_target(method).0)? {
                Some(id) => *method = symbol_of(&id),
                None => outside.push((METHOD.to_owned(), method.clone())),
            }
        }
        Ok(outside)
    }

    fn reference(&self, spec: &mut V, place: &str, outside: &mut Vec<(String, String)>) -> Result<(), Refusal> {
        if let Some(V::Str(named)) = member(spec, "references").and_then(|declared| member(declared, "collection")) {
            match self.identity_of(named)? {
                Some(id) => *named = symbol_of(&id),
                None => outside.push((format!("{place}.references.collection"), named.clone())),
            }
        }
        Ok(())
    }
}

/// Where a manifest names the skill that says how its rows are kept.
pub const METHOD: &str = "capture.method";

fn member<'v>(value: &'v mut V, name: &str) -> Option<&'v mut V> {
    let V::Map(entries) = value else { return None };
    entries.iter_mut().find(|(key, _)| key.as_str() == Some(name)).map(|(_, value)| value)
}

fn entries(value: Option<&mut V>) -> impl Iterator<Item = (String, &mut V)> {
    let entries = match value {
        Some(V::Map(entries)) => entries.as_mut_slice(),
        _ => &mut [],
    };
    entries.iter_mut().filter_map(|(key, value)| Some((key.as_str()?.to_owned(), value)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_id_is_read_as_python_reads_a_uuid() {
        let id = "0f8fad5b-d9cb-469f-a165-70867728950e";
        for written in [id, "0F8FAD5BD9CB469FA16570867728950E", "{0f8fad5b-d9cb-469f-a165-70867728950e}", " urn:uuid:0f8fad5b-d9cb-469f-a165-70867728950e "] {
            assert_eq!(uuid(written).unwrap().as_deref(), Some(id), "{written}");
        }
        for other in ["", "Skills/Plane/SKILL.md", "0f8fad5b-d9cb-469f-a165-70867728950", "zz8fad5b-d9cb-469f-a165-70867728950e"] {
            assert_eq!(uuid(other).unwrap(), None, "{other}");
        }
        assert!(uuid("0x8fad5b-d9cb-469f-a165-70867728950e").is_err(), "a number of Python's");
    }

    #[test]
    fn a_target_has_a_page_and_an_anchor() {
        let split = |target: &str| split_target(target);
        assert_eq!(split(" [[A b #One|c]] "), ("A b".to_owned(), "#One".to_owned()));
        assert_eq!(split("#^x"), (String::new(), "#^x".to_owned()));
        assert_eq!(split("a|b#c"), ("a".to_owned(), String::new()));
    }
}
