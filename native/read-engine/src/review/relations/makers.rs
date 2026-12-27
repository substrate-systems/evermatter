//! The candidates that many pages give at once, each maker with the bounds that `relation_review_batch` puts on its rows.

use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::{params_from_iter, types};
use serde_json::Value;

use crate::connect::{Authored, Candidate, View, FRONTMATTER_SOURCES, SHARED_SOURCES, WIKILINK};
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::records;

use super::Part;

/// One proposed relation of a page.
#[derive(Clone, Debug, PartialEq)]
pub struct Proposal {
    pub to: String,
    /// The relation by its key, or as the page writes it.
    pub relation: String,
    pub method: &'static str,
    pub evidence: J,
    /// Where the page writes a link, which the item shows beside its evidence.
    pub internal: Option<J>,
    /// The page's own list of relations says it already.
    pub authored: bool,
}

/// What the makers found, in their order for each page.
#[derive(Default)]
pub struct Batch {
    pub of: HashMap<String, Vec<Proposal>>,
    /// Every page that a row leads to, also one whose candidate a bound left out.
    pub reached: BTreeSet<String>,
    /// Those that no page stands for.
    pub placeholders: HashSet<String>,
    /// Every other page that the evidence names.
    pub mentioned: BTreeSet<String>,
    /// A page that a row leads to has an identity, valid or not.
    pub identified: bool,
    /// A bound left something out.
    pub cut: bool,
}

impl Batch {
    /// Notes the page that a row leads to, with whether it has an identity, or None where no page stands there.
    fn reach(&mut self, path: &str, node: Option<bool>) {
        self.reached.insert(path.to_owned());
        match node {
            Some(identified) => self.identified |= identified,
            None => {
                self.placeholders.insert(path.to_owned());
            }
        }
    }

    /// The rows that the bounds leave: `most` of each page, and `all` in the end. The rows of a page stand together.
    fn bounded<T>(&mut self, rows: Vec<(String, T)>, most: usize, all: usize) -> Vec<(String, T)> {
        let mut kept: Vec<(String, T)> = Vec::new();
        let mut count = 0;
        for (from, row) in rows {
            count = if kept.last().is_some_and(|(last, _)| *last == from) { count + 1 } else { 1 };
            if count > most || kept.len() >= all {
                self.cut = true;
            } else {
                kept.push((from, row));
            }
        }
        kept
    }

    fn push(&mut self, from: String, proposal: Proposal) {
        self.of.entry(from).or_default().push(proposal);
    }
}

pub struct Makers<'v, 'a> {
    pub view: &'v mut View<'a>,
    pub part: &'a Part,
    /// The pages whose candidates are wanted, and what they relate themselves.
    pub from: Vec<String>,
    pub authored: Authored,
    /// The most rows of one maker.
    pub all: usize,
}

impl Makers<'_, '_> {
    pub fn all(&mut self) -> Result<Batch, Reason> {
        let mut batch = Batch::default();
        self.units(&mut batch)?;
        self.links(&mut batch)?;
        self.headers(&mut batch)?;
        self.shared(&mut batch)?;
        Ok(batch)
    }

    /// What the units of the pages say, and what they share with units of other pages.
    fn units(&mut self, batch: &mut Batch) -> Result<(), Reason> {
        for (from, made) in self.view.structural_of_many(&self.from, &self.authored, &self.part.generic)? {
            batch.cut |= made.cut;
            for path in &made.reached {
                self.meet(batch, path)?;
            }
            for (candidate, raw) in made.found {
                // `_page_rel` of the page that both units lead to is its path, or Python shows another one.
                for path in &candidate.named {
                    if self.placed(path) != *path {
                        return Err(Reason::PageUnported);
                    }
                    if self.node(path)?.is_some() {
                        batch.mentioned.insert(path.clone());
                    }
                }
                let relation = candidate.relation.unwrap_or_else(|| self.part.generic.clone());
                let authored = self.authored.writes(&from, &format!("file:{}", candidate.to), raw.as_deref().unwrap_or(&relation));
                let Candidate { to, method, evidence, .. } = candidate;
                batch.push(from.clone(), Proposal { to, relation, method, evidence, internal: None, authored });
            }
        }
        Ok(())
    }

    /// Notes a page that a row leads to by its path alone.
    fn meet(&self, batch: &mut Batch, path: &str) -> Result<(), Reason> {
        if self.placed(path) != path {
            return Err(Reason::PageUnported);
        }
        if !batch.reached.contains(path) {
            batch.reach(path, self.node(path)?);
        }
        Ok(())
    }

