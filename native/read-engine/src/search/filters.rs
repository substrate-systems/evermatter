//! The filters on what a page states of itself: its type, projects, tags and kind of file
//! (`structured_filters._compile_shortcuts`), an expression beside them, and the pages that pass them all
//! (`find._managed_eligible_filter_paths`).

use std::collections::{HashMap, HashSet};

use rusqlite::{params_from_iter, types::Value as Sql};
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::expression::{Expression, VALUE};
use super::pages::Pages;
use super::query::space;

/// The arguments that filter, each with the column of `pages` that holds a page's values as a JSON list
/// (`lexstore._PAGE_AXIS_COLUMNS`).
const FIELDS: [(&str, &str); 5] = [
    ("types", "page_type_json"),
    ("projects", "projects_json"),
    ("tags", "tags_json"),
    ("file_types", "file_type_json"),
    ("exclude_file_types", "file_type_json"),
];
/// `structured_filters` takes 64 values in one list and 256 in all, 1024 characters in a value and 16 KiB in a plan,
/// and refuses the search beyond that. It counts each value that the caller wrote, also one that he repeats, and the names
/// of categories and kinds with them. Lists within these two bounds are within each of those.
pub(super) const VALUES: usize = 64;
const TEXT: usize = 2048;
/// The bytes that each value counts beside its own, which keeps the number of all values within Python's.
pub(super) const EACH: usize = TEXT / 256;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Filters {
    /// What the caller wrote for each of `FIELDS`.
    lists: [Option<Vec<String>>; FIELDS.len()],
    expression: Option<Expression>,
    /// How many names of categories and kinds he gives beside them.
    named: usize,
}

/// The pages that pass the filters. A page of a Source passes with it: a lane can rank either.
pub struct Eligible {
    paths: HashSet<String>,
    /// Their rows in the index, as a JSON list.
    pub rows: String,
}

impl Eligible {
    pub(super) fn keyed(paths: HashSet<String>, rows: Vec<i64>) -> Result<Self, Reason> {
        let rows = serde_json::to_string(&rows).map_err(|_| Reason::StoreError)?;
        Ok(Self { paths, rows })
    }

    pub fn holds(&self, path: &str) -> bool {
        self.paths.contains(path)
    }

    pub fn len(&self) -> usize {
        self.paths.len()
    }
}

/// A filter's argument, its column and the values as a page's are kept.
type Test = (&'static str, &'static str, Vec<String>);

impl Filters {
    /// Takes the value of the argument `name`, which must be one of `FIELDS`.
    pub fn set(&mut self, name: &str, value: &Value) -> Result<(), Reason> {
        let at = FIELDS.iter().position(|(field, _)| *field == name).ok_or(Reason::ArgsUnported)?;
        let values = value.as_array().filter(|values| values.len() <= VALUES && self.lists[at].is_none());
        let text = |value: &Value| value.as_str().filter(|value| value.len() <= VALUE).map(str::to_owned);
        let values = values.and_then(|values| values.iter().map(text).collect());
        self.lists[at] = Some(values.ok_or(Reason::ArgsUnported)?);
        self.tests().and(self.within())
    }

    /// Takes the expression of the argument `filters`.
    pub fn express(&mut self, written: &Value) -> Result<(), Reason> {
        self.expression = Some(Expression::read(written)?);
        self.within()
    }

    /// Takes `names` more of categories or kinds. Another reader bounds the length of each.
    pub fn beside(&mut self, names: usize) -> Result<(), Reason> {
        self.named += names;
        self.within()
    }

    fn within(&self) -> Result<(), Reason> {
        let listed: usize = self.lists.iter().flatten().flatten().map(|value| value.len() + EACH).sum();
        let written = listed + self.named * EACH + self.expression.as_ref().map_or(0, |expression| expression.written);
        if written <= TEXT { Ok(()) } else { Err(Reason::ArgsUnported) }
    }

    /// Whether the caller named a project to keep the search to.
    pub fn of_projects(&self) -> bool {
        FIELDS.iter().zip(&self.lists).any(|((name, _), values)| {
            *name == "projects" && values.as_ref().is_some_and(|values| !values.is_empty())
        })
    }

    /// Each list that asks for something.
    fn tests(&self) -> Result<Vec<Test>, Reason> {
        let mut tests = Vec::new();
        for ((name, column), values) in FIELDS.iter().zip(&self.lists) {
            let Some(values) = values.as_ref().filter(|values| !values.is_empty()) else { continue };
            // `_canonicalize_string`.
            let kept = values.iter().map(|value| match *name {
                "projects" => Ok(value.trim_matches(space).to_owned()),
                // Text in another script may fold as Python folds it and not here.
                _ if !value.is_ascii() => Err(Reason::ArgsUnported),
                "tags" => Ok(value.to_ascii_lowercase()),
                _ => Ok(value.trim_matches(space).to_ascii_lowercase()),
            });
            tests.push((*name, *column, kept.collect::<Result<_, _>>()?));
        }
        Ok(tests)
    }

