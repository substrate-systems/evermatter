//! A page that moves to another path: its own text, with the entry that names the path it left and with its links to
//! itself under the new name (`page_lineage.append_entry`, `semantic_writes.rewrite_wikilinks_for_move`).
//!
//! Every other byte stays, so nothing goes for which the store would need a history entry.

use super::Body;
use crate::derive::parse;
use crate::derive::unicode::strip;
use crate::derive::value::V;
use crate::derive::yaml_dump::safe_dump;
use crate::model::PageRef;

/// `page_lineage.LINEAGE_FIELD`: the header's list of the paths that the page has left.
const LINEAGE: &str = "moved_from";
/// `page_lineage.PATH_KEY` and `OPERATION_KEY`.
const PATH: &str = "path";
const OPERATION: &str = "operation";

/// What a move adds to the page's text. Without either part the page keeps its bytes.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Relocated {
    pub links: Vec<SelfLink>,
    pub entry: Option<Entry>,
}

/// A link of the page to itself, which starts at the byte `at` of the stored text and names the page `name` afterwards.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SelfLink {
    pub at: usize,
    pub name: String,
}

/// The entry that names the path which the page leaves, and the move that can be undone by it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    pub operation: Option<String>,
}

impl Relocated {
    /// The text of the page `stored` once it has moved. None where anything else would change, and for a header in a form
    /// that Python writes anew.
    pub fn text(&self, stored: &[u8], from: &PageRef, to: &PageRef) -> Option<Body> {
        if self.links.is_empty() && self.entry.is_none() {
            return Some(Body(stored.to_vec()));
        }
        let mut text = std::str::from_utf8(stored).ok()?.to_owned();
        // From the last one to the first, so that each place is still where the plan found it.
        let mut end = text.len();
        for link in self.links.iter().rev() {
            let (stop, renamed) = link.renamed(&text, from.as_str(), to.as_str())?;
            if stop > end {
                return None;
            }
            text.replace_range(link.at..stop, &renamed);
            end = link.at;
        }
        let text = match &self.entry {
            Some(entry) => entry.appended(&text, from.as_str())?,
            None => text,
        };
        Some(Body(text.into_bytes()))
    }
}

/// What a move changes in the text of another page: each link to the moved page that names it otherwise from now on, and
/// each place in prose that names its path (`rewrite_wikilinks_for_move`, `path_mentions.rewrite`). Every other byte stays.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Relinked {
    pub links: Vec<SelfLink>,
    pub mentions: Vec<Mention>,
}

/// The path of the moved page in prose, which starts at the byte `at` of the stored text. `name` stands there afterwards.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Mention {
    pub at: usize,
    pub name: String,
}

impl Relinked {
    /// The text of the page `stored` once the page at `from` stands at `to`. None where anything else would change, and
    /// where nothing would.
    pub fn text(&self, stored: &[u8], from: &PageRef, to: &PageRef) -> Option<Body> {
        let text = std::str::from_utf8(stored).ok()?;
        let links = self.links.iter().map(|link| Some((link.at, link.renamed(text, from.as_str(), to.as_str())?)));
        let mentions = self.mentions.iter().map(|named| Some((named.at, named.renamed(text, from.as_str(), to.as_str())?)));
        let mut changes = links.chain(mentions).collect::<Option<Vec<_>>>()?;
        changes.sort_by_key(|(at, _)| *at);
        let (mut made, mut cursor) = (String::with_capacity(text.len()), 0);
        for (at, (end, name)) in changes {
            made.push_str(text.get(cursor..at)?); // None for two changes of one place
            made.push_str(&name);
            cursor = end;
        }
        made.push_str(&text[cursor..]);
        (made != text).then(|| Body(made.into_bytes()))
    }
}

impl Mention {
    /// Where the path ends, and the new one. The two begin with the same folder or leave out the same number of them.
    fn renamed(&self, text: &str, from: &str, to: &str) -> Option<(usize, String)> {
        let left_out = to.strip_suffix(self.name.as_str())?;
        let old = from.strip_prefix(left_out)?;
        let is_whole = left_out.is_empty() || left_out.ends_with('/');
        (is_whole && text.get(self.at..)?.starts_with(old)).then(|| (self.at + old.len(), self.name.clone()))
    }
}