    /// Whether the page has an identity, or None where the graph has no page there (`_page_identity`).
    fn node(&self, path: &str) -> Result<Option<bool>, Reason> {
        let sql = "SELECT exomem_id IS NOT NULL FROM graph_nodes WHERE node_key = ? AND kind = 'file'";
        Ok(self.rows(sql, vec![format!("file:{path}")], |row| row.get(0))?.first().copied())
    }

    fn rows<T>(&self, sql: &str, values: Vec<String>, read: impl FnMut(&rusqlite::Row) -> rusqlite::Result<T>) -> Result<Vec<T>, Reason> {
        let reader = self.view.reader;
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        reader
            .conn
            .prepare(sql)
            .and_then(|mut found| found.query_map(params_from_iter(values.into_iter().map(types::Value::Text)), read)?.collect())
            .map_err(reader.fail(Reason::StoreError))
    }

    /// `_page_rel`
    fn placed(&self, path: &str) -> String {
        let prefix = &self.view.reader.state.vault.managed_prefix;
        let path = read::py_strip(path).trim_matches('/');
        let placed = if path.contains('/') && !path.starts_with(prefix.as_str()) { format!("{prefix}{path}") } else { path.to_owned() };
        let ending = placed.get(placed.len().saturating_sub(3)..).is_some_and(|ending| ending.eq_ignore_ascii_case(".md"));
        if ending || placed.is_empty() { placed } else { placed + ".md" }
    }

    /// The links in the text of the pages, in their order.
    fn links(&mut self, batch: &mut Batch) -> Result<(), Reason> {
        let sql = format!(
            "SELECT e.source_path, e.dst_key, d.path, d.exomem_id IS NOT NULL, e.review_evidence FROM graph_edges e \
             JOIN graph_nodes d ON d.node_key = e.dst_key AND d.kind = 'file' \
             WHERE e.origin = 'wikilink' AND e.source_path IN ({}) ORDER BY e.source_path, \
             COALESCE(CAST(json_extract(e.review_evidence, '$.internal.occurrence') AS INTEGER), e.rowid), d.path, e.raw_relation",
            vec!["?"; self.from.len()].join(","),
        );
        type Columns = (String, (String, String, bool, String));
        let found: Vec<Columns> =
            self.rows(&sql, self.from.clone(), |row| Ok((row.get(0)?, (row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))))?;
        let mut speaking = Vec::with_capacity(found.len());
        for row in found {
            if self.view.pages.speaks(&row.1 .1)? {
                speaking.push(row);
            }
        }
        for (from, (node, path, identified, evidence)) in batch.bounded(speaking, self.part.caps.rows, self.all) {
            let to = self.placed(&path);
            batch.reach(&to, Some(identified));
            let mut held: serde_json::Map<String, Value> = serde_json::from_str(&evidence).map_err(|_| Reason::PageUnported)?;
            // The producer writes texts and whole numbers alone, and the store sorts the names.
            let mut shown = |name: &str| match held.remove(name) {
                None | Some(Value::Null) => Ok(None),
                Some(value @ Value::Object(_)) => records::from_value(&value).map(Some).ok_or(Reason::PageUnported),
                Some(_) => Err(Reason::PageUnported),
            };
            let Some(evidence) = shown("evidence")? else { continue };
            let internal = shown("internal")?.filter(|internal| !matches!(internal, J::Obj(entries) if entries.is_empty()));
            let authored = self.authored.writes(&from, &node, &self.part.link);
            let relation = self.part.link.clone();
            batch.push(from, Proposal { to, relation, method: WIKILINK, evidence, internal, authored });
        }
        Ok(())
    }

    /// The Sources that the headers of the pages name, and no line in their lists of relations.
    fn headers(&mut self, batch: &mut Batch) -> Result<(), Reason> {
        let config = self.view.config;
        let sql = format!(
            "SELECT e.source_path, e.dst_key, COALESCE(d.path, SUBSTR(e.dst_key, 6)) AS target, d.node_key IS NOT NULL, d.exomem_id IS NOT NULL \
             FROM graph_edges e LEFT JOIN graph_nodes d ON d.node_key = e.dst_key AND d.kind = 'file' \
             WHERE e.origin = 'frontmatter' AND e.source_anchor = ? AND e.relation_type = ? AND e.source_path IN ({}) ORDER BY e.source_path, \
             COALESCE(CAST(json_extract(e.review_evidence, '$.internal.occurrence') AS INTEGER), e.rowid), target",
            vec!["?"; self.from.len()].join(","),
        );
        let values = [&config.field, &config.sources].into_iter().chain(&self.from).cloned().collect();
        type Columns = (String, (String, String, bool, bool));
        let found: Vec<Columns> = self.rows(&sql, values, |row| Ok((row.get(0)?, (row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))))?;
        let mut speaking = Vec::with_capacity(found.len());
        for (from, row) in found {
            if self.view.pages.speaks(&row.1)? && !self.authored.names_source(&from, &row.0, config) {
                speaking.push((from, row));
            }
        }
        for (from, (node, path, exists, identified)) in batch.bounded(speaking, self.part.caps.rows, self.all) {
            let to = self.placed(&path);
            batch.reach(&to, exists.then_some(identified));
            let authored = config.source_labels.iter().any(|label| self.authored.writes(&from, &node, label));
            let evidence = J::obj([("source_path", J::str(&from)), ("field", J::str(&config.field))]);
            let relation = config.sources.clone();
            batch.push(from, Proposal { to, relation, method: FRONTMATTER_SOURCES, evidence, internal: None, authored });
        }
        Ok(())
    }

