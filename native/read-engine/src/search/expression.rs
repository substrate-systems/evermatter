//! The filters that a caller writes as an expression (`structured_filters.compile_filter`): tests on the words that a page
//! states of itself and on whole-day ranges, joined by `$and`, `$or` and `$not`. Python answers other tests: one on a precise date,
//! a number, a null, a statement of the page or a field of the caller's own, and one that Python refuses.

use std::collections::HashSet;

use rusqlite::types::Value as Sql;
use serde_json::Value;

use crate::protocol::Reason;

use super::query::space;

mod days;

/// How `structured_filters._canonicalize_string` spells a value of a field.
#[derive(Clone, Copy)]
enum Spelled {
    Folded,
    TrimmedAndFolded,
    Trimmed,
    AsWritten,
}

/// The fields, each with the column of `pages` that holds a page's one value, the column that holds all of them as a JSON
/// list (`lexstore._PAGE_AXIS_COLUMNS`), and the spelling that both keep.
const FIELDS: [(&str, Option<&str>, &str, Spelled); 9] = [
    ("page.type", Some("page_type"), "page_type_json", Spelled::TrimmedAndFolded),
    ("page.status", Some("status"), "status_json", Spelled::TrimmedAndFolded),
    (FILE_TYPE, Some("file_type"), "file_type_json", Spelled::TrimmedAndFolded),
    ("page.capture_date_source", Some("capture_date_source"), "capture_date_source_json", Spelled::TrimmedAndFolded),
    ("page.source_kind", Some("source_kind"), "source_kind_json", Spelled::AsWritten),
    ("page.domain", Some("domain"), "domain_json", Spelled::AsWritten),
    ("page.project", None, "projects_json", Spelled::Trimmed),
    ("page.tags", None, "tags_json", Spelled::Folded),
    ("page.speakers", None, "speakers_json", Spelled::Folded),
];
const FILE_TYPE: &str = "page.file_type";

/// `structured_filters` takes four levels and 32 tests of an expression, with the caller's other filters joined to it and
/// once more with the test of a page without a project. An expression within these bounds is within those.
const LEVELS: usize = 3;
const TESTS: usize = 24;
/// `structured_filters.MAX_STRING_CODEPOINTS`, which the bytes of one value stay within here.
pub(super) const VALUE: usize = 1024;

/// An expression as conditions on a row `p` of `pages`.
#[derive(Clone, Debug, Default, PartialEq)]
pub(super) struct Expression {
    pub sql: String,
    pub values: Vec<Sql>,
    /// The bytes of its values and their number, as `Filters` counts them.
    pub written: usize,
    tests: usize,
    /// The kinds of file that each test of a page's own kind takes, where every page must pass that test.
    kinds: Vec<Vec<String>>,
}

/// Whether every page that passes must pass a test (`structured_filters.requires_one_of`). Python folds an `$or` of
/// equal tests into one, which is then a test that every page must pass.
#[derive(Clone, Copy, PartialEq)]
enum Must {
    Yes,
    No,
    OfEqualTests,
}

impl Expression {
    pub fn read(written: &Value) -> Result<Self, Reason> {
        let mut read = Self::default();
        let sql = read.object(written, 1, Must::Yes)?;
        Ok(Self { sql, ..read })
    }

    /// Whether only files of `kinds` pass.
    pub fn only(&self, kinds: &HashSet<String>) -> bool {
        self.kinds.iter().any(|asked| asked.iter().all(|kind| kinds.contains(kind)))
    }

    /// One object: a logical operator alone, or fields that must all pass.
    fn object(&mut self, written: &Value, level: usize, must: Must) -> Result<String, Reason> {
        let object = written.as_object().filter(|object| !object.is_empty() && level <= LEVELS).ok_or(UNPORTED)?;
        let alone = if object.len() == 1 { object.iter().next() } else { None };
        let (parts, joined) = match alone.map(|(name, operand)| (name.as_str(), operand)) {
            Some(("$not", operand)) => return Ok(format!("NOT {}", self.object(operand, level + 1, Must::No)?)),
            Some(("$and", operand)) => (self.children(operand, level, must)?, " AND "),
            Some(("$or", operand)) => {
                let several = operand.as_array().is_some_and(|children| children.len() > 1);
                (self.children(operand, level, if several && must == Must::Yes { Must::OfEqualTests } else { must })?, " OR ")
            }
            _ => (object.iter().map(|(field, tests)| self.field(field, tests, must)).collect::<Result<Vec<_>, _>>()?, " AND "),
        };
        Ok(format!("({})", parts.join(joined)))
    }

    fn children(&mut self, operand: &Value, level: usize, must: Must) -> Result<Vec<String>, Reason> {
        let children = operand.as_array().filter(|children| !children.is_empty()).ok_or(UNPORTED)?;
        children.iter().map(|child| self.object(child, level + 1, must)).collect()
    }

