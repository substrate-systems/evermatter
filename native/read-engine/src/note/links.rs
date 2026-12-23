//! The links in prose: how Python stores the ones that a caller writes, and which pages they connect a note to.

use std::collections::BTreeSet;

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
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;

/// `vault.normalize_body_wikilinks` for the owner, of a text without an origin comment: the caller's words with each link
/// to a page as an editor shows it. A link that leads to no single page gives the call back: Python warns of it, asks
/// whether the name deserves a page, and keeps that it asked.
pub fn written(text: &str, names: &Names, layout: &Layout, editor: &Editor) -> Result<String, Refusal> {
    let (text, _) = relinked(text, |inner| {
        let (target, alias) = inner.split_once('|').map_or((inner, ""), |(page, alias)| (page, strip(alias)));
        let target = strip(target);
        // Code inside a link may hold what ends one.
        require(!target.contains(']'), ArgsUnported)?;
        let path = match names.find(target, layout)? {
            Found::Pages(paths) if paths.len() == 1 => paths[0].clone(),
            Found::Pages(..) | Found::Nothing(_) => return Err(back(ArgsUnported)),
        };
        let anchor = target.find('#').map_or("", |at| &target[at..]);
        let page = shown_as(&path, names, layout, editor)? + anchor;
        let label = if alias.is_empty() { String::new() } else { format!("|{alias}") };
        Ok((page != target).then(|| format!("[[{page}{label}]]")))
    })?;
    Ok(text)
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
    let names: BTreeSet<String> = masked_links(&chars).into_iter().map(name).collect();
    names.iter().filter(|name| !name.is_empty()).count()
}

/// The most targets of one page that Python looks at. Past it the answer depends on which ones it takes.
const MAX_TARGETS: usize = 32;

/// How many pages the links in the prose of `page` connect it to, without saying how
/// (`semantic_contract._qualifying_body_wikilink_targets`). Two spellings of one page count twice.
pub fn connecting(store: &Connection, page: &Page, rules: &Rules, names: &Names) -> Result<usize, Refusal> {
    let semantics = page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?;
    let targets = semantics.links.iter().map(|link| strip(link.target.split('#').next().unwrap_or_default()));
    let mut seen = BTreeSet::new();
    let mut connecting = 0;
    for target in targets.filter(|target| !target.is_empty()) {
        if !seen.insert(casefold(target)) {
            continue;
        }
        require(seen.len() <= MAX_TARGETS, PageUnported)?;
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