    /// The other pages whose headers name a Source that the header of the page names.
    fn shared(&mut self, batch: &mut Batch) -> Result<(), Reason> {
        let config = self.view.config;
        let sql = format!(
            "SELECT a.source_path, b.source_path, a.dst_key, d.exomem_id IS NOT NULL FROM graph_edges a \
             JOIN graph_edges b ON b.dst_key = a.dst_key AND b.source_path <> a.source_path \
             JOIN graph_nodes d ON d.node_key = ('file:' || b.source_path) \
             WHERE a.origin = 'frontmatter' AND a.source_anchor = ? AND a.relation_type = ? \
             AND b.origin = 'frontmatter' AND b.source_anchor = ? AND b.relation_type = ? \
             AND a.source_path IN ({}) ORDER BY a.source_path, b.source_path, a.dst_key",
            vec!["?"; self.from.len()].join(","),
        );
        let field = [&config.field, &config.sources];
        let values = field.into_iter().chain(field).chain(&self.from).cloned().map(types::Value::Text);
        let reader = self.view.reader;
        let failed = reader.fail(Reason::StoreError);
        let mut statement = reader.conn.prepare(&sql).map_err(&failed)?;
        let mut found = statement.query(params_from_iter(values)).map_err(&failed)?;
        // Many pages can share one Source: only the rows up to the bound of a page, and one more, are held.
        let mut rows: Vec<(String, (String, String, bool))> = Vec::new();
        let mut count = 0;
        while let Some(row) = found.next().map_err(&failed)? {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let (from, other, node): (String, String, String) =
                (|| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))().map_err(&failed)?;
            let same = rows.last().is_some_and(|(last, _)| *last == from);
            if (same && count > self.part.caps.rows)
                || !self.view.pages.speaks(node.strip_prefix("file:").unwrap_or(&node))?
                || !self.view.pages.speaks(&other)?
                || self.authored.means(&from, Some(&format!("file:{other}")), &self.part.generic)
            {
                continue;
            }
            count = if same { count + 1 } else { 1 };
            rows.push((from, (other, node, row.get(3).map_err(&failed)?)));
        }
        for (from, (other, node, identified)) in batch.bounded(rows, self.part.caps.rows, self.all) {
            let to = self.placed(&other);
            batch.reach(&to, Some(identified));
            let source = self.placed(node.strip_prefix("file:").unwrap_or(&node));
            if self.node(&source)?.is_some() {
                batch.mentioned.insert(source.clone());
            }
            let authored = self.authored.writes(&from, &format!("file:{other}"), &self.part.generic);
            let evidence = J::obj([("shared_source", J::str(&source))]);
            let relation = self.part.generic.clone();
            batch.push(from, Proposal { to, relation, method: SHARED_SOURCES, evidence, internal: None, authored });
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Each bound at its last row and one past it.
    #[test]
    fn a_bound_that_leaves_a_row_out_is_told() {
        let rows = |all: &[(&str, i64)]| all.iter().map(|(from, at)| ((*from).to_owned(), *at)).collect::<Vec<_>>();
        let held = rows(&[("a", 1), ("a", 2), ("b", 1), ("b", 2)]);
        let mut left = |most, all| {
            let mut batch = Batch::default();
            let kept = batch.bounded(held.clone(), most, all);
            (kept.into_iter().map(|(from, at)| format!("{from}{at}")).collect::<Vec<_>>().join(" "), batch.cut)
        };
        assert_eq!(left(2, 4), ("a1 a2 b1 b2".to_owned(), false));
        assert_eq!(left(1, 4), ("a1 b1".to_owned(), true));
        assert_eq!(left(2, 3), ("a1 a2 b1".to_owned(), true));
    }
}