    /// Whether any filter asks for something. An empty list asks for nothing.
    pub fn any(&self) -> bool {
        self.expression.is_some() || self.lists.iter().flatten().any(|values| !values.is_empty())
    }

    /// Whether only files of these kinds can pass (`structured_filters.requires_one_of`).
    pub fn only(&self, kinds: &HashSet<String>) -> Result<bool, Reason> {
        if self.expression.as_ref().is_some_and(|expression| expression.only(kinds)) {
            return Ok(true);
        }
        let tests = self.tests()?;
        Ok(tests.iter().any(|(name, _, values)| *name == "file_types" && values.iter().all(|value| kinds.contains(value))))
    }

    /// What the log of searches records of them, which is nothing of an expression.
    pub fn logged(&self) -> J {
        let written = |at: usize| self.lists[at].as_ref().map_or(J::Null, |values| J::Arr(values.iter().map(J::str).collect()));
        J::obj([("types", written(0)), ("projects", written(1)), ("tags", written(2))])
    }

    /// Unit shortcuts test a unit's own parent, even when a page lane would rank it for a Source.
    pub fn parent(&self, reader: &Reader, path: &str, unfiled: bool) -> Result<bool, Reason> {
        let (wanted, others) = if unfiled { self.unfiled()? } else { self.wanted()? };
        let values = std::iter::once(Sql::Text(path.to_owned())).chain(others);
        let sql = format!("SELECT 1 FROM pages p WHERE p.path = ?{wanted}");
        let mut stmt = reader.conn.prepare_cached(&sql).map_err(reader.fail(Reason::StoreError))?;
        stmt.exists(params_from_iter(values)).map_err(reader.fail(Reason::StoreError))
    }

    /// What a row `p` of `pages` must hold to pass, as conditions that each start with AND, and their values.
    pub fn wanted(&self) -> Result<(String, Vec<Sql>), Reason> {
        let mut wanted = String::new();
        let mut values = Vec::new();
        for (name, column, held) in self.tests()? {
            let marks = vec!["?"; held.len()].join(",");
            let drops = if name == "exclude_file_types" { "NOT " } else { "" };
            wanted += &format!(" AND {drops}EXISTS(SELECT 1 FROM json_each(p.{column}) j WHERE j.value IN ({marks}))");
            values.extend(held.into_iter().map(Sql::Text));
        }
        if let Some(expression) = &self.expression {
            wanted += &format!(" AND {}", expression.sql);
            values.extend(expression.values.iter().cloned());
        }
        Ok((wanted, values))
    }

    /// The pages that pass, or None without a filter (`find._metadata_eligible_filter_paths`).
    pub fn pages(&self, reader: &Reader, pages: &Pages, scope: &str) -> Result<Option<Eligible>, Reason> {
        let (wanted, values) = self.wanted()?;
        if wanted.is_empty() {
            return Ok(None);
        }
        passing(reader, pages, scope, &wanted, values).map(Some)
    }

    /// `wanted` of a page that belongs to no project and passes every other filter.
    pub fn unfiled(&self) -> Result<(String, Vec<Sql>), Reason> {
        let mut others = self.clone();
        for ((name, _), values) in FIELDS.iter().zip(&mut others.lists) {
            if *name == "projects" {
                *values = None;
            }
        }
        let (wanted, values) = others.wanted()?;
        Ok((format!(" AND p.projects_json IS NULL{wanted}"), values))
    }

    /// The pages that pass every other filter and belong to no project.
    pub fn unfiled_pages(&self, reader: &Reader, pages: &Pages, scope: &str) -> Result<Eligible, Reason> {
        let (wanted, values) = self.unfiled()?;
        passing(reader, pages, scope, &wanted, values)
    }
}

