//! The links in prose: how Python stores the ones that a caller writes, and which pages they connect a note to.

use std::collections::HashSet;

use rusqlite::Connection;

use super::edited::relinked;
use super::names::waiting;
use super::page::{is_connectable, stored, with, Side};
use super::rules::{Editor, Rules};
use super::{back, require, stated};
use crate::derive::graph::on_lines;
use crate::derive::inputs::Layout;
use crate::derive::page::Page;
use crate::derive::resolve::{Found, Names};
use crate::derive::text::masked_links;
use crate::derive::unicode::{casefold, class, strip, Class};
use crate::derive::work;
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, PageUnported};
use crate::save::Refusal;

/// A caller's words with each link to a page as an editor shows it.
#[derive(Debug, PartialEq, Eq)]
pub struct Written {
    pub text: String,
    /// What Python tells the caller of each link that leads to no single page, the last one first.
    pub warnings: Vec<String>,
}

/// `vault.normalize_body_wikilinks` for the owner, of a text without an origin comment.
pub fn written(text: &str, names: &Names, layout: &Layout, editor: &Editor) -> Result<Written, Refusal> {
    let mut warnings = Vec::new();
    let (text, _) = relinked(text, |inner| {
        let (target, alias) = inner.split_once('|').map_or((inner, ""), |(page, alias)| (page, strip(alias)));
        let target = strip(target);
        // Code inside a link may hold what ends one.
        require(!target.contains(']'), ArgsUnported)?;
        let path = match names.find(target, layout)? {
            Found::Pages(step, paths) => match paths.as_slice() {
                [path] => path.clone(),
                paths => {
                    let (count, target) = (paths.len(), repr(target)?);
                    let paths = paths.iter().map(|path| repr(path)).collect::<Result<Vec<_>, _>>()?.join(", ");
                    warnings.push(format!(
                        "wikilink {target} matches {count} files by {step}; left unchanged. Files: [{paths}]"
                    ));
                    return Ok(None);
                }
            },
            Found::Nothing(key) => {
                let target = repr(target)?;
                warnings.push(if key.is_empty() {
                    format!("empty wikilink target: {target}")
                } else {
                    format!("wikilink {target} does not resolve to any file in the vault")
                });
                return Ok(None);
            }
        };
        let anchor = target.find('#').map_or("", |at| &target[at..]);
        let page = shown_as(&path, names, layout, editor)? + anchor;
        let label = if alias.is_empty() { String::new() } else { format!("|{alias}") };
        Ok((page != target).then(|| format!("[[{page}{label}]]")))
    })?;
    // Python goes from the last link to the first.
    warnings.reverse();
    Ok(Written { text, warnings })
}

