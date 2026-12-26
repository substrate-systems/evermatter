//! The rows of a JSON file (`query_data.load_rows_bytes`), and the filters, the order and the page that every kind of file
//! shares (`evaluate_rows`, `present_rows`).

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use serde_json::Value;

use super::{Args, State};
use crate::filters::{self, Filter, Op, Undecided};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::recall::spell;
use crate::records::from_value;
use crate::store::Window;

/// One record. A row of a CSV file may be longer than the header: Python then keeps the rest under the key `None`, which
/// no column names and which the worker's MCP library writes as `"None"`.
#[derive(Debug, PartialEq)]
pub(super) struct Row {
    pub fields: Fields,
    pub rest: Option<J>,
}

#[derive(Debug, PartialEq)]
pub(super) enum Fields {
    /// A JSON row, which is an object.
    Own(J),
    /// A CSV row: one value for each name, and no name twice.
    Shared { names: Rc<[String]>, values: Vec<J> },
}

/// A parsed file (`load_rows_bytes`).
#[derive(Debug)]
pub(super) struct Table {
    pub format: &'static str,
    pub rows: Vec<Row>,
    /// None is Python's key `None`.
    pub columns: Vec<Option<String>>,
    pub warnings: Vec<String>,
    pub kind: &'static str,
    pub record_path: Option<String>,
}

/// More values than this in one file are left to Python: each takes far more room here than in the file.
pub(super) const MOST_VALUES: usize = 4_000_000;
/// The deepest JSON that this port reads. Python's own bound is another one, so deeper JSON is refused.
const MOST_DEEP: usize = 100;
/// Python converts no whole number of more digits (`sys.get_int_max_str_digits`).
const MOST_DIGITS: usize = 4300;
/// The window's stop is looked at after this many rows.
pub(super) const ROWS_PER_CHECK: usize = 256;

/// A value of the file that this port cannot read or compare as Python does.
pub(super) fn undecided(_: Undecided) -> Reason {
    Reason::PageUnported
}

/// A JSON file.
pub(super) fn json(bytes: &[u8], record_path: Option<&str>, state: &State) -> Result<Table, Reason> {
    let text = std::str::from_utf8(bytes).map_err(|_| Reason::ArgsUnported)?;
    let mut document = parse(text).ok_or(Reason::PageUnported)?;
    let mut warnings = Vec::new();
    let (rows, kind, record_path) = if let Some(record_path) = record_path {
        match field_mut(&mut document, record_path).map_err(undecided)? {
            Some(J::Arr(rows)) => (std::mem::take(rows), "json_array", Some(record_path.to_owned())),
            _ => return Err(Reason::ArgsUnported),
        }
    } else {
        match document {
            J::Arr(rows) => (rows, "json_array", None),
            J::Obj(mut entries) => {
                let held = |name: &String| {
                    entries.iter().position(|(key, value)| key == name && matches!(value, J::Arr(_)))
                };
                match state.record_keys.iter().find_map(|name| held(name).map(|at| (name, at))) {
                    Some((name, at)) => {
                        warnings.push(format!("auto-detected record array at top-level key {}", repr(&J::str(name))?));
                        let J::Arr(rows) = entries.swap_remove(at).1 else { unreachable!("the value is an array") };
                        (rows, "json_array", Some(name.clone()))
                    }
                    None => {
                        warnings.push("JSON root is an object with no obvious array; treated as a single row".into());
                        (vec![J::Obj(entries)], "json_object", None)
                    }
                }
            }
            _ => return Err(Reason::ArgsUnported),
        }
    };
    if rows.len() > state.limits.parsed_rows {
        return Err(Reason::ArgsUnported);
    }
    let rows: Vec<Row> = rows
        .into_iter()
        .map(|row| match row {
            J::Obj(_) => Row { fields: Fields::Own(row), rest: None },
            single => Row { fields: Fields::Own(J::obj([("value", single)])), rest: None },
        })
        .collect();
    let columns = infer(&rows, state.limits.inference_rows);
    Ok(Table { format: "json", rows, columns, warnings, kind, record_path })
}

