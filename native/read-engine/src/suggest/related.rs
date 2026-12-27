//! `corpus_aware.suggest_related`: the pages that a draft should link, from the hybrid search over its own words.

use std::collections::HashSet;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::protocol::Reason;
use crate::read;
use crate::search::query::space;
use crate::search::{self, Neighbour, Snapshot};

/// Two scores this near can stand in the other order in Python, whose logarithm can differ in its last bit.
const NEAR: f64 = 1e-12;
/// From how many links on `_why` calls a page a hub.
const HUB: i64 = 3;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    hub_weight: f64,
    overfetch: i64,
    lead_words: usize,
    /// What `find.find` does with each argument that `suggest_related` leaves out.
    defaults: Map<String, Value>,
    /// The folders at the top of a vault without a managed folder that hold no pages of it (`kbdir._outside_root`).
    outside: Vec<String>,
}

impl Config {
    /// Whether `find.find` still searches as the port does when it is asked for no more than this.
    pub fn ported(&self) -> bool {
        self.defaults.iter().all(|(name, value)| match name.as_str() {
            "result_level" => value == "auto",
            "relation_direction" => value == "any",
            "temporal" | "prefer_active" => *value == Value::Bool(true),
            "auto_rerank" | "prefer_source_passages" | "prefer_used" | "widen_outside_kb" => *value == Value::Bool(false),
            // The other arguments filter, tune or report, and none of them does so unasked.
            _ => value.is_null(),
        })
    }
}

/// What `suggest_related` is asked.
pub struct Draft<'a> {
    pub title: &'a str,
    pub prose: &'a str,
    /// The draft's own page, when it has one.
    pub path: Option<&'a str>,
    pub limit: i64,
    pub vault: bool,
}

pub struct Related {
    pub page: Neighbour,
    pub why: String,
}

/// The pages to link, best first. `linked` gives the keys (`canon`) of what the draft links already, for the hits that
/// the search found: a link that Python may read in another way matters only when it can name one of them.
pub fn suggest(
    from: &Snapshot,
    config: &Config,
    draft: &Draft,
    linked: impl FnOnce(&HashSet<String>) -> Result<HashSet<String>, Reason>,
) -> Result<Vec<Related>, Reason> {
    let text = question(draft.title, draft.prose, config.lead_words);
    if text.is_empty() {
        return Ok(Vec::new());
    }
    let prefix = from.reader.state.vault.managed_prefix.as_str();
    let wanted = draft.limit.checked_mul(config.overfetch).ok_or(Reason::ArgsUnported)?;
    let hits = search::neighbours(from, &text, wanted, draft.vault)?;
    let found: HashSet<String> = hits.iter().map(|hit| canon(&hit.path, prefix)).collect();
    let mut left_out = linked(&found)?;
    left_out.extend(draft.path.map(|path| canon(path, prefix)));
    let mut ranked: Vec<(f64, Neighbour)> = Vec::new();
    for hit in hits {
        if left_out.contains(&canon(&hit.path, prefix)) || !eligible(&hit.path, prefix, &config.outside)? {
            continue;
        }
        let links = hit.linked.unwrap_or(0) as f64;
        ranked.push((1.0 / (ranked.len() + 1) as f64 + config.hub_weight * links.ln_1p(), hit));
    }
    ranked.sort_by(|one, other| other.0.total_cmp(&one.0));
    if ranked.windows(2).any(|pair| pair[0].0 - pair[1].0 < NEAR) {
        return Err(Reason::PageUnported);
    }
    let most = usize::try_from(draft.limit).map_err(|_| Reason::ArgsUnported)?;
    Ok(ranked.into_iter().take(most).map(|(_, page)| Related { why: why(&page), page }).collect())
}

/// The query: the title, an empty line and the first words of the body.
fn question(title: &str, body: &str, words: usize) -> String {
    let lead: Vec<&str> = body.split(space).filter(|word| !word.is_empty()).take(words).collect();
    format!("{title}\n\n{}", lead.join(" ")).trim_matches(space).to_owned()
}

/// `corpus_aware._canon`: one key for a path, a link and a source.
pub fn canon(path: &str, prefix: &str) -> String {
    let path = path.trim_matches(space).replace('\\', "/");
    let path = path.split('#').next().unwrap_or_default().trim_matches(space);
    let bare = path.len().checked_sub(3).filter(|at| path.get(*at..).is_some_and(|end| end.eq_ignore_ascii_case(".md")));
    let path = bare.map_or(path, |at| &path[..at]);
    path.strip_prefix(prefix).unwrap_or(path).to_lowercase()
}

