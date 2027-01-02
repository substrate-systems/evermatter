//! The filters on what a page states of itself: its type, projects, tags and kind of file
//! (`structured_filters._compile_shortcuts`), an expression beside them, and the pages that pass them all
//! (`find._managed_eligible_filter_paths`).

use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::{params_from_iter, types::Value as Sql};
use serde_json::{json, Value};

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::expression::{Expression, VALUE};
use super::pages::Pages;
use super::query::space;

/// Each shortcut, the column of `pages` holding its JSON list (`lexstore._PAGE_AXIS_COLUMNS`), and its plan field.
const FIELDS: [Axis; 5] = [
    ("types", "page_type_json", "page.type"),
    ("projects", "projects_json", "page.project"),
    ("tags", "tags_json", "page.tags"),
    ("file_types", "file_type_json", "page.file_type"),
    ("exclude_file_types", "file_type_json", "page.file_type"),
];
/// structured_filters.MAX_LIST_VALUES, before deduplication.
pub(super) const VALUES: usize = 64;
/// structured_filters.MAX_TOTAL_VALUES, across the plan.
const TOTAL_VALUES: usize = 256;
/// structured_filters.MAX_PLAN_BYTES, checked on both the input and the canonical plan.
const PLAN_BYTES: usize = 16 * 1024;
/// An expression and named unit filters only report an estimate, so leave room for their encoded forms.
const TEXT: usize = 2048;
pub(super) const EACH: usize = TEXT / TOTAL_VALUES;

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
type Axis = (&'static str, &'static str, &'static str);
type Test = (Axis, Vec<String>);

impl Filters {
    /// Takes the value of the argument `name`, which must be one of `FIELDS`.
    pub fn set(&mut self, name: &str, value: &Value) -> Result<(), Reason> {
        let at = FIELDS.iter().position(|(field, ..)| *field == name).ok_or(Reason::ArgsUnported)?;
        // public_tools._search drops a legacy options.file_types null unless the caller also set file_types.
        if name == "file_types" && value.is_null() && self.lists[at].is_none() {
            self.lists[at] = Some(Vec::new());
            return Ok(());
        }
        let values = value.as_array().filter(|values| values.len() <= VALUES && self.lists[at].is_none());
        // A Unicode scalar takes at most four UTF-8 bytes, so this also enforces Python's 4096-byte operand limit.
        let text = |value: &Value| value.as_str().filter(|value| value.chars().count() <= VALUE).map(str::to_owned);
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
        // Even with JSON escaping or case-fold expansion, this much text fits with the plan's fixed syntax.
        if written <= TEXT {
            return Ok(());
        }
        if self.expression.is_some() || self.named != 0 {
            return Err(Reason::ArgsUnported);
        }
        self.shortcut_budget()
    }

    fn shortcut_budget(&self) -> Result<(), Reason> {
        let raw: BTreeMap<_, _> = FIELDS.iter().zip(&self.lists).filter_map(|((name, ..), values)| {
            values.as_ref().filter(|values| !values.is_empty()).map(|values| (*name, values))
        }).collect();
        if raw.values().map(|values| values.len()).sum::<usize>() > TOTAL_VALUES {
            return Err(Reason::ArgsUnported);
        }
        check_plan(&raw)?;

        let mut predicates = Vec::new();
        for ((name, _, field), mut kept) in self.tests()? {
            kept.sort_unstable();
            kept.dedup();
            let predicate = json!({ field: { "$in": kept } });
            predicates.push(if name == "exclude_file_types" { json!({ "$not": predicate }) } else { predicate });
        }
        // A single predicate has no conjunction wrapper in Python's canonical plan.
        if let [predicate] = predicates.as_slice() {
            check_plan(predicate)
        } else {
            check_plan(&json!({ "$and": predicates }))
        }
    }

    /// Whether the caller named a project to keep the search to.
    pub fn of_projects(&self) -> bool {
        FIELDS.iter().zip(&self.lists).any(|((name, ..), values)| {
            *name == "projects" && values.as_ref().is_some_and(|values| !values.is_empty())
        })
    }

    /// Each list that asks for something.
    fn tests(&self) -> Result<Vec<Test>, Reason> {
        let mut tests = Vec::new();
        for (axis @ (name, ..), values) in FIELDS.iter().zip(&self.lists) {
            let Some(values) = values.as_ref().filter(|values| !values.is_empty()) else { continue };
            // `_canonicalize_string`.
            let kept = values.iter().map(|value| match *name {
                "projects" => Ok(value.trim_matches(space).to_owned()),
                "tags" => folded(value),
                _ => folded(value.trim_matches(space)),
            });
            tests.push((*axis, kept.collect::<Result<_, _>>()?));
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
        Ok(tests.iter().any(|((name, ..), values)| *name == "file_types" && values.iter().all(|value| kinds.contains(value))))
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
        for ((name, column, _), held) in self.tests()? {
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
        for ((name, ..), values) in FIELDS.iter().zip(&mut others.lists) {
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

fn check_plan(plan: &impl serde::Serialize) -> Result<(), Reason> {
    let encoded = serde_json::to_vec(plan).map_err(|_| Reason::ArgsUnported)?;
    if encoded.len() <= PLAN_BYTES { Ok(()) } else { Err(Reason::ArgsUnported) }
}

fn folded(value: &str) -> Result<String, Reason> {
    fold::casefold(value).ok_or(Reason::ArgsUnported)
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
        let kept: Vec<_> = filters.tests().unwrap().into_iter().map(|(_, values)| values.join("|")).collect();
        assert_eq!(kept, ["insight", "Tide Pool", " kelp"]);
        assert_eq!(filters.logged(), J::obj([
            ("types", J::Arr(vec![J::str(" Insight ")])),
            ("projects", J::Arr(vec![J::str(" Tide Pool\u{a0}")])),
            ("tags", J::Arr(vec![J::str(" Kelp")])),
        ]));
        let long = "a".repeat(VALUE);
        for wrong in [
            json!("insight"), json!([1]), json!(["\u{1c89}"]), json!(vec!["a"; 65]), json!([format!("{long}a")]), json!(vec![&long; 16]),
        ] {
            assert_eq!(Filters::default().set("types", &wrong), Err(Reason::ArgsUnported), "{wrong}");
        }
        assert_eq!(filters.express(&json!({"page.domain": {"$in": [long, long]}})), Err(Reason::ArgsUnported));
        assert_eq!(filters.set("types", &json!(["fact"])), Err(Reason::ArgsUnported));
        assert_eq!(filters.set("people", &json!(["fact"])), Err(Reason::ArgsUnported));
    }

    #[test]
    fn shortcut_casefold_preserves_the_spelling_rules_of_each_axis() {
        let mut filters = Filters::default();
        filters.set("types", &json!(["\u{a0}inſIGHT\u{2003}"])).unwrap();
        filters.set("tags", &json!([" Straße", "Ꮳꮃ", "İıΣς", "Cafe\u{301}"])).unwrap();
        filters.set("projects", &json!([" \u{a0}Straße "])).unwrap();
        let held: Vec<_> = filters.tests().unwrap().into_iter().map(|(_, values)| values).collect();
        assert_eq!(held, [vec!["insight"], vec!["Straße"], vec![" strasse", "ᏣᎳ", "i\u{307}ıσσ", "cafe\u{301}"]]);
    }

    #[test]
    fn shortcut_budget_counts_the_raw_and_canonical_plans_separately() {
        let mut filters = Filters::default();
        let long = "𐌀".repeat(VALUE);
        filters.set("tags", &json!([long, long])).unwrap();

        // The raw shortcut object has 13 bytes around one operand and three around each following operand.
        let tail = "y".repeat(PLAN_BYTES - 13 - 15 * (VALUE + 3));
        let mut raw = vec!["x".repeat(VALUE); 15];
        raw.push(tail);
        Filters::default().set("tags", &json!(raw)).unwrap();
        raw.last_mut().unwrap().push('y');
        assert_eq!(Filters::default().set("tags", &json!(raw)), Err(Reason::ArgsUnported));

        // This Greek letter expands from two UTF-8 bytes to six in Python's casefold.
        let folded = "ΐ".repeat(VALUE - 1);
        let canonical = json!([format!("{folded}a"), format!("{folded}b"), format!("{folded}c")]);
        assert_eq!(Filters::default().set("tags", &canonical), Err(Reason::ArgsUnported));

        let mut filters = Filters::default();
        for name in ["types", "projects", "tags", "file_types"] {
            filters.set(name, &json!(vec![""; VALUES])).unwrap();
        }
        assert_eq!(filters.set("exclude_file_types", &json!([""])), Err(Reason::ArgsUnported));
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