/// `_infer_columns`: the keys of the first rows, each where it first stands.
pub(super) fn infer(rows: &[Row], most: usize) -> Vec<Option<String>> {
    let mut seen = HashSet::new();
    let mut columns = Vec::new();
    for row in &rows[..rows.len().min(most)] {
        for key in row.names().into_iter().map(Some).chain(row.rest.iter().map(|_| None)) {
            if seen.insert(key) {
                columns.push(key.map(str::to_owned));
            }
        }
    }
    columns
}

/// `json.loads`, or none for a text that it refuses or that this port does not hold exactly: `NaN`, `Infinity`, a float
/// past the largest one, a lone surrogate, and JSON of more values or a deeper one than the bounds above.
pub(crate) fn parse(text: &str) -> Option<J> {
    let mut parser = Parser { text, at: 0, values: 0 };
    let value = parser.value(0)?;
    parser.space();
    (parser.at == text.len()).then_some(value)
}

struct Parser<'a> {
    text: &'a str,
    at: usize,
    values: usize,
}

impl Parser<'_> {
    fn next(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn space(&mut self) {
        while matches!(self.next(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn eat(&mut self, token: &str) -> bool {
        let found = self.text.as_bytes()[self.at..].starts_with(token.as_bytes());
        if found {
            self.at += token.len();
        }
        found
    }

    fn value(&mut self, depth: usize) -> Option<J> {
        self.values += 1;
        if depth > MOST_DEEP || self.values > MOST_VALUES {
            return None;
        }
        self.space();
        match self.next()? {
            b'n' => self.eat("null").then_some(J::Null),
            b't' => self.eat("true").then_some(J::Bool(true)),
            b'f' => self.eat("false").then_some(J::Bool(false)),
            b'"' => self.string().map(J::Str),
            b'[' => self.array(depth),
            b'{' => self.object(depth),
            _ => self.number(),
        }
    }

    /// A string, which `serde_json` reads as Python does: both refuse a control character and an unknown escape, and
    /// `serde_json` refuses a lone surrogate too.
    fn string(&mut self) -> Option<String> {
        let rest = &self.text.as_bytes()[self.at..];
        let mut end = 1;
        while *rest.get(end)? != b'"' {
            end += if rest[end] == b'\\' { 2 } else { 1 };
        }
        let text = serde_json::from_slice(&rest[..=end]).ok()?;
        self.at += end + 1;
        Some(text)
    }

    fn digits(&mut self) -> usize {
        let from = self.at;
        while self.next().is_some_and(|byte| byte.is_ascii_digit()) {
            self.at += 1;
        }
        self.at - from
    }

    fn number(&mut self) -> Option<J> {
        let from = self.at;
        self.eat("-");
        let zero = self.next() == Some(b'0');
        let digits = self.digits();
        if digits == 0 || (zero && digits > 1) {
            return None;
        }
        let whole = self.at;
        if self.eat(".") && self.digits() == 0 {
            return None;
        }
        if self.eat("e") || self.eat("E") {
            let _ = self.eat("+") || self.eat("-");
            if self.digits() == 0 {
                return None;
            }
        }
        let text = &self.text[from..self.at];
        if self.at > whole {
            return text.parse().ok().filter(|value: &f64| value.is_finite() && spelled(*value)).map(J::Float);
        }
        match text.parse() {
            Ok(value) => Some(J::Int(value)),
            Err(_) => (digits <= MOST_DIGITS).then(|| J::Big(text.to_owned())),
        }
    }

    fn array(&mut self, depth: usize) -> Option<J> {
        self.at += 1;
        let mut items = Vec::new();
        self.space();
        if self.eat("]") {
            return Some(J::Arr(items));
        }
        loop {
            items.push(self.value(depth + 1)?);
            self.space();
            if self.eat("]") {
                return Some(J::Arr(items));
            }
            if !self.eat(",") {
                return None;
            }
        }
    }

    /// Of two equal keys Python keeps the last value, at the place of the first.
    fn object(&mut self, depth: usize) -> Option<J> {
        /// Up to this many keys are looked through one by one.
        const FEW: usize = 16;
        self.at += 1;
        let mut entries: Vec<(String, J)> = Vec::new();
        let mut places: HashMap<String, usize> = HashMap::new();
        self.space();
        if self.eat("}") {
            return Some(J::Obj(entries));
        }
        loop {
            self.space();
            if self.next() != Some(b'"') {
                return None;
            }
            let key = self.string()?;
            self.space();
            if !self.eat(":") {
                return None;
            }
            let value = self.value(depth + 1)?;
            if entries.len() == FEW && places.is_empty() {
                places = entries.iter().enumerate().map(|(at, (key, _))| (key.clone(), at)).collect();
            }
            let place = if entries.len() < FEW {
                entries.iter().position(|(held, _)| *held == key)
            } else {
                places.get(&key).copied()
            };
            match place {
                Some(at) => entries[at].1 = value,
                None => {
                    if entries.len() >= FEW {
                        places.insert(key.clone(), entries.len());
                    }
                    entries.push((key, value));
                }
            }
            self.space();
            if self.eat("}") {
                return Some(J::Obj(entries));
            }
            if !self.eat(",") {
                return None;
            }
        }
    }
}

/// `query_compat.get_field`: a name without a dot is a key, and one with a dot leads through objects by key and through
/// lists by number, even where a key with that dot is there.
pub(super) fn field<'a>(value: &'a J, name: &str) -> Result<&'a J, Undecided> {
    let mut at = value;
    for part in name.split('.') {
        at = match at {
            J::Obj(_) => at.get(part).unwrap_or(&J::Null),
            J::Arr(items) => match index(part, items.len())? {
                Some(index) => &items[index],
                None => return Ok(&J::Null),
            },
            _ => return Ok(&J::Null),
        };
    }
    Ok(at)
}

fn field_mut<'a>(value: &'a mut J, name: &str) -> Result<Option<&'a mut J>, Undecided> {
    let mut at = value;
    for part in name.split('.') {
        let next = match at {
            J::Obj(entries) => entries.iter_mut().find(|(key, _)| key == part).map(|(_, value)| value),
            J::Arr(items) => index(part, items.len())?.map(|index| &mut items[index]),
            _ => None,
        };
        match next {
            Some(next) => at = next,
            None => return Ok(None),
        }
    }
    Ok(Some(at))
}