/// The pages of which `wanted` holds, each with the pages of its own.
fn passing(reader: &Reader, pages: &Pages, scope: &str, wanted: &str, values: Vec<Sql>) -> Result<Eligible, Reason> {
    // A page that ranks as its Source is judged by that Source, so the pages of each Source that passes join.
    let sql = format!(
        "WITH passed AS MATERIALIZED (SELECT p.path FROM pages p WHERE p.{scope} = 1{wanted}) \
         SELECT p.rowid, p.path, p.path IN (SELECT path FROM passed), \
         (SELECT s.path FROM pages s WHERE s.path = p.emitted_parent_path AND s.eligibility_view_json IS NOT NULL) \
         FROM pages p WHERE p.{scope} = 1 AND p.eligibility_view_json IS NOT NULL AND \
         (p.path IN (SELECT path FROM passed) OR p.emitted_parent_path IN (SELECT path FROM passed))"
    );
    type Found = (i64, String, bool, Option<String>);
    let found: Vec<Found> = reader
        .conn
        .prepare(&sql)
        .and_then(|mut statement| {
            let rows = statement.query_map(params_from_iter(values), |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
            })?;
            rows.collect()
        })
        .map_err(reader.fail(Reason::StoreError))?;
    let passed: HashMap<&str, i64> =
        found.iter().filter(|(_, _, own, _)| *own).map(|(row, path, ..)| (path.as_str(), *row)).collect();
    let (mut paths, mut rows) = (HashSet::new(), HashSet::new());
    for (row, path, _, source) in &found {
        pages.recalled_in(path, true)?;
        if !pages.admissible(path)? {
            continue;
        }
        // Python asks the vault's own rules about a Source that this search cannot reach.
        if source.as_deref().map_or(Ok(false), |source| pages.recalled(source).map(|held| !held))? {
            return Err(Reason::PageUnported);
        }
        let shown = source.as_deref().unwrap_or(path);
        if let Some(shown_row) = passed.get(shown) {
            paths.extend([path.clone(), shown.to_owned()]);
            rows.extend([*row, *shown_row]);
        }
    }
    let rows = serde_json::to_string(&rows).map_err(|_| Reason::StoreError)?;
    Ok(Eligible { paths, rows })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A value compared as the caller typed it finds none of the pages that Python finds, and a value folded by this
    /// engine's own rule could find others.
    #[test]
    fn a_value_is_compared_as_a_page_keeps_it() {
        let mut filters = Filters::default();
        filters.set("types", &json!([" Insight "])).unwrap();
        filters.set("projects", &json!([" Tide Pool\u{a0}"])).unwrap();
        filters.set("tags", &json!([" Kelp"])).unwrap();
        filters.set("exclude_file_types", &json!([])).unwrap();
        let kept: Vec<_> = filters.tests().unwrap().into_iter().map(|(_, _, values)| values.join("|")).collect();
        assert_eq!(kept, ["insight", "Tide Pool", " kelp"]);
        assert_eq!(filters.logged(), J::obj([
            ("types", J::Arr(vec![J::str(" Insight ")])),
            ("projects", J::Arr(vec![J::str(" Tide Pool\u{a0}")])),
            ("tags", J::Arr(vec![J::str(" Kelp")])),
        ]));
        let long = "a".repeat(VALUE);
        for wrong in [
            json!("insight"), json!([1]), json!(["stra\u{df}e"]), json!(vec!["a"; 65]), json!([format!("{long}a")]), json!([long, long]),
        ] {
            assert_eq!(Filters::default().set("types", &wrong), Err(Reason::ArgsUnported), "{wrong}");
        }
        assert_eq!(filters.express(&json!({"page.domain": {"$in": [long, long]}})), Err(Reason::ArgsUnported));
        assert_eq!(filters.set("types", &json!(["fact"])), Err(Reason::ArgsUnported));
        assert_eq!(filters.set("people", &json!(["fact"])), Err(Reason::ArgsUnported));
    }

    /// Catches a search that Python refuses for the number of its values, of which no single list has too many.
    #[test]
    fn the_names_of_categories_and_kinds_count_among_all_values() {
        let mut filters = Filters::default();
        for name in ["types", "projects", "tags"] {
            filters.set(name, &json!(vec![""; VALUES])).unwrap();
        }
        filters.beside(VALUES).unwrap();
        assert_eq!(filters.beside(1), Err(Reason::ArgsUnported));
        // The order in which the arguments are read changes nothing.
        let mut filters = Filters::default();
        filters.beside(VALUES + 1).unwrap();
        filters.express(&json!({"page.domain": {"$in": vec![""; VALUES]}})).unwrap();
        filters.set("types", &json!(vec![""; VALUES])).unwrap();
        assert_eq!(filters.set("tags", &json!(vec![""; VALUES])), Err(Reason::ArgsUnported));
    }

    /// Pictures get another weight and no level of chance when the caller asks for nothing else.
    #[test]
    fn a_search_is_for_pictures_only_when_every_kind_is_one() {
        let kinds = HashSet::from(["image".to_owned(), "video".to_owned()]);
        let only = |name: &str, value: Value| {
            let mut filters = Filters::default();
            filters.set(name, &value).unwrap();
            filters.only(&kinds).unwrap()
        };
        assert!(only("file_types", json!(["Image", "video"])));
        assert!(!only("file_types", json!(["image", "pdf"])));
        assert!(!only("file_types", json!([])) && !only("exclude_file_types", json!(["image"])));
    }
}