    /// The tests of one field (`structured_filters._axis_test`, `lexstore._axis_test_sql`). Each is true or false of a page
    /// that states nothing, so that `NOT` keeps the page.
    fn field(&mut self, name: &str, tests: &Value, must: Must) -> Result<String, Reason> {
        let tests = tests.as_object().filter(|tests| !tests.is_empty()).ok_or(UNPORTED)?;
        self.tests += 1;
        if self.tests > TESTS || (name == FILE_TYPE && must == Must::OfEqualTests) {
            return Err(UNPORTED);
        }
        if let Some(column) = days::column(name) { return self.day_range(column, tests); }
        let (_, one, all, spelled) = *FIELDS.iter().find(|(field, ..)| *field == name).ok_or(UNPORTED)?;
        let from = self.values.len();
        let mut parts = Vec::new();
        for (operator, operand) in tests {
            parts.push(match (operator.as_str(), one) {
                ("$exists", _) => {
                    let present = operand.as_bool().ok_or(UNPORTED)?;
                    format!("p.{all} IS {}NULL", if present { "NOT " } else { "" })
                }
                ("$in", _) => self.member(all, several(operand)?, spelled)?,
                ("$contains", None) => self.member(all, std::slice::from_ref(operand), spelled)?,
                ("$all", None) => {
                    let each = several(operand)?.iter();
                    let each = each.map(|operand| self.member(all, std::slice::from_ref(operand), spelled));
                    each.collect::<Result<Vec<_>, _>>()?.join(" AND ")
                }
                ("$contains", Some(one)) => {
                    self.value(operand, spelled)?;
                    format!("(p.{one} IS NOT NULL AND instr(p.{one}, ?) > 0 OR {})", self.member(all, std::slice::from_ref(operand), spelled)?)
                }
                ("$eq", Some(one)) => {
                    self.value(operand, spelled)?;
                    format!("(p.{one} IS NOT NULL AND p.{one} = ?)")
                }
                ("$ne", Some(one)) => {
                    self.value(operand, spelled)?;
                    format!("(p.{one} IS NOT NULL AND p.{one} <> ?)")
                }
                _ => return Err(UNPORTED),
            });
        }
        if name == FILE_TYPE && must == Must::Yes && tests.keys().all(|operator| operator == "$eq" || operator == "$in") {
            let kinds = self.values[from..].iter().filter_map(|value| if let Sql::Text(kind) = value { Some(kind.clone()) } else { None });
            self.kinds.push(kinds.collect());
        }
        Ok(parts.join(" AND "))
    }

    /// Whether a page states one of `operands` in the list `column`.
    fn member(&mut self, column: &str, operands: &[Value], spelled: Spelled) -> Result<String, Reason> {
        operands.iter().try_for_each(|operand| self.value(operand, spelled))?;
        let marks = vec!["?"; operands.len()].join(",");
        Ok(format!("EXISTS(SELECT 1 FROM json_each(p.{column}) j WHERE j.value IN ({marks}))"))
    }

    fn value(&mut self, operand: &Value, spelled: Spelled) -> Result<(), Reason> {
        let value = operand.as_str().ok_or(UNPORTED)?;
        let folds = matches!(spelled, Spelled::Folded | Spelled::TrimmedAndFolded);
        // Text in another script may fold as Python folds it and not here.
        if value.len() > VALUE || value.chars().any(char::is_control) || (folds && !value.is_ascii()) {
            return Err(UNPORTED);
        }
        self.written += value.len() + super::filters::EACH;
        let value = if matches!(spelled, Spelled::Trimmed | Spelled::TrimmedAndFolded) { value.trim_matches(space) } else { value };
        self.values.push(Sql::Text(if folds { value.to_ascii_lowercase() } else { value.to_owned() }));
        Ok(())
    }
}

/// The operands of `$in` and `$all` (`structured_filters._check_list_length`).
fn several(operand: &Value) -> Result<&[Value], Reason> {
    let operands = operand.as_array().filter(|operands| (1..=super::filters::VALUES).contains(&operands.len()));
    operands.map(Vec::as_slice).ok_or(UNPORTED)
}

const UNPORTED: Reason = Reason::ArgsUnported;

