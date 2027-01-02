//! The flat query's comparisons (`query_compat`): membership by Python's `str`, text by its `lower`, and an order
//! that reads a leading number out of text. A comparison whose answer depends on the interpreter's version, or on
//! how Python prints a list or an object, has none here, and the query is refused.

use std::collections::HashSet;

use serde::Deserialize;

use crate::fold;
use crate::json::J;

/// A comparison that this port does not decide.
#[derive(Debug, PartialEq)]
pub struct Undecided;

type Decided<T> = Result<T, Undecided>;

// The closed operator set that `query_compat.OPS` declares; the name of each is its published spelling.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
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

/// `query_compat.Reading`: how one filter compares a column's values.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reading {
    /// By the number that a value holds or starts with, else as text.
    Number,
    /// As the strings they are.
    Text,
    /// As one of a fixed set. Python reads a choice so only for `eq` and `ne`.
    Choice,
}

/// One predicate with its right side read once, however many rows it meets.
#[derive(Debug)]
pub struct Filter {
    pub column: String,
    op: Op,
    reading: Reading,
    /// The right side is text, which for a choice is another text only when they are the same.
    worded: bool,
    number: Option<f64>,
    text: String,
    lowered: String,
    members: HashSet<String>,
}

impl Filter {
    pub fn new(column: String, op: Op, value: &J, reading: Reading) -> Decided<Filter> {
        let mut filter = Filter {
            column,
            op,
            reading,
            worded: matches!(value, J::Str(_)),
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
                filter.number = match reading {
                    Reading::Number => number(value)?,
                    Reading::Text => None,
                    Reading::Choice => whole_number(value)?,
                };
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
            // An empty field, by the meaning of `missing`, is neither before nor after anything.
            Op::Gt | Op::Gte | Op::Lt | Op::Lte if empty => false,
            Op::Gt | Op::Gte | Op::Lt | Op::Lte => {
                let left = if self.reading == Reading::Number { number(actual)? } else { None };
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
        if self.reading == Reading::Choice {
            // `query_compat._same_choice`.
            if shown(actual)? == self.text {
                return Ok(true);
            }
            if self.worded && matches!(actual, J::Str(_)) {
                return Ok(false);
            }
            return Ok(self.number.is_some() && self.number == whole_number(actual)?);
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
    Ok(read_number(value)?.map(|(number, _, _)| number))
}

/// The number that is all of a value.
fn whole_number(value: &J) -> Decided<Option<f64>> {
    Ok(read_number(value)?.and_then(|(number, _, whole)| whole.then_some(number)))
}

/// `query_compat._read_number`: that number, the text that follows it, and whether it is all of the value.
fn read_number(value: &J) -> Decided<Option<(f64, &str, bool)>> {
    let text = match value {
        J::Int(value) => return Ok(Some((*value as f64, "", true))),
        J::Float(value) => return Ok(Some((*value, "", true))),
        // Python raises for a whole number past the largest float.
        J::Big(_) => return Err(Undecided),
        J::Str(text) => text,
        J::Null | J::Bool(_) | J::Arr(_) | J::Obj(_) => return Ok(None),
    };
    let all = text.trim_matches(fold::is_space);
    let text = all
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
    let (found, rest) = text.split_at(text.len() - whole.len() + end);
    let plain = found == all && !grouped(found);
    found.replace(',', ".").parse().map(|number| Some((number, rest, plain))).or(Err(Undecided))
}

/// `query_compat._GROUPED` over the text of a number: 1,234 can mean 1.234 or 1234, and 0,125 only 0.125.
fn grouped(found: &str) -> bool {
    let whole = found.strip_prefix(['+', '-']).unwrap_or(found);
    whole.split_once(',').is_some_and(|(first, group)| !first.starts_with('0') && first.len() <= 3 && group.len() == 3)
}

/// `query_compat.Totalled`: the numbers that a total reads, and how many of the values it could not read whole.
#[derive(Debug, Default, PartialEq)]
pub struct Totalled {
    pub numbers: Vec<f64>,
    pub left_out: usize,
    pub in_part: usize,
}

impl Totalled {
    pub fn add(&mut self, value: &J) -> Decided<()> {
        let read = match read_number(value)? {
            // The first number of a time or a duration, such as 1:30:00, is not its amount.
            Some((_, rest, _)) if rest.strip_prefix(':').map(digits).transpose()?.is_some_and(|run| run > 0) => None,
            read => read,
        };
        match (read, value) {
            (Some((number, _, plain)), _) => {
                self.numbers.push(number);
                self.in_part += usize::from(!plain);
            }
            (None, J::Null) => {}
            (None, J::Str(text)) if text.trim_matches(fold::is_space).is_empty() => {}
            (None, _) => self.left_out += 1,
        }
        Ok(())
    }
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
        Filter::new("c".into(), op, &value, Reading::Number)?.matches(&actual)
    }

    #[test]
    fn a_choice_is_its_whole_words_or_its_number() {
        let text = J::str;
        let same = |value: J, actual: J| {
            let filter = |op| Filter::new("c".into(), op, &value, Reading::Choice).unwrap();
            let equal = filter(Op::Eq).matches(&actual).unwrap();
            assert_eq!(filter(Op::Ne).matches(&actual), Ok(!equal));
            equal
        };
        assert!(same(text("12 mm hex"), text("12 mm hex")));
        assert!(!same(text("12 mm hex"), text("12 mm torx")));
        assert!(!same(text("1.1"), text("1.10")));
        assert!(same(J::Int(1), J::Float(1.0)));
        assert!(same(text("1"), J::Float(1.0)));
        assert!(same(J::Float(10.0), text("10")));
        assert!(!same(J::Int(5), text("5 or more")));
        assert!(!same(J::Int(5), J::Null));
        assert!(same(text(""), J::Null));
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
            Filter::new("c".into(), Op::Eq, &text("007"), Reading::Text).unwrap().matches(&text("7")),
            Ok(false)
        );
    }

    #[test]
    fn an_empty_field_is_neither_before_nor_after_a_value() {
        for op in [Op::Gt, Op::Gte, Op::Lt, Op::Lte] {
            for value in [J::str("2026-12-28"), J::Int(3), J::str("m")] {
                assert_eq!(matches(op, value.clone(), J::Null), Ok(false));
                assert_eq!(matches(op, value, J::str("")), Ok(false));
            }
        }
    }

    #[test]
    fn a_total_leaves_a_clock_time_out_and_counts_what_it_reads_in_part() {
        let mut totalled = Totalled::default();
        for value in ["1:30:00", "45 min", "<5,0", "oak", " ", "5: late"] {
            totalled.add(&J::str(value)).unwrap();
        }
        totalled.add(&J::Null).unwrap();
        totalled.add(&J::Bool(true)).unwrap();
        totalled.add(&J::Int(2)).unwrap();
        assert_eq!(totalled, Totalled { numbers: vec![45.0, 5.0, 5.0, 2.0], left_out: 3, in_part: 3 });
        assert_eq!(totalled.add(&J::str("1:\u{0665}")), Err(Undecided));
    }

    #[test]
    fn a_total_counts_a_bound_and_a_comma_that_may_group_thousands_as_read_in_part() {
        for (value, in_part) in [
            ("1,234", 1), ("-12,500", 1), ("1,234,567", 1), (">= 2", 1), ("~7", 1),
            ("5,0", 0), ("1234,567", 0), ("0.125", 0), ("0,125", 0), ("-0,125", 0), (" -3 ", 0), ("1,2345", 0),
        ] {
            let mut totalled = Totalled::default();
            totalled.add(&J::str(value)).unwrap();
            assert_eq!((totalled.numbers.len(), totalled.in_part), (1, in_part), "{value}");
        }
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
