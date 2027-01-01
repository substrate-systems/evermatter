//! The scopes of a page, as `scope_sets` stores them: the policy's selectors over the facts that admission keeps.

use std::collections::BTreeSet;

use serde::Deserialize;

use super::inputs::Layout;
use super::land::Catalogue;
use super::page::Page;
use super::pyjson::{dumps, COMPACT_SORTED};
use super::resolve::name_key;
use super::rows::Row;
use super::rows_page::Subject;
use super::unicode::{casefold, nfkc};
use super::Derived;
use crate::json::J;
use crate::sha256::hex_digest;

/// The policy, with everything about scopes that a page's facts do not carry.
#[derive(Deserialize)]
pub struct Policy {
    /// `scope_sets.Basis.epoch`.
    epoch: String,
    /// `layout.former_folder`. Inputs without it are refused: no row may say that such a page has its scopes.
    former_folder: String,
    pub(crate) scopes: Vec<Scope>,
    /// The scopes that a binding gives by path, in the order that Python asks them; None without a binding.
    bindings: Option<Vec<Binding>>,
    /// The registry files and folders that leave a page without the scope for the rest.
    public_files: BTreeSet<String>,
    public_folders: BTreeSet<String>,
}

#[derive(Deserialize)]
pub(crate) struct Scope {
    id: String,
    /// Whether the scope takes what no other scope selects.
    residual: bool,
    /// The sensitivity classes that a class scope selects; such a scope has no other selector.
    sensitivity: BTreeSet<String>,
    includes: Selectors,
    excludes: Selectors,
}

/// A scope's selector values, each in the form that Python compares.
#[derive(Deserialize)]
struct Selectors {
    /// Where the path values point now.
    places: Places,
    /// `layout.other_places`: the places that the reading of now leaves out. Empty for a scope that serves a view.
    other_places: Places,
    refs: BTreeSet<String>,
    /// Whether a value is a reference to a page by its identity.
    by_identity: bool,
    projects: BTreeSet<String>,
    tags: BTreeSet<String>,
    types: BTreeSet<String>,
    classes: BTreeSet<String>,
}

/// Path values, each in the form that Python compares.
#[derive(Deserialize)]
struct Places {
    paths: Vec<String>,
    /// The paths that a reference value names.
    named: BTreeSet<String>,
}

#[derive(Deserialize)]
struct Binding {
    scope: Option<String>,
    namespace: String,
    folders: BTreeSet<String>,
    files: BTreeSet<String>,
}

/// What a binding of the registries says of a path.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Bound<'p> {
    /// No binding names it.
    Free,
    /// It belongs to the instance that everyone reads.
    Public,
    Scope(&'p str),
    /// A binding names a scope that the policy lacks, so Python cannot place any page.
    Broken,
}

/// What a frame takes from the page of its video, as the bytes of that page give it.
pub struct Inherited {
    pub path: String,
    /// None for a page that the store does not hold.
    pub source_hash: Option<String>,
    /// None where Python cannot place the page.
    pub scopes: Option<BTreeSet<String>>,
}