/// The place that `int(part)` names in a list of `length`. Python takes spaces around the digits, a sign and single
/// underscores between them, and counts a negative number from the end. It takes other scripts' digits too, which this
/// port does not.
fn index(part: &str, length: usize) -> Result<Option<usize>, Undecided> {
    let unlike = |character: char| match character {
        // `int` takes these as spaces only beside a character that is not ASCII.
        '\u{1c}'..='\u{1f}' => true,
        _ => !character.is_ascii() && (character.is_numeric() || character.is_whitespace() || !fold::settled(character)),
    };
    if part.chars().any(unlike) {
        return Err(Undecided);
    }
    let text = part.trim_matches(fold::is_space);
    let (negative, digits) = match text.strip_prefix('-') {
        Some(digits) => (true, digits),
        None => (false, text.strip_prefix('+').unwrap_or(text)),
    };
    let whole = digits.split('_').all(|run| !run.is_empty() && run.bytes().all(|byte| byte.is_ascii_digit()));
    if !whole {
        return Ok(None);
    }
    // A number that is too long to parse is past the end of every list.
    let Ok(number) = digits.replace('_', "").parse::<usize>() else { return Ok(None) };
    Ok(if negative && number > 0 { length.checked_sub(number) } else { Some(number).filter(|number| *number < length) })
}

/// Python's `repr`.
pub(crate) fn repr(value: &J) -> Result<String, Reason> {
    let mut out = String::new();
    spell(value, &mut out).map_err(|_| Reason::PageUnported)?;
    Ok(out)
}

/// A value for `filters`, which leaves a list and an object undecided. Each comparison reads them by their `str` alone, and
/// that text starts with a bracket, so it is no number, no date and never empty.
pub(super) fn flat(value: &J) -> Result<Cow<'_, J>, Reason> {
    match value {
        J::Arr(_) | J::Obj(_) => Ok(Cow::Owned(J::Str(repr(value)?))),
        _ => Ok(Cow::Borrowed(value)),
    }
}

/// `str(value)`.
pub(super) fn text(value: &J) -> Result<String, Reason> {
    filters::python_str(&*flat(value)?).map_err(undecided)
}

