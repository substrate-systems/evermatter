//! The text of a page in whose header an edit sets one field.

use super::edited::{body, without};
use super::note::list;
use super::recap::scalar;
use super::Body;
use crate::derive::unicode::is_space;
use crate::derive::value::V;
use crate::derive::{parse, work};

/// The value of a field that a save can set, or could have set.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Value {
    Text(String),
    Whole(i64),
    Is(bool),
    Texts(Vec<String>),
}

impl Value {
    /// The value that a reader found, or None for one of another form.
    pub fn of(read: &V) -> Option<Value> {
        let text = |item: &V| item.as_str().map(str::to_owned);
        Some(match read {
            V::Str(text) => Value::Text(text.clone()),
            V::Int(number) => Value::Whole(*number),
            V::Bool(is) => Value::Is(*is),
            V::Seq(items) => Value::Texts(items.iter().map(text).collect::<Option<_>>()?),
            _ => return None,
        })
    }

    /// The texts of the value, each of which the page holds as an item of its own.
    pub fn texts(&self) -> &[String] {
        match self {
            Value::Text(text) => std::slice::from_ref(text),
            Value::Texts(texts) => texts,
            Value::Whole(_) | Value::Is(_) => &[],
        }
    }

    /// Whether Python's `==` holds, for which a truth is the number 1 or 0.
    pub fn equals(&self, other: &Value) -> bool {
        let number = |value: &Value| match value {
            Value::Whole(number) => Some(*number),
            Value::Is(is) => Some(i64::from(*is)),
            Value::Text(_) | Value::Texts(_) => None,
        };
        self == other || number(self).is_some_and(|this| number(other) == Some(this))
    }

    /// `vault._format_yaml_line`.
    pub(crate) fn line(&self, field: &str) -> Option<String> {
        Some(match self {
            Value::Text(text) => format!("{field}: {}", scalar(text)?),
            Value::Whole(number) => format!("{field}: {number}"),
            Value::Is(is) => format!("{field}: {is}"),
            Value::Texts(texts) => list(field, texts)?,
        })
    }
}

/// The page `stored` with `value` in its `field`, which moves to the end of the header, and with `at` in `updated` below
/// it (`set_frontmatter_field.set_frontmatter_field`).
///
/// None for a page whose line endings Python would change or that has no header, and where the new header would say
/// anything else than the old one with this value: Python takes the lines of the old value out by their first letters.
pub fn patched(stored: &str, field: &str, value: &Value, at: &str) -> Option<Body> {
    if stored.contains('\r') || !stored.starts_with("---\n") {
        return None;
    }
    let (before, _) = parse::strict_fields(stored).ok()??;
    let header = parse::split(stored).header?;
    work::add(header.len());
    let set = |header: &str, field: &str, line: &str| {
        format!("{}\n{line}", without(header, &format!("{field}:")).trim_end_matches(is_space))
    };
    let header = set(header, field, &value.line(field)?);
    let header = set(&header, UPDATED, &format!("{UPDATED}: {at}"));
    let page = format!("---\n{header}\n---\n{}", body(stored));

    let (after, _) = parse::strict_fields(&page).ok()??;
    let is_set = after.get(field).and_then(Value::of).as_ref() == Some(value) && after.has(UPDATED);
    (is_set && others(&before, field) == others(&after, field)).then(|| Body(page.into_bytes()))
}

/// The time of the last save.
pub(crate) const UPDATED: &str = "updated";

/// Every field but the one that is set and the time of the save.
pub(crate) fn others<'a>(fields: &'a V, field: &str) -> Vec<&'a (V, V)> {
    let V::Map(fields) = fields else { return Vec::new() };
    let is_other = |name: &V| name.as_str().is_none_or(|name| name != field && name != UPDATED);
    fields.iter().filter(|(name, _)| is_other(name)).collect()
}

/// Whether the reader of a field's old value (PyYAML's own) surely reads the header of `stored` as this engine does. It
/// fails on a tab, on a question mark inside brackets and on some characters that nobody sees, where LibYAML goes on,
/// and Python then says that the field had no value.
pub fn reads_alike(stored: &str) -> bool {
    let Some(header) = parse::split(stored).header else { return false };
    let is_odd = |c: char| c != '\n' && (c.is_control() || matches!(c, '\u{feff}' | '\u{fffe}' | '\u{ffff}'));
    !header.contains(is_odd) && !(header.contains('?') && header.lines().any(may_ask_in_brackets))
}

/// Whether a question mark may stand inside the brackets of this line, or brackets may go on behind it. Quotes and remarks
/// hide a bracket, so a line with both is one of them.
fn may_ask_in_brackets(line: &str) -> bool {
    let Some(first) = line.find(['[', '{', ']', '}']) else { return false };
    let count = |marks: [char; 2]| line.matches(marks).count();
    line[first..].contains('?') || line.contains(['"', '\'', '#']) || count(['[', '{']) != count([']', '}'])
}