/// The row and the set of a page whose own facts decide its scopes, with those of its video for a frame.
pub fn rows(page: &Page, subject: &Subject, video: Option<Inherited>, catalogue: &Catalogue) -> Derived<Vec<Row>> {
    let policy = &page.inputs.policy;
    let mut generation = None;
    let mut classes = BTreeSet::new();
    if policy.selects_a_class() {
        let (held, at) = catalogue.classes(page.path, &page.source_hash)?;
        (classes, generation) = (held, Some(at));
    }
    let mut set = policy.scopes_of(page.path, subject, &classes, &page.inputs.layout);
    // Python places a frame by its video.
    if video.is_none() && policy.is_at_former_place(page.path) {
        set = None;
    }
    if let Some(video) = &video {
        let more = video.scopes.as_ref();
        set = set.zip(more).map(|(own, more)| own.into_iter().chain(more.iter().map(String::as_str)).collect());
    }
    let state = if set.is_some() { "resolved" } else { "unresolved" };
    let mut rows = Vec::new();
    let mut id = None;
    if let Some(set) = set {
        let text = dumps(&J::Arr(set.into_iter().map(J::str).collect()), COMPACT_SORTED);
        let digest = hex_digest(text.as_bytes());
        rows.push(Row::new("scope_set", [("scope_set_id", digest.as_str().into()), ("scope_ids", text.into())]));
        id = Some(digest);
    }
    rows.push(Row::new(
        "page_scope_set",
        [
            ("path", page.path.into()),
            ("sha256", page.source_hash.as_str().into()),
            ("epoch", policy.epoch.as_str().into()),
            ("state", state.into()),
            ("scope_set_id", id.into()),
            ("inherit_path", video.as_ref().map(|video| video.path.clone()).into()),
            ("inherit_sha256", video.as_ref().and_then(|video| video.source_hash.clone()).into()),
            ("sensitivity_generation", generation.into()),
        ],
    ));
    Ok(rows)
}

impl Policy {
    /// Whether a scope takes the pages of a sensitivity class.
    pub fn selects_a_class(&self) -> bool {
        self.scopes.iter().any(|scope| !scope.sensitivity.is_empty())
    }

    /// The scopes that a page passes on. A class reaches a frame through its own claim on the video instead.
    pub fn without_classes(&self, path: &str, subject: &Subject, layout: &Layout) -> Option<BTreeSet<String>> {
        let scopes = self.scopes_of(path, subject, &BTreeSet::new(), layout)?;
        Some(scopes.into_iter().map(str::to_owned).collect())
    }

    /// `membership.evaluate_subject`: None where Python cannot place the page.
    fn scopes_of<'p>(
        &'p self,
        path: &str,
        subject: &Subject,
        classes: &BTreeSet<String>,
        layout: &Layout,
    ) -> Option<BTreeSet<&'p str>> {
        if self.scopes.is_empty() {
            return Some(BTreeSet::new());
        }
        if self.is_at_former_place(path) {
            return None;
        }
        let bound = self.bound(path);
        let by_identity = |scope: &Scope| scope.includes.by_identity || scope.excludes.by_identity;
        if bound == Bound::Broken || (!subject.is_identity_valid && self.scopes.iter().any(by_identity)) {
            return None;
        }
        let below = below_managed_folder(path, layout);
        let mut held = BTreeSet::new();
        // A class scope only restricts, so the page still takes the scope for the rest.
        let mut is_placed = bound != Bound::Free;
        for scope in &self.scopes {
            if !scope.sensitivity.is_empty() {
                if classes.contains(UNKNOWN_CLASS) {
                    return None;
                }
                if !scope.sensitivity.is_disjoint(classes) {
                    held.insert(scope.id.as_str());
                }
            } else if scope.includes.select(path, &below, subject) && !scope.excludes.select(path, &below, subject) {
                held.insert(scope.id.as_str());
                is_placed = true;
            }
        }
        if let Bound::Scope(id) = bound {
            held.insert(id);
        }
        if !is_placed && !self.is_public(path) {
            held.extend(self.scopes.iter().filter(|scope| scope.residual).map(|scope| scope.id.as_str()));
        }
        // `membership._other_place_scopes`: more scopes on a set that is complete, so the scope for the rest stays.
        let is_held_elsewhere = |scope: &&Scope| {
            scope.includes.other_places.hold(path, &below)
                && !scope.excludes.other_places.hold(path, &below)
                && !scope.excludes.select(path, &below, subject)
        };
        held.extend(self.scopes.iter().filter(is_held_elsewhere).map(|scope| scope.id.as_str()));
        Some(held)
    }

    /// `layout.at_former_place`: the page lies in the folder that the vault was moved out of.
    fn is_at_former_place(&self, path: &str) -> bool {
        let path = path.replace('\\', "/");
        let first = path.trim_matches('/').split('/').next().unwrap_or_default();
        !self.former_folder.is_empty() && name_key(first) == self.former_folder
    }

    /// `instances.scopes_from_storage`.
    fn bound(&self, path: &str) -> Bound<'_> {
        let key = portable(path);
        for binding in self.bindings.iter().flatten() {
            let scope = match &binding.scope {
                Some(id) => self.scopes.iter().find(|scope| scope.id == *id).map_or(Bound::Broken, |scope| Bound::Scope(&scope.id)),
                None => Bound::Public,
            };
            let is_named = path == binding.namespace || binding.files.contains(&key) || is_within(&key, &binding.folders);
            if is_named || scope == Bound::Broken {
                return scope;
            }
        }
        Bound::Free
    }

    /// `instances.public_storage`.
    fn is_public(&self, path: &str) -> bool {
        let key = portable(path);
        self.public_files.contains(&key) || is_within(&key, &self.public_folders)
    }
}

