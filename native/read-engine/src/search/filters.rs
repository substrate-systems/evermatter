//! The filters on what a page states of itself: its type, projects, tags and kind of file
//! (`structured_filters._compile_shortcuts`), and the pages that pass them (`find._managed_eligible_filter_paths`).

use std::collections::{HashMap, HashSet};

use rusqlite::{params_from_iter, types::Value as Sql};
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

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
/// and refuses the search beyond that. Lists within these two bounds are within each of those.
const VALUES: usize = 64;
const TEXT: usize = 2048;

/// What the caller wrote for each of `FIELDS`.
#[derive(Debug, Default, PartialEq)]
pub struct Filters([Option<Vec<String>>; FIELDS.len()]);

/// The pages that pass the filters. A page of a Source passes with it: a lane can rank either.
pub struct Eligible {
    paths: HashSet<String>,
    /// Their rows in the index, as a JSON list.
    pub rows: String,
}

impl Eligible {
    pub fn holds(&self, path: &str) -> bool {
        self.paths.contains(path)
    }

    pub fn len(&self) -> usize {
        self.paths.len()
    }

    /// The pages of `paths` that pass the other filters too, when there are any.
    pub fn among<'p>(reader: &Reader, paths: impl Iterator<Item = &'p String>, others: Option<Eligible>) -> Result<Eligible, Reason> {
        let paths: HashSet<String> =
            paths.filter(|path| others.as_ref().is_none_or(|others| others.holds(path))).cloned().collect();
        let named = serde_json::to_string(&paths).map_err(|_| Reason::StoreError)?;
        let found: Vec<(i64, Option<String>)> = reader
            .conn
            .prepare_cached("SELECT rowid, emitted_parent_path FROM pages WHERE path IN (SELECT value FROM json_each(?))")
            .and_then(|mut statement| {
                statement.query_map([named], |row| Ok((row.get(0)?, row.get(1)?)))?.collect()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        // A page of a Source ranks for it. Python drops that place when the Source itself does not pass, and can show it
        // all the same when nothing else ranks: not ported.
        if found.iter().any(|(_, source)| source.as_ref().is_some_and(|source| !paths.contains(source))) {
            return Err(Reason::PageUnported);
        }
        let rows: Vec<i64> = found.into_iter().map(|(row, _)| row).collect();
        Ok(Eligible { paths, rows: serde_json::to_string(&rows).map_err(|_| Reason::StoreError)? })
    }
}

/// A filter's argument, its column and the values as a page's are kept.
type Test = (&'static str, &'static str, Vec<String>);

impl Filters {
    /// Takes the value of the argument `name`, which must be one of `FIELDS`.
    pub fn set(&mut self, name: &str, value: &Value) -> Result<(), Reason> {
        let at = FIELDS.iter().position(|(field, _)| *field == name).ok_or(Reason::ArgsUnported)?;
        let values = value.as_array().filter(|values| values.len() <= VALUES && self.0[at].is_none());
        let values = values.and_then(|values| values.iter().map(|value| value.as_str().map(str::to_owned)).collect());
        self.0[at] = Some(values.ok_or(Reason::ArgsUnported)?);
        let written: usize = self.0.iter().flatten().flatten().map(|value| value.len() + TEXT / 256).sum();
        self.tests().and(if written <= TEXT { Ok(()) } else { Err(Reason::ArgsUnported) })
    }

    /// Whether the caller named a project to keep the search to.
    pub fn of_projects(&self) -> bool {
        FIELDS.iter().zip(&self.0).any(|((name, _), values)| {
            *name == "projects" && values.as_ref().is_some_and(|values| !values.is_empty())
        })
    }

    /// Each filter that asks for something.
    fn tests(&self) -> Result<Vec<Test>, Reason> {
        let mut tests = Vec::new();
        for ((name, column), values) in FIELDS.iter().zip(&self.0) {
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
        self.0.iter().flatten().any(|values| !values.is_empty())
    }

    /// Whether only files of these kinds can pass (`structured_filters.requires_one_of`).
    pub fn only(&self, kinds: &HashSet<String>) -> Result<bool, Reason> {
        let tests = self.tests()?;
        Ok(tests.iter().any(|(name, _, values)| *name == "file_types" && values.iter().all(|value| kinds.contains(value))))
    }

    /// What the log of searches records of them.
    pub fn logged(&self) -> J {
        let written = |at: usize| self.0[at].as_ref().map_or(J::Null, |values| J::Arr(values.iter().map(J::str).collect()));
        J::obj([("types", written(0)), ("projects", written(1)), ("tags", written(2))])
    }

    /// The pages that pass, or None without a filter (`find._metadata_eligible_filter_paths`).
    pub fn pages(&self, reader: &Reader, pages: &Pages, scope: &str) -> Result<Option<Eligible>, Reason> {
        let tests = self.tests()?;
        if tests.is_empty() {
            return Ok(None);
        }
        let mut wanted = String::new();
        let mut values = Vec::new();
        for (name, column, held) in tests {
            let marks = vec!["?"; held.len()].join(",");
            let drops = if name == "exclude_file_types" { "NOT " } else { "" };
            wanted += &format!(" AND {drops}EXISTS(SELECT 1 FROM json_each(p.{column}) j WHERE j.value IN ({marks}))");
            values.extend(held.into_iter().map(Sql::Text));
        }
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
        Ok(Some(Eligible { paths, rows }))
    }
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
        for wrong in [json!("insight"), json!([1]), json!(["stra\u{df}e"]), json!(vec!["a"; 65]), json!(["a".repeat(2041)])] {
            assert_eq!(Filters::default().set("types", &wrong), Err(Reason::ArgsUnported), "{wrong}");
        }
        assert_eq!(filters.set("types", &json!(["fact"])), Err(Reason::ArgsUnported));
        assert_eq!(filters.set("people", &json!(["fact"])), Err(Reason::ArgsUnported));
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