#[cfg(test)]
mod tests {
    use super::*;

    const AT: &str = "2026-03-10T09:00:21Z";

    fn page(header: &str) -> String {
        format!("---\ntype: insight\n{header}---\n\n# Quay notes\n\nWords.  \n\n")
    }

    fn set(header: &str, field: &str, value: &Value) -> Option<String> {
        let page = patched(&page(header), field, value, AT)?;
        Some(String::from_utf8(page.bytes().to_vec()).unwrap())
    }

    fn text(text: &str) -> Value {
        Value::Text(text.to_owned())
    }

    /// Catches an old value of which a part stays behind, the order of the two last lines, and a changed body.
    #[test]
    fn the_field_moves_to_the_end_with_the_time_below_it() {
        let forms = [
            "",
            "depth: 3\n",
            "depth:\n",
            "depth: [a, b]\n",
            "depth:\n- a\n  - b\n",
            "depth:\n  - a\n",
            "depth:\n  deep: 1\n",
            "depth:\n  # so\n  - a\n",
        ];
        for old in forms {
            let made = set(&format!("{old}depths: 1\nupdated: then\nlast: 2\n"), "depth", &text("low"));
            let expected = page(&format!("depths: 1\nlast: 2\ndepth: low\nupdated: {AT}\n"));
            assert_eq!(made.as_deref(), Some(expected.as_str()), "{old}");
        }
    }

    /// Catches a value that a reader would take for another one.
    #[test]
    fn a_value_reads_back_as_it_was_given() {
        let texts = |texts: &[&str]| Value::Texts(texts.iter().map(|text| (*text).to_owned()).collect());
        let values = [
            (text("low tide"), "low tide"),
            (text("yes"), "\"yes\""),
            (text("2026-03-01"), "\"2026-03-01\""),
            (text("12"), "\"12\""),
            (text(""), "\"\""),
            (text("pier: north"), "\"pier: north\""),
            (text("a \"b\" # c"), "\"a \\\"b\\\" # c\""),
            (text("café 港口"), "café 港口"),
            (Value::Whole(-12), "-12"),
            (Value::Is(true), "true"),
            (Value::Is(false), "false"),
            (texts(&[]), "[]"),
            (texts(&["pier", "no", "a, b", "ü"]), "[pier, \"no\", \"a, b\", ü]"),
        ];
        for (value, line) in values {
            let expected = page(&format!("depth: {line}\nupdated: {AT}\n"));
            assert_eq!(set("depth: old\n", "depth", &value), Some(expected));
        }
    }

    /// Catches a save that changes another field, or that stores a header which says something else than the call.
    #[test]
    fn a_header_that_would_say_anything_else_is_refused() {
        let low = text("low");
        for (header, field) in [
            ("depth: 1\nmine: >\n  folded\n", "depth"), // this text would gain a line end
            ("first: a\ndepth: >\n  folded\n  words\n", "depth"), // its text would go to the field above
            ("mine: |\n  words\ndepth:\n  - a\n\n  - b\n", "depth"), // so would the item below the empty line
            ("'depth': 1\n", "depth"),                  // the field would stand there twice
            ("", "depth "),
            ("", "12"),
            ("", "yes"),
            ("", "# depth"),
            ("", "a: b"),
        ] {
            assert_eq!(set(header, field, &low), None, "{header:?} {field}");
        }
        assert!(patched(&page("depth: 1\n").replace('\n', "\r\n"), "depth", &low, AT).is_none());
        assert!(patched("# Quay notes\n", "depth", &low, AT).is_none());
    }

    #[test]
    fn a_truth_equals_its_number_as_in_python() {
        assert!(Value::Is(true).equals(&Value::Whole(1)) && Value::Whole(0).equals(&Value::Is(false)));
        assert!(!Value::Is(true).equals(&Value::Whole(2)) && !text("1").equals(&Value::Whole(1)));
        assert!(!text("a").equals(&Value::Texts(vec!["a".to_owned()])));
    }

    #[test]
    fn a_header_that_the_two_readers_may_read_apart_is_told() {
        for header in [
            "a: [b?c]\n", "a: b\tc\n", "a: \"\u{feff}\"\n", "a: {\n  b?c}\n", "a: [b, # ]\n  ?c, d]\n", "a: [\"]\",\n  ?b, c]\n",
        ] {
            assert!(!reads_alike(&page(header)), "{header:?}");
        }
        for header in ["a: who?\nb: 港口\n", "a: [b, c]\n", "a: [b, \"c\"]\n", "a: who?\nb: [c, d]\ne: []\n"] {
            assert!(reads_alike(&page(header)), "{header:?}");
        }
    }
}