/// `sensitivity_classes.UNKNOWN`: the mark of an item whose classes cannot be read.
pub const UNKNOWN_CLASS: &str = "?unknown";

impl Selectors {
    fn select(&self, path: &str, below: &str, subject: &Subject) -> bool {
        let any = |values: &BTreeSet<String>, held: &[String]| held.iter().any(|value| values.contains(value));
        self.places.hold(path, below)
            || any(&self.refs, &subject.refs)
            || any(&self.projects, &subject.projects)
            || any(&self.tags, &subject.tags)
            || any(&self.types, &subject.types)
            || any(&self.classes, &subject.classes)
    }
}

impl Places {
    fn hold(&self, path: &str, below: &str) -> bool {
        let is_selected = self.paths.iter().any(|pattern| matches(pattern, path) || matches(pattern, below));
        is_selected || self.named.contains(path) || self.named.contains(below)
    }
}

/// `membership._relative_to_kb`.
fn below_managed_folder(path: &str, layout: &Layout) -> String {
    let path = path.replace('\\', "/");
    let path = path.trim_matches('/');
    let folder = layout.join("");
    let folder = folder.trim_end_matches('/');
    let (head, rest) = path.split_once('/').unwrap_or((path, ""));
    if !folder.is_empty() && casefold(head) == casefold(folder) { rest } else { path }.to_owned()
}

/// `structured_collections._portable_path_key`.
fn portable(path: &str) -> String {
    path.split('/').map(|part| casefold(&nfkc(part))).collect::<Vec<_>>().join("/")
}

fn is_within(key: &str, folders: &BTreeSet<String>) -> bool {
    folders.iter().any(|folder| key.strip_prefix(folder.as_str()).is_some_and(|rest| rest.is_empty() || rest.starts_with('/')))
}

/// `fnmatch.fnmatchcase`.
fn matches(pattern: &str, name: &str) -> bool {
    let pattern: Vec<char> = pattern.chars().collect();
    let name: Vec<char> = name.chars().collect();
    // The last star seen, and how much of the name it takes.
    let mut star: Option<(usize, usize)> = None;
    let (mut p, mut n) = (0, 0);
    loop {
        if pattern.get(p) == Some(&'*') {
            star = Some((p + 1, n));
            p += 1;
            continue;
        }
        if n == name.len() {
            if p == pattern.len() {
                return true;
            }
        } else if let Some(next) = matches_one(&pattern, p, name[n]) {
            (p, n) = (next, n + 1);
            continue;
        }
        match star {
            Some((after, taken)) if taken < name.len() => {
                star = Some((after, taken + 1));
                (p, n) = (after, taken + 1);
            }
            _ => return false,
        }
    }
}