/// `json.dumps(value, ensure_ascii=False)`, with sorted keys for one that is a key itself.
pub(super) fn dumps(value: &J, sorted: bool, out: &mut String) {
    let mut listed = |marks: [char; 2], length: usize, item: &mut dyn FnMut(usize, &mut String)| {
        out.push(marks[0]);
        for at in 0..length {
            out.push_str(if at == 0 { "" } else { ", " });
            item(at, out);
        }
        out.push(marks[1]);
    };
    match value {
        J::Arr(items) => listed(['[', ']'], items.len(), &mut |at, out| dumps(&items[at], sorted, out)),
        J::Obj(entries) => {
            let mut entries: Vec<&(String, J)> = entries.iter().collect();
            if sorted {
                entries.sort_by(|left, right| left.0.cmp(&right.0));
            }
            listed(['{', '}'], entries.len(), &mut |at, out| {
                J::str(entries[at].0.as_str()).write_compact(out, false);
                out.push_str(": ");
                dumps(&entries[at].1, sorted, out);
            });
        }
        single => single.write_compact(out, false),
    }
}

/// How many bytes `json.dumps(value, ensure_ascii=False, separators=(",", ":"))` takes.
pub(super) fn size(value: &J) -> usize {
    let mut out = String::new();
    value.write_compact(&mut out, false);
    out.len()
}

impl Row {
    fn names(&self) -> Vec<&str> {
        match &self.fields {
            Fields::Own(J::Obj(entries)) => entries.iter().map(|(name, _)| name.as_str()).collect(),
            Fields::Own(_) => Vec::new(),
            Fields::Shared { names, .. } => names.iter().map(String::as_str).collect(),
        }
    }

    /// `field` over the row.
    pub(super) fn field(&self, name: &str) -> Result<&J, Undecided> {
        match &self.fields {
            Fields::Own(fields) => field(fields, name),
            Fields::Shared { names, values } => {
                let (key, below) = name.split_once('.').map_or((name, None), |(key, below)| (key, Some(below)));
                let value = names.iter().position(|held| held == key).map_or(&J::Null, |at| &values[at]);
                below.map_or(Ok(value), |below| field(value, below))
            }
        }
    }

    /// The row as JSON shows it.
    pub(super) fn shown(&self) -> Result<J, Reason> {
        const REST: &str = "None";
        let mut shown = match &self.fields {
            Fields::Own(fields) => fields.clone(),
            Fields::Shared { names, values } => J::Obj(names.iter().cloned().zip(values.iter().cloned()).collect()),
        };
        if let (J::Obj(entries), Some(rest)) = (&mut shown, &self.rest) {
            // The library writes both keys, and a reader keeps one of them.
            if entries.iter().any(|(name, _)| name == REST) {
                return Err(Reason::PageUnported);
            }
            entries.push((REST.to_owned(), rest.clone()));
        }
        Ok(shown)
    }
}

/// The filters of the call, then its date bounds.
pub(super) fn filters_of(
    args: &Args, date_column: Option<&str>, default_operator: Op,
) -> Result<Vec<Filter>, Reason> {
    let mut filters = Vec::new();
    for given in &args.filters {
        let given = given.as_object().ok_or(Reason::ArgsUnported)?;
        let column = given.get("column").and_then(Value::as_str).filter(|column| !column.is_empty());
        let op = match given.get("op") {
            Some(op) => serde_json::from_value(op.clone()).map_err(|_| Reason::ArgsUnported)?,
            None => default_operator,
        };
        let value = match given.get("value") {
            Some(value) if readable(value) => from_value(value).ok_or(Reason::ArgsUnported)?,
            Some(_) => return Err(Reason::ArgsUnported),
            None => J::Null,
        };
        filters.push(filter(column.ok_or(Reason::ArgsUnported)?, op, &value)?);
    }
    if let Some(column) = date_column {
        for (op, bound) in [(Op::Gte, &args.date_from), (Op::Lte, &args.date_to)] {
            if let Some(bound) = bound {
                filters.push(filter(column, op, &J::str(bound.as_str()))?);
            }
        }
    }
    Ok(filters)
}