/// The name that an expression of one test gives its field, when Python knows no such field (`structured_filters._parse_field`)
/// and prints the name as it stands.
pub(super) fn unknown_field(written: &Value) -> Option<&str> {
    let object = written.as_object().filter(|object| object.len() == 1)?;
    let name = object.keys().next()?.as_str();
    let plain = !name.is_empty() && name.len() <= 64 && name.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"_-.".contains(&byte));
    // Python refuses an expression that is too long before it reads the name.
    let short = object.values().all(|tests| tests.to_string().len() <= 4 * VALUE);
    (plain && short && !name.starts_with("page.") && !name.starts_with("unit.")).then_some(name)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn texts(values: &[Sql]) -> Vec<&str> {
        values.iter().map(|value| if let Sql::Text(text) = value { text.as_str() } else { panic!("{value:?}") }).collect()
    }

    /// Catches a value bound to another test than its own, which the parity test sees only for the pairs that it draws.
    #[test]
    fn each_test_gets_its_own_value() {
        let read = Expression::read(&json!({"$or": [
            {"page.type": {"$contains": " Sight"}},
            {"$not": {"page.project": {"$in": [" Tide Pool ", "quay"]}, "page.status": {"$ne": "Draft"}}},
        ]})).unwrap();
        assert_eq!(
            read.sql,
            "(((p.page_type IS NOT NULL AND instr(p.page_type, ?) > 0 OR \
             EXISTS(SELECT 1 FROM json_each(p.page_type_json) j WHERE j.value IN (?)))) OR \
             NOT (EXISTS(SELECT 1 FROM json_each(p.projects_json) j WHERE j.value IN (?,?)) AND \
             (p.status IS NOT NULL AND p.status <> ?)))"
        );
        assert_eq!(texts(&read.values), ["sight", "sight", "Tide Pool", "quay", "draft"]);
    }

    /// Catches an expression that Python refuses, or that it reads in a way that this port does not.
    #[test]
    fn any_other_expression_is_left_to_python() {
        for written in [
            json!([]), json!({"status": {"$eq": "active"}}), json!({"page.type": "insight"}), json!({"page.type": {}}),
            json!({"page.type": {"$eq": null}}), json!({"page.type": {"$all": ["insight"]}}), json!({"page.tags": {"$eq": "kelp"}}),
            json!({"page.tags": {"$in": []}}), json!({"page.tags": {"$in": vec!["a"; 65]}}), json!({"page.tags": {"$all": vec!["a"; 65]}}),
            json!({"page.tags": {"$all": []}}), json!({"page.updated": {"$gte": "2025-01-01T00:00:00Z"}}), json!({"page.type": {"$gt": "a"}}),
            json!({"page.type": {"$eq": "stra\u{df}e"}}), json!({"page.domain": {"$eq": "a\u{0}"}}), json!({"$and": []}),
            json!({"$or": [{}]}), json!({"$and": [{"page.type": {"$eq": "a"}}], "page.type": {"$eq": "a"}}),
            json!({"page.domain": {"$eq": "a".repeat(VALUE + 1)}}), json!({"page.frontmatter:/kind": {"$eq": "a"}}),
            json!({"unit.category": {"$eq": "fact"}}),
            json!({"$not": {"$not": {"$not": {"page.type": {"$eq": "a"}}}}}),
            json!({"$or": [{"page.file_type": {"$eq": "image"}}, {"page.file_type": {"$eq": "image"}}]}),
            json!({"$and": vec![json!({"page.type": {"$eq": "a"}}); TESTS + 1]}),
        ] {
            assert_eq!(Expression::read(&written), Err(Reason::ArgsUnported), "{written}");
        }
        for most in [json!({"page.tags": {"$in": vec!["a"; 64]}}), json!({"page.tags": {"$all": vec!["a"; 64]}})] {
            assert!(Expression::read(&most).is_ok(), "{most}");
        }
    }

    /// Pictures get another weight when no other page can pass.
    #[test]
    fn a_search_is_for_pictures_only_when_a_test_that_must_pass_says_so() {
        let kinds = HashSet::from(["image".to_owned(), "video".to_owned()]);
        let only = |written: Value| Expression::read(&written).unwrap().only(&kinds);
        let pictures = json!({"page.file_type": {"$in": ["Image", "video"]}});
        assert!(only(pictures.clone()));
        assert!(only(json!({"$and": [{"page.type": {"$exists": true}}, pictures]})));
        assert!(only(json!({"$or": [pictures]})));
        assert!(!only(json!({"$not": pictures})));
        assert!(!only(json!({"page.file_type": {"$in": ["image", "pdf"]}})));
        assert!(!only(json!({"page.file_type": {"$eq": "image", "$exists": true}})));
    }

    /// A name that Python prints with a quote or a backslash of its own must not reach the worded refusal.
    #[test]
    fn a_field_is_unknown_only_by_a_plain_name() {
        assert_eq!(unknown_field(&json!({"status": "active"})), Some("status"));
        for written in [
            json!({}), json!({"page.colour": 1}), json!({"unit.colour": 1}), json!({"it's": 1}), json!({"$and": []}), json!({"": 1}),
            json!({"status": "a", "type": "b"}), json!({"status": "a".repeat(5 * VALUE)}), json!("status"),
        ] {
            assert_eq!(unknown_field(&written), None, "{written}");
        }
    }
}