impl SelfLink {
    /// Where the link ends, and what stands there with the new name.
    fn renamed(&self, text: &str, from: &str, to: &str) -> Option<(usize, String)> {
        let inner = text.get(self.at..)?.strip_prefix("[[")?;
        let inner = &inner[..inner.find("]]")?];
        let (target, alias) = inner.split_at(inner.find('|').unwrap_or(inner.len()));
        let target = strip(target);
        let (named, anchor) = target.split_at(target.find('#').unwrap_or(target.len()));
        // Only a name of this very page goes, and only for one that it has from now on.
        let is_own = ends(bare(from), bare(named.trim_end_matches(crate::derive::unicode::is_space)));
        let is_new = ends(page_text(to), &self.name);
        (is_own && is_new).then(|| (self.at + 2 + inner.len() + 2, format!("[[{}{anchor}{alias}]]", self.name)))
    }
}

/// `obsidian_links.without_suffix`.
fn bare(path: &str) -> &str {
    let at = path.len().saturating_sub(3);
    match path.get(at..) {
        Some(end) if end.eq_ignore_ascii_case(".md") => &path[..at],
        _ => path,
    }
}

/// `obsidian_links.page_text`.
fn page_text(path: &str) -> &str {
    let stem = bare(path);
    if bare(stem) == stem { stem } else { path }
}

/// Whether `name` is the whole `path` or its last parts.
fn ends(path: &str, name: &str) -> bool {
    !name.is_empty() && path.strip_suffix(name).is_some_and(|above| above.is_empty() || above.ends_with('/'))
}

impl Entry {
    /// The page with this entry at the end of its list. A page without a header keeps no list.
    fn appended(&self, text: &str, left: &str) -> Option<String> {
        let Some(header) = parse::split(text).header else { return Some(text.to_owned()) };
        let (before, body) = parse::strict_fields(text).ok()??;
        // Where the header's text begins and where the fence below it does.
        let start = header.as_ptr() as usize - text.as_ptr() as usize;
        let after = &text[start + header.len()..];
        let fence = start + header.len() + ["\r\n", "\n"].iter().find(|end| after.starts_with(**end)).map_or(0, |end| end.len());
        let header = &text[start..fence];
        let newline = if text.contains("\r\n") { "\r\n" } else { "\n" };
        let (at, indent, newline, last) = match before.get(LINEAGE) {
            None => (fence, None, newline, line_end(header).unwrap_or(newline)),
            Some(_) => {
                let (at, indent) = list_end(header)?;
                let own = line_end(&header[..at]).unwrap_or(newline);
                (start + at, Some(indent), own, own)
            }
        };
        let mut lines = self.lines(left)?;
        if let Some(indent) = indent {
            lines.remove(0); // the field's own line is there
            lines.iter_mut().for_each(|line| line.insert_str(0, &" ".repeat(indent)));
        }
        let made = format!("{}{}{last}{}", &text[..at], lines.join(newline), &text[at..]);
        // The header says what it said, and one entry more.
        let (now, below) = parse::strict_fields(&made).ok()??;
        (below == body && now == self.added(before, left)?).then_some(made)
    }

    /// The lines of a list that holds this entry alone, as PyYAML writes them.
    fn lines(&self, left: &str) -> Option<Vec<String>> {
        // The dump sorts the keys of an entry, and Python writes them as they came.
        let dumped = |key: &str, value: &str| {
            let entry = V::Map(vec![(V::str(key), V::str(value))]);
            let text = safe_dump(&V::Map(vec![(V::str(LINEAGE), V::Seq(vec![entry]))])).ok()?;
            Some(text.lines().map(str::to_owned).collect::<Vec<_>>())
        };
        let mut lines = dumped(PATH, left)?;
        if let Some(operation) = &self.operation {
            let more = dumped(OPERATION, operation)?;
            lines.extend(more.into_iter().skip(1).map(|line| match line.strip_prefix("- ") {
                Some(rest) => format!("  {rest}"),
                None => line,
            }));
        }
        Some(lines)
    }