/// Whether a link in the text of any page may name a unit of the page at `path`, the page's own links included
/// (`unit_references.visible_referrers`). Python counts a link in a header or in code too, which the graph does not
/// hold, and a name after a second `#`. It also asks which unit has that name; here each name after a `#` counts.
pub fn may_name_a_unit(store: &Connection, layout: &Layout, rules: &Rules, path: &str) -> Result<bool, Refusal> {
    require(waiting(store, rules)?.is_empty(), DerivationBehind)?;
    let in_graph = "SELECT 1 FROM graph_unit_links WHERE fragment != '' AND ?1 IN (target_path, source_path)";
    if store.prepare(in_graph)?.exists([path])? {
        return Ok(true);
    }
    // The three names that a link can give the page (`vault.page_link_names`). A link inside a page names none.
    let full = path.strip_suffix(".md").unwrap_or(path);
    let short = full.rsplit('/').next().unwrap_or(full);
    let written = "SELECT raw_target FROM inbound_links WHERE bucket_key IN (?1, ?2, ?3) \
                   UNION ALL SELECT raw_target FROM inbound_links WHERE bucket_key = '' AND source_path = ?4";
    let mut written = store.prepare(written)?;
    let mut written = written.query([full, layout.relative(full), short, path])?;
    while let Some(link) = written.next()? {
        work::add(1);
        let target: String = link.get(0)?;
        let name = target.split_once('#').map_or("", |(_, name)| name.trim_start_matches(['#', '^']));
        if !strip(name).is_empty() {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `vault.render_wikilink_target`: the text of a link to the page.
pub fn shown_as(path: &str, names: &Names, layout: &Layout, editor: &Editor) -> Result<String, Refusal> {
    if layout.is_root() {
        names.short(path, &editor.others)?.ok_or_else(|| back(PageUnported))
    } else {
        Ok(layout.linked(path, editor.is_inside).to_owned())
    }
}

/// Python's `repr` of a text. A character that it may escape gives the call back.
pub(crate) fn repr(text: &str) -> Result<String, Refusal> {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in text.chars() {
        // Of the characters in no class of their own, these are punctuation; others may be marks that nobody sees.
        let is_seen = class(c) != Class::Other
            || matches!(c, ' '..='~' | '\u{a1}'..='\u{ac}' | '\u{ae}'..='\u{bf}' | '\u{2010}'..='\u{2027}')
            || matches!(c, '\u{2030}'..='\u{205e}' | '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}');
        require(is_seen && class(c) != Class::Unassigned, ArgsUnported)?;
        if c == quote || c == '\\' {
            out.push('\\');
        }
        out.push(c);
    }
    out.push(quote);
    Ok(out)
}

/// How many pages the links of a text name, counted by their spelling: all of them, and those outside the lines
/// `related`, which state a relation.
pub fn targets(text: &str, related: &HashSet<usize>) -> [usize; 2] {
    let chars: Vec<char> = text.chars().collect();
    let (mut names, mut line, mut at) = ([(); 2].map(|()| HashSet::new()), 1, 0);
    for link in masked_links(&chars) {
        let inner: String = chars[link.span.0 + 2..link.span.1 - 2].iter().collect();
        let name = strip(inner.split(['|', '#']).next().unwrap_or_default()).to_owned();
        line += chars[at..link.span.0].iter().filter(|c| **c == '\n').count();
        at = link.span.0;
        if name.is_empty() {
            continue;
        }
        if !related.contains(&line) {
            names[1].insert(name.clone());
        }
        names[0].insert(name);
    }
    names.map(|names| names.len())
}

/// The most targets of one page that Python looks at. Past it the answer depends on which ones it takes.
const MAX_TARGETS: usize = 32;

/// What the prose of a page names, each name once and as first written (`SemanticPageState.body_wikilinks`). The links
/// of a line that states a relation say more than a name.
pub fn named<'a>(page: &'a Page, rules: &Rules) -> Result<Vec<&'a str>, Refusal> {
    let semantics = page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?;
    let related: HashSet<usize> = stated::rows(page, rules)?.0.iter().filter_map(|row| row.line).collect();
    let links = on_lines(&semantics.letters, &semantics.links).filter(|(line, _)| !related.contains(line));
    let targets = links.map(|(_, link)| strip(link.target.split('#').next().unwrap_or_default()));
    let mut seen = HashSet::new();
    Ok(targets.filter(|target| !target.is_empty() && seen.insert(casefold(target))).collect())
}

/// What the page named before the save, when it now also names something that no page answers to. Python then asks
/// whether that name deserves a page, unless the page named it before.
pub fn named_before(
    before: Option<&Page>,
    after: &Page,
    rules: &Rules,
    names: &Names,
) -> Result<Option<Vec<String>>, Refusal> {
    let mut known = before.map(|page| named(page, rules)).transpose()?.unwrap_or_default();
    known.truncate(MAX_TARGETS);
    let keys: HashSet<String> = known.iter().map(|target| casefold(target)).collect();
    for target in named(after, rules)?.into_iter().take(MAX_TARGETS) {
        if !keys.contains(&casefold(target)) && !names.resolve(target, &after.inputs.layout)?.is_page {
            return Ok(Some(known.into_iter().map(str::to_owned).collect()));
        }
    }
    Ok(None)
}

/// Whether the prose of a page links to the page itself.
pub fn names_itself(page: &Page, rules: &Rules, names: &Names) -> Result<bool, Refusal> {
    for target in named(page, rules)? {
        let to = names.resolve(target, &page.inputs.layout)?;
        if to.is_page && page.path.strip_suffix(".md") == Some(to.key.as_str()) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// How many pages the links in the prose of `page` connect it to, without saying how
/// (`semantic_contract._qualifying_body_wikilink_targets`). Two spellings of one page count twice.
pub fn connecting(store: &Connection, page: &Page, rules: &Rules, names: &Names) -> Result<usize, Refusal> {
    let targets = named(page, rules)?;
    require(targets.len() <= MAX_TARGETS, PageUnported)?;
    let mut connecting = 0;
    for target in targets {
        let to = names.resolve(target, &page.inputs.layout)?;
        let path = format!("{}.md", to.key);
        if !to.is_page || path == page.path {
            continue;
        }
        let Some(held) = stored(store, &path)? else {
            // A link to a collection's own page connects nothing.
            require(Side::manifest(store, &path, rules)?.is_some(), PageUnported)?;
            continue;
        };
        connecting += usize::from(with(store, &path, held.text, page.inputs, |page| is_connectable(page, rules))?);
    }
    Ok(connecting)
}
