//! The links in prose: how Python stores the ones that a caller writes, and which pages they connect a note to.

use std::collections::HashSet;

use rusqlite::Connection;

use super::edited::relinked;
use super::page::{is_connectable, stored, with};
use super::rules::{Editor, Rules};
use super::{back, require};
use crate::derive::inputs::Layout;
use crate::derive::page::Page;
use crate::derive::resolve::{Found, Names};
use crate::derive::text::{masked_links, Link};
use crate::derive::unicode::{casefold, class, strip, Class};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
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

/// `vault.render_wikilink_target`: the text of a link to the page.
pub fn shown_as(path: &str, names: &Names, layout: &Layout, editor: &Editor) -> Result<String, Refusal> {
    if layout.is_root() {
        names.short(path, &editor.others)?.ok_or_else(|| back(PageUnported))
    } else {
        Ok(layout.linked(path, editor.is_inside).to_owned())
    }
}

/// Python's `repr` of a text. A character that it may escape gives the call back.
pub(super) fn repr(text: &str) -> Result<String, Refusal> {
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

/// How many pages the links of a text name, counted by their spelling.
pub fn targets(text: &str) -> usize {
    let chars: Vec<char> = text.chars().collect();
    let name = |link: Link| {
        let inner: String = chars[link.span.0 + 2..link.span.1 - 2].iter().collect();
        strip(inner.split(['|', '#']).next().unwrap_or_default()).to_owned()
    };
    let names: HashSet<String> = masked_links(&chars).into_iter().map(name).collect();
    names.iter().filter(|name| !name.is_empty()).count()
}

/// The most targets of one page that Python looks at. Past it the answer depends on which ones it takes.
const MAX_TARGETS: usize = 32;

/// What the prose of a page names, each name once and as first written (`SemanticPageState.body_wikilinks`). Python
/// leaves out the links of relation lines, and `page::check` refuses a page that has any.
fn named<'a>(page: &'a Page) -> Result<Vec<&'a str>, Refusal> {
    let semantics = page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?;
    let targets = semantics.links.iter().map(|link| strip(link.target.split('#').next().unwrap_or_default()));
    let mut seen = HashSet::new();
    Ok(targets.filter(|target| !target.is_empty() && seen.insert(casefold(target))).collect())
}

/// What the page named before the save, when it now also names something that no page answers to. Python then asks
/// whether that name deserves a page, unless the page named it before. It looks before the save, when no page answers to
/// the name of a new one: a new page that links to itself is Python's.
pub fn named_before(before: Option<&Page>, after: &Page, names: &Names) -> Result<Option<Vec<String>>, Refusal> {
    let mut known = before.map(named).transpose()?.unwrap_or_default();
    known.truncate(MAX_TARGETS);
    let keys: HashSet<String> = known.iter().map(|target| casefold(target)).collect();
    let mut is_unanswered = false;
    for target in named(after)?.into_iter().take(MAX_TARGETS).filter(|target| !keys.contains(&casefold(target))) {
        let to = names.resolve(target, &after.inputs.layout)?;
        require(before.is_some() || !to.is_page || format!("{}.md", to.key) != after.path, NameUnresolved)?;
        is_unanswered |= !to.is_page;
    }
    Ok(is_unanswered.then(|| known.into_iter().map(str::to_owned).collect()))
}

/// How many pages the links in the prose of `page` connect it to, without saying how
/// (`semantic_contract._qualifying_body_wikilink_targets`). Two spellings of one page count twice.
pub fn connecting(store: &Connection, page: &Page, rules: &Rules, names: &Names) -> Result<usize, Refusal> {
    let targets = named(page)?;
    require(targets.len() <= MAX_TARGETS, PageUnported)?;
    let mut connecting = 0;
    for target in targets {
        let to = names.resolve(target, &page.inputs.layout)?;
        let path = format!("{}.md", to.key);
        if !to.is_page || path == page.path {
            continue;
        }
        let held = stored(store, &path)?.ok_or_else(|| back(PageUnported))?;
        connecting += usize::from(with(store, &path, held.text, page.inputs, |page| is_connectable(page, rules))?);
    }
    Ok(connecting)
}