    /// The header's fields `before`, with the entry in its place.
    fn added(&self, before: V, left: &str) -> Option<V> {
        let mut entry = vec![(V::str(PATH), V::str(left))];
        entry.extend(self.operation.as_deref().map(|operation| (V::str(OPERATION), V::str(operation))));
        let entry = V::Map(entry);
        let V::Map(mut fields) = before else { return None };
        match fields.iter_mut().find(|(name, _)| name.as_str() == Some(LINEAGE)) {
            None => fields.push((V::str(LINEAGE), V::Seq(vec![entry]))),
            Some((_, V::Seq(entries))) if !entries.is_empty() => entries.push(entry),
            Some(_) => return None,
        }
        Some(V::Map(fields))
    }
}

/// The end of the line that ends `text`.
fn line_end(text: &str) -> Option<&'static str> {
    if text.ends_with("\r\n") {
        Some("\r\n")
    } else {
        text.ends_with('\n').then_some("\n")
    }
}

/// Where the lines of the header's list end, and how far its items stand in. None for a list in another form than one item
/// on its own line each, and for one with a comment line, behind which Python looks for the last value.
fn list_end(header: &str) -> Option<(usize, usize)> {
    let is_field = |line: &str| line.strip_prefix(LINEAGE).and_then(|rest| rest.strip_prefix(':')).is_some_and(|rest| rest.trim_ascii().is_empty());
    let (mut at, mut indent, mut found) = (0, None, false);
    for line in header.split_inclusive('\n') {
        let deep = line.len() - line.trim_start_matches(' ').len();
        let rest = line[deep..].trim_ascii_end();
        if !found {
            found = is_field(line);
        } else if rest.starts_with('#') {
            return None;
        } else {
            let is_item = rest.starts_with("- ");
            match indent {
                None if is_item => indent = Some(deep),
                Some(items) if deep > items || (deep == items && is_item) => {}
                _ => break,
            }
        }
        at += line.len();
    }
    // The last line has its end, or the new item would stand on it.
    header[..at].ends_with('\n').then_some(())?;
    Some((at, indent?))
}

#[cfg(test)]
mod tests {
    use super::*;

    const FROM: &str = "Notes/Rope store.md";
    const TO: &str = "Notes/Gear/Rope loft.md";

    fn made(stored: &str, links: &[(usize, &str)], entry: Option<Option<&str>>) -> Option<String> {
        let links = links.iter().map(|(at, name)| SelfLink { at: *at, name: (*name).to_owned() }).collect();
        let entry = entry.map(|operation| Entry { operation: operation.map(str::to_owned) });
        let (from, to) = (PageRef::new(FROM).unwrap(), PageRef::new(TO).unwrap());
        let body = Relocated { links, entry }.text(stored.as_bytes(), &from, &to)?;
        Some(String::from_utf8(body.bytes().to_vec()).unwrap())
    }

    /// A page that forgets where it stood is lost to every link that names its old path.
    #[test]
    fn the_entry_comes_last_in_the_list_and_every_other_byte_stays() {
        for (old, new) in [
            ("---\ntype: note\n---\n\n# A\n", "---\ntype: note\nmoved_from:\n- path: Notes/Rope store.md\n  operation: op-1\n---\n\n# A\n"),
            ("---\r\ntype: note\r\n---\r\n# A", "---\r\ntype: note\r\nmoved_from:\r\n- path: Notes/Rope store.md\r\n  operation: op-1\r\n---\r\n# A"),
            (
                "---\nmoved_from:\n  - path: Notes/Old.md # first\n    operation: op-0\n\n# so\ntype: note\n---\n# A\n",
                "---\nmoved_from:\n  - path: Notes/Old.md # first\n    operation: op-0\n  - path: Notes/Rope store.md\n    operation: op-1\n\n# so\ntype: note\n---\n# A\n",
            ),
            ("# A\n\nNo header.\n", "# A\n\nNo header.\n"),
        ] {
            assert_eq!(made(old, &[], Some(Some("op-1"))).as_deref(), Some(new), "{old}");
        }
        assert_eq!(made("---\na: 1\n---\n", &[], Some(None)).unwrap(), "---\na: 1\nmoved_from:\n- path: Notes/Rope store.md\n---\n");
    }