/// Whether Rust writes `value` as Python does. Two shortest texts can be as near to a value: Python takes the one with
/// an even last digit, as the exact form of Rust does, and the shortest form of Rust takes the other.
pub(super) fn spelled(value: f64) -> bool {
    let short = format!("{value:e}");
    let digits = short.bytes().take_while(|byte| *byte != b'e').filter(u8::is_ascii_digit).count();
    format!("{value:.0$e}", digits.saturating_sub(1)) == short
}

/// Whether the text of the value is the one that Python had: the frame sorts the keys of an object, and the text of
/// one with two keys shows their order.
fn readable(value: &Value) -> bool {
    match value {
        Value::Number(number) if !number.is_i64() => number.as_f64().is_some_and(spelled),
        Value::Array(items) => items.iter().all(readable),
        Value::Object(entries) => entries.len() < 2 && entries.values().all(readable),
        _ => true,
    }
}

fn filter(column: &str, op: Op, value: &J) -> Result<Filter, Reason> {
    let value = match (op, value) {
        // Membership takes the items of a list one by one.
        (Op::In | Op::Nin, J::Arr(items)) => {
            Cow::Owned(J::Arr(items.iter().map(|item| flat(item).map(Cow::into_owned)).collect::<Result<_, _>>()?))
        }
        _ => flat(value)?,
    };
    Filter::new(column.to_owned(), op, &value, false).map_err(|_| Reason::ArgsUnported)
}

/// The rows that every filter takes, each with its place in the file. A row that one filter leaves out meets no later one.
pub(super) fn select<'a>(
    rows: &'a [Row], filters: &[Filter], window: &Window,
) -> Result<Vec<(usize, &'a Row)>, Reason> {
    let mut matched = Vec::new();
    let mut compared = 0;
    'rows: for (at, row) in rows.iter().enumerate() {
        if at % ROWS_PER_CHECK == 0 {
            window.check()?;
        }
        for filter in filters {
            compared += 1;
            if compared >= ROWS_PER_CHECK {
                window.check()?;
                compared = 0;
            }
            let value = flat(row.field(&filter.column).map_err(undecided)?)?;
            if !filter.matches(&value).map_err(undecided)? {
                continue 'rows;
            }
        }
        matched.push((at, row));
    }
    Ok(matched)
}

/// `sort_key` over a column. The sort is stable, and rows alike keep their order when it is reversed.
pub(super) fn order<'a>(
    matched: Vec<(usize, &'a Row)>, column: &str, descending: bool,
) -> Result<Vec<(usize, &'a Row)>, Reason> {
    let mut keyed = matched
        .into_iter()
        .map(|(at, row)| {
            let value = flat(row.field(column).map_err(undecided)?)?;
            Ok((filters::sort_key(&value).map_err(undecided)?, (at, row)))
        })
        .collect::<Result<Vec<_>, Reason>>()?;
    // No key is NaN, so each two of them have an order.
    keyed.sort_by(|(left, _), (right, _)| {
        let ordering = left.partial_cmp(right).unwrap_or(std::cmp::Ordering::Equal);
        if descending { ordering.reverse() } else { ordering }
    });
    Ok(keyed.into_iter().map(|(_, row)| row).collect())
}

/// `{column: get_field(row, column) for column in columns}`. No name comes twice in `columns`.
pub(super) fn projected(row: &Row, columns: &[&String], window: &Window) -> Result<J, Reason> {
    let mut entries = Vec::with_capacity(columns.len());
    for (at, column) in columns.iter().enumerate() {
        if at % ROWS_PER_CHECK == 0 {
            window.check()?;
        }
        entries.push(((*column).clone(), row.field(column).map_err(undecided)?.clone()));
    }
    Ok(J::Obj(entries))
}