/// `corpus_aware._why`.
fn why(page: &Neighbour) -> String {
    let mut parts = Vec::new();
    let held = |count: Option<i64>| count.filter(|count| *count != 0);
    parts.extend(held(page.vector).map(|place| format!("semantic #{place}")));
    parts.extend(held(page.bm25).map(|place| format!("keyword #{place}")));
    parts.extend(held(page.linked).map(|links| {
        format!("{links} shared link(s){}", if links >= HUB { " (hub)" } else { "" })
    }));
    if parts.is_empty() { "related".to_owned() } else { parts.join(", ") }
}

/// `corpus_aware._is_relation_target_eligible`, for a page that a search returned: it lies in the managed folder. The
/// access file bars no page here (`State::access`).
fn eligible(path: &str, prefix: &str, outside: &[String]) -> Result<bool, Reason> {
    let folded = |name: &str| fold::casefold(name).ok_or(Reason::PageUnported);
    let (head, below) = path.split_once('/').map_or((path, false), |(head, _)| (head, true));
    if !prefix.is_empty() {
        return Ok(below && folded(head)? == folded(prefix.trim_end_matches('/'))?);
    }
    let head = folded(head)?;
    for name in outside {
        if head == folded(name)? {
            return Ok(false);
        }
    }
    Ok(!head.starts_with('.'))
}

/// A page whose name ends in `.md` twice. Python drops one ending where it names a page and the other where it opens
/// it, so it can take such a page for the one beside it that has a single ending. The engine follows neither reading.
pub fn doubled(path: &str) -> bool {
    path.ends_with(".md.md")
}

/// Whether the engine reads this path as Python does: a page of the managed folder with a plain name.
pub fn plain(from: &Snapshot, path: &str) -> Result<bool, Reason> {
    let state = from.reader.state;
    if !read::served_path(path, state) {
        return Ok(false);
    }
    read::no_symlinks(state, path)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn page(vector: Option<i64>, bm25: Option<i64>, linked: Option<i64>) -> Neighbour {
        let (path, title, excerpt) = (String::new(), String::new(), String::new());
        Neighbour { path, title, page_type: None, excerpt, vector, bm25, linked, revision: 1 }
    }

    /// A page that is not told from itself comes back as its own suggestion.
    #[test]
    fn a_path_a_link_and_a_source_have_one_key() {
        for path in ["Base/Notes/Kelp.md", "Base/Notes/kelp", " Notes/Kelp.MD ", "Notes\\Kelp#Low water", "Notes/Kelp .md#x"] {
            assert_eq!(canon(path, "Base/").trim_end(), "notes/kelp", "{path}");
        }
        assert_eq!(canon("base/Kelp", "Base/"), "base/kelp", "the folder's name counts as it is written");
        assert_eq!(canon("\u{e9}md", ""), "\u{e9}md");
        assert_eq!(canon(".md", ""), "");
    }

    #[test]
    fn the_question_is_the_title_and_the_first_words() {
        assert_eq!(question(" Kelp ", "a\u{a0}b\u{1c}\n c d", 3), "Kelp \n\na b c");
        assert_eq!(question("", " \u{2003}", 3), "");
        assert_eq!(question("", "a", 3), "a");
    }

    #[test]
    fn the_reason_names_each_lane_that_ranked_the_page() {
        assert_eq!(why(&page(Some(2), Some(1), Some(3))), "semantic #2, keyword #1, 3 shared link(s) (hub)");
        assert_eq!(why(&page(None, None, Some(2))), "2 shared link(s)");
        assert_eq!(why(&page(None, None, Some(0))), "related");
    }

    #[test]
    fn only_a_page_of_the_managed_folder_is_suggested() {
        let outside = ["_Staging".to_owned()];
        let inside = |path: &str, prefix: &str| eligible(path, prefix, &outside).unwrap();
        assert!(inside("Base/a.md", "Base/") && inside("base/a.md", "Base/"));
        assert!(!inside("Base.md", "Base/") && !inside("Other/a.md", "Base/"));
        assert!(inside("Other/a.md", "") && inside("a.md", ""));
        assert!(!inside("_staging/a.md", "") && !inside(".kept/a.md", ""));
    }
}
