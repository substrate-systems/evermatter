//! The flat query's comparisons (`query_compat`): membership by Python's `str`, text by its `lower`, and an order
//! that reads a leading number out of text. A comparison whose answer depends on the interpreter's version, or on
//! how Python prints a list or an object, has none here, and the query is refused.

use std::collections::HashSet;

use serde::de::{Deserializer, IntoDeserializer};
use serde::Deserialize;

use crate::fold;
use crate::json::J;

/// A comparison that this port does not decide.
#[derive(Debug, PartialEq)]
pub struct Undecided;

type Decided<T> = Result<T, Undecided>;

// The closed operator set that `query_compat.OPS` declares; the name of each is its published spelling.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(remote = "Self", rename_all = "lowercase")]
pub enum Op {
    Eq,
    Ne,
    Gt,
    Gte,
    Lt,
    Lte,
    Contains,
    Icontains,
    Startswith,
    In,
    Nin,
    Exists,
    Missing,
}

impl<'de> Deserialize<'de> for Op {
    /// The name alone. The derived reader, which has this name too, also takes `{"eq": null}` for `eq`.
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Op, D::Error> {
        Op::deserialize(String::deserialize(deserializer)?.into_deserializer())
    }
}

/// One predicate with its right side read once, however many rows it meets.
#[derive(Debug)]
pub struct Filter {
    pub column: String,
    op: Op,
    /// The column is declared a string, so its values compare as text and never by a leading number.
    as_string: bool,
    number: Option<f64>,
    text: String,
    lowered: String,
    members: HashSet<String>,
}

impl Filter {
    pub fn new(column: String, op: Op, value: &J, as_string: bool) -> Decided<Filter> {
        let mut filter = Filter {
            column,
            op,
            as_string,
            number: None,
            text: String::new(),
            lowered: String::new(),
            members: HashSet::new(),
        };
        match op {
            Op::Exists | Op::Missing => {}
            Op::In | Op::Nin => {
                let values = match value {
                    J::Arr(items) => items.as_slice(),
                    single => std::slice::from_ref(single),
                };
                filter.members = values.iter().map(python_str).collect::<Decided<_>>()?;
            }
            Op::Icontains | Op::Startswith => filter.lowered = lower(&shown(value)?)?,
            Op::Contains => filter.text = shown(value)?,
            _ => {
                filter.number = if as_string { None } else { number(value)? };
                filter.text = shown(value)?;
            }
        }
        Ok(filter)
    }

    /// `query_compat.match`, for the value a row holds in this filter's column.
    pub fn matches(&self, actual: &J) -> Decided<bool> {
        let empty = matches!(actual, J::Null) || matches!(actual, J::Str(text) if text.is_empty());
        Ok(match self.op {
            Op::Exists => !empty,
            Op::Missing => empty,
            Op::In => self.members.contains(&python_str(actual)?),
            Op::Nin => !self.members.contains(&python_str(actual)?),
            Op::Contains => shown(actual)?.contains(&self.text),
            Op::Icontains => lower(&shown(actual)?)?.contains(&self.lowered),
            Op::Startswith => lower(&shown(actual)?)?.starts_with(&self.lowered),
            Op::Eq => self.equals(actual)?,
            Op::Ne => !self.equals(actual)?,
            Op::Gt | Op::Gte | Op::Lt | Op::Lte => {
                let left = if self.as_string { None } else { number(actual)? };
                let ordering = match (left, self.number) {
                    (Some(left), Some(right)) => left.partial_cmp(&right).ok_or(Undecided)?,
                    (None, None) => shown(actual)?.as_str().cmp(&self.text),
                    _ => return Ok(false),
                };
                match self.op {
                    Op::Gt => ordering.is_gt(),
                    Op::Gte => ordering.is_ge(),
                    Op::Lt => ordering.is_lt(),
                    _ => ordering.is_le(),
                }
            }
        })
    }

    fn equals(&self, actual: &J) -> Decided<bool> {
        // Python reads the row's number before it looks at the filter's, and raises for one past the largest float.
        if !self.as_string && matches!(actual, J::Big(digits) if digits.parse::<f64>().is_ok_and(f64::is_infinite)) {
            return Err(Undecided);
        }
        if let Some(right) = self.number {
            if let Some(left) = number(actual)? {
                return Ok(left == right);
            }
        }
        Ok(shown(actual)? == self.text)
    }
}

/// `query_compat.sort_key`: numbers first, then text.
#[derive(Debug, PartialEq, PartialOrd)]
pub enum SortKey {
    Number(f64),
    Text(String),
}

pub fn sort_key(value: &J) -> Decided<SortKey> {
    Ok(match number(value)? {
        Some(number) => SortKey::Number(number),
        None => SortKey::Text(shown(value)?),
    })
}

/// `str(value)`.
pub fn python_str(value: &J) -> Decided<String> {
    Ok(match value {
        J::Null => "None".to_owned(),
        J::Bool(true) => "True".to_owned(),
        J::Bool(false) => "False".to_owned(),
        J::Int(_) | J::Big(_) | J::Float(_) => value.canonical(),
        J::Str(text) => text.clone(),
        J::Arr(_) | J::Obj(_) => return Err(Undecided),
    })
}

/// A value as the text comparisons read it: an absent one is empty text.
fn shown(value: &J) -> Decided<String> {
    match value {
        J::Null => Ok(String::new()),
        _ => python_str(value),
    }
}

fn lower(text: &str) -> Decided<String> {
    fold::lower(text).ok_or(Undecided)
}

