//! The rows of a CSV or TSV file, as Python's `csv.DictReader` reads them in its default dialect (`load_rows_bytes`).

use std::collections::HashMap;
use std::rc::Rc;

use super::rows::{Fields, Row, Table, MOST_VALUES};
use super::Limits;
use crate::json::J;
use crate::protocol::Reason;

/// Splits a text into records (`_csv.reader`): fields between delimiters, each quoted or not.
struct Records<'a> {
    text: &'a str,
    delimiter: char,
    /// `csv.field_size_limit()`, in characters.
    most: usize,
}

/// Where the reader stands inside a record. The names are those of `_csv.c`.
#[derive(Clone, Copy, PartialEq)]
enum At {
    StartRecord,
    StartField,
    InField,
    InQuotedField,
    QuoteInQuotedField,
}

impl Records<'_> {
    /// The next record, which is empty for a blank line. None at the end of the text.
    fn next(&mut self) -> Result<Option<Vec<String>>, Reason> {
        if self.text.is_empty() {
            return Ok(None);
        }
        let mut fields = Vec::new();
        let (mut field, mut length) = (String::new(), 0);
        let mut at = At::StartRecord;
        let mut characters = self.text.char_indices().peekable();
        while let Some((from, character)) = characters.next() {
            if matches!(character, '\r' | '\n') && at != At::InQuotedField {
                // `\r\n` is one line end. Any of them ends the record, and a blank line has no field.
                let mut end = from + 1;
                if character == '\r' && characters.next_if(|(_, next)| *next == '\n').is_some() {
                    end += 1;
                }
                if at != At::StartRecord {
                    fields.push(field);
                }
                self.text = &self.text[end..];
                return Ok(Some(fields));
            }
            at = match (at, character) {
                (At::StartRecord | At::StartField, '"') => At::InQuotedField,
                (At::InQuotedField, '"') => At::QuoteInQuotedField,
                (At::StartRecord | At::StartField | At::InField | At::QuoteInQuotedField, _)
                    if character == self.delimiter =>
                {
                    fields.push(std::mem::take(&mut field));
                    length = 0;
                    At::StartField
                }
                _ => {
                    // A quote stands for itself inside a field without quotes, and doubled inside one with them.
                    length += 1;
                    if length > self.most {
                        return Err(Reason::ArgsUnported);
                    }
                    field.push(character);
                    match (at, character) {
                        (At::InQuotedField, _) | (At::QuoteInQuotedField, '"') => At::InQuotedField,
                        _ => At::InField,
                    }
                }
            };
        }
        // The text ends with the record, also inside quotes.
        fields.push(field);
        self.text = "";
        Ok(Some(fields))
    }
}

/// `csv.DictReader`: the first record names the columns, also when it is blank, and later blank lines are left out.
pub(super) fn read(bytes: &[u8], delimiter: char, limits: &Limits) -> Result<Table, Reason> {
    let text = std::str::from_utf8(bytes).map_err(|_| Reason::ArgsUnported)?;
    let mut records = Records { text, delimiter, most: limits.field_chars };
    let names = records.next()?.unwrap_or_default();
    // Two columns of one name are one key, at the place of the first.
    let mut keys: Vec<&str> = Vec::new();
    let mut known = HashMap::new();
    let places: Vec<usize> = names
        .iter()
        .map(|name| {
            *known.entry(name.as_str()).or_insert_with(|| {
                keys.push(name);
                keys.len() - 1
            })
        })
        .collect();
    // The rows share the names: a file of short rows below a long header would else take many times its size.
    let shared: Rc<[String]> = keys.into_iter().map(str::to_owned).collect();
    let mut rows = Vec::new();
    let mut values = 0;
    while let Some(record) = records.next()? {
        if record.is_empty() {
            continue;
        }
        values += names.len().max(record.len());
        if rows.len() == limits.parsed_rows || values > MOST_VALUES {
            return Err(Reason::ArgsUnported);
        }
        let mut record = record.into_iter().map(J::Str);
        let mut held = vec![J::Null; shared.len()];
        // The last value of a key wins, and so does the null of a column that the row does not reach.
        for place in &places {
            held[*place] = record.next().unwrap_or(J::Null);
        }
        let rest: Vec<J> = record.collect();
        let fields = Fields::Shared { names: shared.clone(), values: held };
        rows.push(Row { fields, rest: (!rest.is_empty()).then_some(J::Arr(rest)) });
    }
    Ok(Table {
        format: if delimiter == '\t' { "tsv" } else { "csv" },
        rows,
        columns: names.into_iter().map(Some).collect(),
        warnings: Vec::new(),
        kind: "csv_records",
        record_path: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn records(text: &str) -> Vec<Vec<String>> {
        let mut records = Records { text, delimiter: ',', most: 8 };
        std::iter::from_fn(|| records.next().unwrap()).collect()
    }

    /// The expected records are those of Python's `csv.reader`.
    #[test]
    fn a_text_splits_where_python_splits_it() {
        let cases: [(&str, &[&[&str]]); 12] = [
            ("", &[]),
            ("a,b", &[&["a", "b"]]),
            ("a,\r\n\r\n,\r\r\"\"\n", &[&["a", ""], &[], &["", ""], &[], &[""]]),
            ("a\"b\",\"c\"\"d\"\n", &[&["a\"b\"", "c\"d"]]),
            ("\"a\"b\"c,d\n", &[&["ab\"c", "d"]]),
            ("\"a\r\nb\",c\n", &[&["a\r\nb", "c"]]),
            ("\"a,b\nc", &[&["a,b\nc"]]),
            ("\"", &[&[""]]),
            ("a,\"b\"", &[&["a", "b"]]),
            (" \"a\", b\n", &[&[" \"a\"", " b"]]),
            ("\n", &[&[]]),
            ("\"a\"\"", &[&["a\""]]),
        ];
        for (text, expected) in cases {
            assert_eq!(records(text), expected, "{text:?}");
        }
        let mut long = Records { text: "ééééééééé", delimiter: ',', most: 8 };
        assert_eq!(long.next(), Err(Reason::ArgsUnported));
    }
}