    fn relinked(stored: &str, links: &[(usize, &str)], mentions: &[(usize, &str)]) -> Option<String> {
        let links = links.iter().map(|(at, name)| SelfLink { at: *at, name: (*name).to_owned() }).collect();
        let mentions = mentions.iter().map(|(at, name)| Mention { at: *at, name: (*name).to_owned() }).collect();
        let (from, to) = (PageRef::new(FROM).unwrap(), PageRef::new(TO).unwrap());
        let body = Relinked { links, mentions }.text(stored.as_bytes(), &from, &to)?;
        Some(String::from_utf8(body.bytes().to_vec()).unwrap())
    }

    /// The plan states only places, so a wrong one must not write over a text that no history keeps.
    #[test]
    fn another_page_changes_only_where_it_names_the_moved_one() {
        let page = "At `Notes/Rope store.md` see [[Notes/Rope store|it]], not [[Oar shed]] or Rope store.md.\n";
        let (path, link) = (page.find("Notes").unwrap(), page.find("[[").unwrap());
        assert_eq!(
            relinked(page, &[(link, "Notes/Gear/Rope loft")], &[(path, TO)]).unwrap(),
            "At `Notes/Gear/Rope loft.md` see [[Notes/Gear/Rope loft|it]], not [[Oar shed]] or Rope store.md.\n",
        );
        let below = page.find("Rope store.md.").unwrap();
        assert_eq!(relinked(page, &[], &[(below, "Gear/Rope loft.md")]).unwrap(), page.replace("or Rope store", "or Gear/Rope loft"));
        for wrong in [(0, TO), (path, "Oar shed.md"), (path, "Gear/Rope loft.md"), (path, "loft.md"), (path, ""), (999, TO)] {
            assert_eq!(relinked(page, &[], &[wrong]), None, "{wrong:?}");
        }
        assert_eq!(relinked(page, &[(page.find("[[Oar").unwrap(), "Rope loft")], &[]), None);
        assert_eq!(relinked(page, &[], &[(path, TO), (path, TO)]), None, "one place twice");
        assert_eq!(relinked(page, &[], &[]), None, "a page that stays as it is has no place in the save");
    }

    #[test]
    fn a_header_that_python_writes_anew_is_given_back() {
        for header in [
            "moved_from: []\n", "moved_from: [{path: Notes/Old.md}]\n", "moved_from:\n", "moved_from: Notes/Old.md\n",
            "moved_from:\n- path: Notes/Old.md\n  # so\n", "moved_from:\n- path: a\n\n- path: b\n", "a: 1\na: 2\n", "a: [\n",
        ] {
            assert_eq!(made(&format!("---\n{header}---\n\n# A\n"), &[], Some(None)), None, "{header}");
        }
    }

    /// The plan states places in a text. Whatever else stands there would be overwritten for good.
    #[test]
    fn only_a_link_of_the_page_to_itself_takes_the_new_name() {
        let page = "See [[ Notes/Rope store.md #tar |the store]], ![[Rope store]] and [[Oar shed]].\n";
        let (first, second, other) = (4, page.find("[[Rope").unwrap(), page.find("[[Oar").unwrap());
        assert_eq!(
            made(page, &[(first, "Notes/Gear/Rope loft"), (second, "Rope loft")], None).unwrap(),
            "See [[Notes/Gear/Rope loft#tar|the store]], ![[Rope loft]] and [[Oar shed]].\n",
        );
        for wrong in [(other, "Rope loft"), (0, "Rope loft"), (first, "Oar shed"), (first, "loft"), (first, ""), (999, "Rope loft")] {
            assert_eq!(made(page, &[wrong], None), None, "{wrong:?}");
        }
        assert_eq!(made(page, &[(second, "Rope loft"), (first, "Rope loft")], None), None, "out of their order");
        assert_eq!(made(page, &[(first, "Rope loft"), (first, "Rope loft")], None), None, "one place twice");
    }
}