/// `query_compat.coerce_num`: a number, or the one that text starts with after a comparison sign.
pub fn number(value: &J) -> Decided<Option<f64>> {
    let text = match value {
        J::Int(value) => return Ok(Some(*value as f64)),
        J::Float(value) => return Ok(Some(*value)),
        // Python raises for a whole number past the largest float.
        J::Big(_) => return Err(Undecided),
        J::Str(text) => text,
        J::Null | J::Bool(_) | J::Arr(_) | J::Obj(_) => return Ok(None),
    };
    let text = text
        .trim_matches(fold::is_space)
        .trim_start_matches(|character| fold::is_space(character) || "<>≤≥=~".contains(character));
    if date_like(text)? || is_uuid(text) {
        return Ok(None);
    }
    let whole = text.strip_prefix(['+', '-']).unwrap_or(text);
    let mut end = digits(whole)?;
    if end == 0 {
        return Ok(None);
    }
    if let Some(fraction) = whole[end..].strip_prefix(['.', ',']) {
        let more = digits(fraction)?;
        if more > 0 {
            end += 1 + more;
        }
    }
    let found = &text[..text.len() - whole.len() + end];
    found.replace(',', ".").parse().map(Some).or(Err(Undecided))
}

/// How many digits `text` starts with. Python also reads the digits of other scripts, and this port does not.
fn digits(text: &str) -> Decided<usize> {
    let end = text
        .find(|character: char| !character.is_ascii_digit())
        .unwrap_or(text.len());
    match text[end..].chars().next() {
        Some(next) if next.is_numeric() => Err(Undecided),
        _ => Ok(end),
    }
}

/// `query_compat.DATE_LIKE`: at most four digits, `-` or `/`, and one more digit.
fn date_like(text: &str) -> Decided<bool> {
    let run = digits(text)?;
    if !(1..=4).contains(&run) {
        return Ok(false);
    }
    match text[run..].strip_prefix(['-', '/']) {
        Some(rest) => Ok(digits(rest)? > 0),
        None => Ok(false),
    }
}

fn is_uuid(text: &str) -> bool {
    text.len() == 36
        && text.bytes().enumerate().all(|(at, byte)| match at {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => byte.is_ascii_hexdigit(),
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn matches(op: Op, value: J, actual: J) -> Decided<bool> {
        Filter::new("c".into(), op, &value, false)?.matches(&actual)
    }

    #[test]
    fn text_with_a_leading_number_compares_as_that_number() {
        let text = J::str;
        assert_eq!(matches(Op::Gt, text("9"), text(">= 10,5 kg")), Ok(true));
        assert_eq!(matches(Op::Eq, J::Int(1), text("1.0")), Ok(true));
        // A date and an id start with digits and are no numbers.
        assert_eq!(matches(Op::Eq, J::Int(2026), text("2026-01-02")), Ok(false));
        assert_eq!(matches(Op::Gt, text("2026-01-01"), text("2026-01-02")), Ok(true));
        // One number against one text has no order.
        assert_eq!(matches(Op::Lte, J::Int(5), text("oak")), Ok(false));
        assert_eq!(matches(Op::Gte, J::Int(5), text("oak")), Ok(false));
        assert_eq!(
            Filter::new("c".into(), Op::Eq, &text("007"), true).unwrap().matches(&text("7")),
            Ok(false)
        );
    }

    #[test]
    fn an_operator_is_its_name() {
        let read = |text: &str| serde_json::from_str::<Op>(text).ok();
        assert_eq!(read(r#""icontains""#), Some(Op::Icontains));
        for text in [r#"{"eq": null}"#, r#""Eq""#, r#"["eq"]"#, "null", "0"] {
            assert_eq!(read(text), None, "{text}");
        }
    }

    #[test]
    fn a_number_past_the_largest_float_has_no_answer_beside_a_text() {
        let whole = |zeros: usize| J::Big(format!("1{}", "0".repeat(zeros)));
        assert_eq!(matches(Op::Eq, J::str("oak"), whole(308)), Ok(false));
        assert_eq!(matches(Op::Eq, J::str("oak"), whole(309)), Err(Undecided));
        assert_eq!(matches(Op::Ne, J::Null, whole(309)), Err(Undecided));
        assert_eq!(matches(Op::Contains, J::str("oak"), whole(309)), Ok(false));
        let text = Filter::new("c".into(), Op::Eq, &J::str("oak"), true).unwrap();
        assert_eq!(text.matches(&whole(309)), Ok(false));
    }

    #[test]
    fn membership_reads_a_value_as_python_prints_it() {
        let members = |items: Vec<J>| J::Arr(items);
        assert_eq!(matches(Op::In, members(vec![J::str("None")]), J::Null), Ok(true));
        assert_eq!(matches(Op::In, members(vec![J::str("True")]), J::Bool(true)), Ok(true));
        assert_eq!(matches(Op::In, members(vec![J::Int(1)]), J::Float(1.0)), Ok(false));
        assert_eq!(matches(Op::Nin, J::str("1.0"), J::Float(1.0)), Ok(false));
        assert_eq!(matches(Op::In, members(vec![members(vec![])]), J::Null), Err(Undecided));
    }

    #[test]
    fn digits_of_another_script_have_no_answer_here() {
        assert_eq!(matches(Op::Eq, J::Int(5), J::str("\u{0665}")), Err(Undecided));
        assert_eq!(matches(Op::Eq, J::Int(5), J::str("5 m²")), Ok(true));
    }

    #[test]
    fn numbers_sort_before_text() {
        let key = |value| sort_key(&value).unwrap();
        assert_eq!(key(J::str("10 oak")), SortKey::Number(10.0));
        assert!(key(J::Int(900)) < key(J::Null));
        assert!(key(J::Null) < key(J::str("oak")));
    }
}