/// Where the pattern goes on after `c`, or None when its next part does not take `c`.
fn matches_one(pattern: &[char], at: usize, c: char) -> Option<usize> {
    match *pattern.get(at)? {
        '?' => Some(at + 1),
        '[' => {
            let is_negated = pattern.get(at + 1) == Some(&'!');
            let first = at + 1 + usize::from(is_negated);
            // A bracket that opens a set is its first member; one without an end is itself.
            let Some(end) = (first + 1..pattern.len()).find(|&end| pattern[end] == ']') else {
                return (c == '[').then_some(at + 1);
            };
            let (set, mut i, mut is_member) = (&pattern[first..end], 0, false);
            while i < set.len() {
                if set.get(i + 1) == Some(&'-') && i + 2 < set.len() {
                    is_member |= (set[i]..=set[i + 2]).contains(&c);
                    i += 3;
                } else {
                    is_member |= set[i] == c;
                    i += 1;
                }
            }
            (is_member != is_negated).then_some(end + 1)
        }
        literal => (literal == c).then_some(at + 1),
    }
}

#[cfg(test)]
mod tests {
    use super::{matches, Policy};

    fn moved_out_of(former: &str) -> Policy {
        let text = format!(
            r#"{{"epoch":"e","former_folder":"{former}","scopes":[],"bindings":null,"public_files":[],"public_folders":[]}}"#
        );
        serde_json::from_str(&text).unwrap()
    }

    /// A path pattern that takes a page it should not, or misses one, moves the page out of a restricted scope.
    /// The answers are those of `fnmatch.fnmatchcase`.
    #[test]
    fn patterns_select_the_paths_that_python_selects() {
        for (pattern, name, selected) in [
            ("Patterns/**", "Patterns/a/b.md", true),
            ("Patterns/**", "Patterns", false),
            ("*.md", "Notes/a.md", true),
            ("Notes/?.md", "Notes/ab.md", false),
            ("Notes/[ab]*", "Notes/bc.md", true),
            ("Notes/[!ab]*", "Notes/bc.md", false),
            ("Notes/[a-c]x", "Notes/bx", true),
            ("Notes/[c-a]x", "Notes/bx", false),
            ("Notes/[!c-a]x", "Notes/bx", true),
            ("Notes/[a-]x", "Notes/-x", true),
            ("Notes/[]a]x", "Notes/]x", true),
            ("Notes/[ab", "Notes/[ab", true),
            ("Notes/[]", "Notes/[]", true),
            ("notes/*", "Notes/a", false),
            ("a*b*c", "a-b-b-c", true),
            ("a*b*c", "a-c-b", false),
            ("*", "", true),
        ] {
            assert_eq!(matches(pattern, name), selected, "{pattern} on {name}");
        }
    }

    /// A page that a device brings back to its old folder keeps a path that no rule names, so a reader who may not see
    /// it would. A page that is withheld without cause is missing for everyone but the owner.
    #[test]
    fn a_page_in_the_folder_that_the_vault_was_moved_out_of_is_known_as_python_knows_it() {
        for (former, path, is_former) in [
            ("knowledge base", "Knowledge Base/Notes/Late.md", true),
            ("knowledge base", "KNOWLEDGE base/Notes/Deep/Late.md", true),
            ("knowledge base", "/Knowledge Base\\Notes\\Late.md", true),
            ("knowledge base", "Knowledge Base 2/Notes/Late.md", false),
            ("knowledge base", "Notes/Knowledge Base/Late.md", false),
            ("caf\u{e9}", "CAFE\u{301}/Notes/Late.md", true),
            ("caf\u{e9}", "Caf\u{e9}teria/Late.md", false),
            ("", "Knowledge Base/Notes/Late.md", false),
            ("", "/", false),
        ] {
            assert_eq!(moved_out_of(former).is_at_former_place(path), is_former, "{path} after {former:?}");
        }
    }

    /// Inputs that say nothing of the folder would give such a page a resolved row.
    #[test]
    fn a_policy_that_does_not_name_the_former_folder_is_refused() {
        let stated = r#"{"epoch":"e","scopes":[],"bindings":null,"public_files":[],"public_folders":[]}"#;
        let without = serde_json::from_str::<Policy>(stated).err().map(|error| error.to_string());
        assert!(without.is_some_and(|said| said.contains("missing field `former_folder`")));
    }
}