/// `_bounded_response_rows`: the whole rows that fit, and whether one did not.
pub(super) fn bounded(
    page: impl Iterator<Item = Result<(usize, J), Reason>>, overhead: usize, numbered: bool, most: usize,
) -> Result<(Vec<(usize, J)>, bool), Reason> {
    let mut used = 2 + overhead;
    let mut kept = Vec::new();
    for row in page {
        let (at, row) = row?;
        let separator = usize::from(!kept.is_empty());
        let number = if numbered { at.to_string().len() + separator } else { 0 };
        let taken = separator + size(&row) + number;
        if used + taken > most {
            return Ok((kept, true));
        }
        used += taken;
        kept.push((at, row));
    }
    Ok((kept, false))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(text: &str) -> Option<String> {
        parse(text).map(|value| {
            let mut out = String::new();
            value.write_compact(&mut out, false);
            out
        })
    }

    /// Python writes the first two with a last digit of 2, and the others as Rust does.
    #[test]
    fn a_number_with_two_nearest_texts_is_seen() {
        for text in ["692861481143426.25", "-692861481143426.25"] {
            assert!(!spelled(text.parse().unwrap()), "{text}");
        }
        for value in [0.0, -0.0, 0.1, 2.5, 1e16, 1e22, 5e-324, 1.7976931348623157e308, 692_861_481_143_426.4] {
            assert!(spelled(value), "{value}");
        }
    }

    #[test]
    fn json_reads_as_python_reads_it() {
        for (text, held) in [
            (" [1, 1.0, -0, -0.0, 1E5, 1e-05] ", "[1,1.0,0,-0.0,100000.0,1e-05]"),
            (r#"{"b": 1, "a": 2, "b": 3}"#, r#"{"b":3,"a":2}"#),
            ("[123456789012345678901234567890]", "[123456789012345678901234567890]"),
            (r#""\ud83d\ude00\u00e9\/""#, "\"\u{1f600}é/\""),
        ] {
            assert_eq!(read(text).as_deref(), Some(held), "{text}");
        }
        for text in [
            "", "[1,]", "{\"a\":1,}", "[01]", "[1.]", "[.5]", "[+1]", "[1e]", "[NaN]", "[-Infinity]", "[1e999]", "{a:1}",
            "[\"\\ud800\"]", "[\"\t\"]", "[1] 2", "\u{feff}[]", "[\"\\x\"]", "\u{a0}[]",
        ] {
            assert_eq!(read(text), None, "{text}");
        }
        assert!(read(&("[".repeat(5000) + &"]".repeat(5000))).is_none());
        // More keys than are looked through one by one.
        let wide: Vec<String> = (0..40).map(|at| format!("\"k{}\": {at}", at % 20)).collect();
        let J::Obj(entries) = parse(&format!("{{{}}}", wide.join(","))).unwrap() else { panic!() };
        assert_eq!(entries.len(), 20);
        assert_eq!(entries[19], ("k19".to_owned(), J::Int(39)));
        assert_eq!(entries[3], ("k3".to_owned(), J::Int(23)));
    }

    #[test]
    fn a_dotted_name_leads_through_objects_and_lists() {
        let row = parse(r#"{"a": {"b": [10, 20, 30]}, "a.b": 7, "": {"": 5}}"#).unwrap();
        for (name, value) in [
            ("a.b.0", J::Int(10)), ("a.b.-1", J::Int(30)), ("a.b. +1 ", J::Int(20)), ("a.b.0_1", J::Int(20)),
            ("a.b.3", J::Null), ("a.b.-4", J::Null), ("a.b.-0", J::Int(10)), ("a.b.x", J::Null), ("a.b._1", J::Null),
            ("a.c.d", J::Null), (".", J::Int(5)), ("a.b.0.z", J::Null), ("a.b.99999999999999999999999", J::Null),
        ] {
            assert_eq!(field(&row, name), Ok(&value), "{name}");
        }
        assert_eq!(field(&row, "a.b.\u{661}"), Err(Undecided));
    }

    /// A row that shares its names is read as one that holds them.
    #[test]
    fn a_shared_name_leads_as_an_own_one() {
        let names: Rc<[String]> = ["a", "", "b"].map(str::to_owned).into();
        let values = vec![J::str("1"), J::str("2"), J::Null];
        let shared = Row { fields: Fields::Shared { names, values }, rest: None };
        let own = Row { fields: Fields::Own(parse(r#"{"a": "1", "": "2", "b": null}"#).unwrap()), rest: None };
        for name in ["a", "", "b", "c", "a.0", ".", "a.", "b.a", "c.d", ".a.b"] {
            assert_eq!(shared.field(name), own.field(name), "{name}");
        }
        assert_eq!(shared.names(), own.names());
        assert_eq!(shared.shown(), own.shown());
    }
}
