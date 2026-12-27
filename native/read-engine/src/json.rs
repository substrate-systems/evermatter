//! An ordered JSON value for the replies the engine renders. A served reply keeps Python's key order
//! (`page_names._name_read` puts `title`, `id` and `ref` first), and serde_json's `Value` sorts its keys
//! without the `preserve_order` feature, which would pull in another crate.

use std::fmt;

use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde::ser::{Error, Serialize, SerializeMap, SerializeSeq, Serializer};

#[derive(Clone, Debug, PartialEq)]
pub enum J {
    Null,
    Bool(bool),
    Int(i64),
    /// A whole number outside `i64`, as its decimal digits. Only a stored value holds one: no reply does.
    Big(String),
    Float(f64),
    Str(String),
    Arr(Vec<J>),
    Obj(Vec<(String, J)>),
}

impl J {
    pub fn str(text: impl Into<String>) -> J {
        J::Str(text.into())
    }

    pub fn obj<'a>(entries: impl IntoIterator<Item = (&'a str, J)>) -> J {
        J::Obj(
            entries
                .into_iter()
                .map(|(key, value)| (key.to_owned(), value))
                .collect(),
        )
    }
}

impl Serialize for J {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            J::Null => serializer.serialize_unit(),
            J::Bool(value) => serializer.serialize_bool(*value),
            J::Int(value) => serializer.serialize_i64(*value),
            J::Big(_) => Err(S::Error::custom("a reply holds no integer outside i64")),
            // pydantic's JSON mode writes an infinite or NaN float as null (`ser_json_inf_nan`), and the
            // MCP reply passes through it, so the engine writes the same.
            J::Float(value) if !value.is_finite() => serializer.serialize_unit(),
            J::Float(value) => serializer.serialize_f64(*value),
            J::Str(value) => serializer.serialize_str(value),
            J::Arr(items) => {
                let mut seq = serializer.serialize_seq(Some(items.len()))?;
                for item in items {
                    seq.serialize_element(item)?;
                }
                seq.end()
            }
            J::Obj(entries) => {
                let mut map = serializer.serialize_map(Some(entries.len()))?;
                for (key, value) in entries {
                    map.serialize_entry(key, value)?;
                }
                map.end()
            }
        }
    }
}

/// Reads a JSON text with the order of its keys, so a frame carries an ordered value as a text.
impl<'de> Deserialize<'de> for J {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<J, D::Error> {
        struct Ordered;
        impl<'de> Visitor<'de> for Ordered {
            type Value = J;

            fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
                formatter.write_str("a JSON value")
            }
            fn visit_unit<E: de::Error>(self) -> Result<J, E> {
                Ok(J::Null)
            }
            fn visit_bool<E: de::Error>(self, value: bool) -> Result<J, E> {
                Ok(J::Bool(value))
            }
            fn visit_i64<E: de::Error>(self, value: i64) -> Result<J, E> {
                Ok(J::Int(value))
            }
            fn visit_u64<E: de::Error>(self, value: u64) -> Result<J, E> {
                i64::try_from(value).map(J::Int).map_err(E::custom)
            }
            fn visit_f64<E: de::Error>(self, value: f64) -> Result<J, E> {
                Ok(J::Float(value))
            }
            fn visit_str<E: de::Error>(self, value: &str) -> Result<J, E> {
                Ok(J::str(value))
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<J, A::Error> {
                let mut items = Vec::new();
                while let Some(item) = seq.next_element()? {
                    items.push(item);
                }
                Ok(J::Arr(items))
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<J, A::Error> {
                let mut entries = Vec::new();
                while let Some(entry) = map.next_entry()? {
                    entries.push(entry);
                }
                Ok(J::Obj(entries))
            }
        }
        deserializer.deserialize_any(Ordered)
    }
}

/// `repr(float)`: the shortest digits that read back, in exponent form below 1e-4 and from 1e16.
fn float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".into();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.into();
    }
    let text = pydantic_float(value);
    if let Some((digits, exponent)) = text.split_once("e-") {
        return format!("{digits}e-{exponent:0>2}");
    }
    if value == 0.0 || value.abs() >= 1e-4 {
        return text;
    }
    let (first, rest) = text.trim_start_matches(['-', '0', '.']).split_at(1);
    let (sign, point) = (if value < 0.0 { "-" } else { "" }, if rest.is_empty() { "" } else { "." });
    format!("{sign}{first}{point}{rest}e-05")
}

/// A float as pydantic-core and serde_json write it: `repr`, but with no zero before a one-digit negative exponent, and
/// no exponent at all for the first one that `repr` uses. Of two shortest texts that are equally near they take the even
/// one, as Python does. Rust's own `{}` takes the greater one.
fn pydantic_float(value: f64) -> String {
    serde_json::Value::from(value).to_string()
}

/// Python stops at this many digits when it converts a whole number (`sys.get_int_max_str_digits`).
const MAX_INTEGER_DIGITS: usize = 4300;
/// The deepest stored JSON this port reads. Python has no fixed limit, so deeper JSON is refused, not decided.
const MAX_DEPTH: usize = 256;

impl J {
    /// Append the text of `json.dumps(value, ensure_ascii=False, separators=(",", ":"))`, with object keys
    /// sorted when `sorted`. The caller holds no non-finite float.
    pub fn write_compact(&self, out: &mut String, sorted: bool) {
        self.write(out, sorted, float_repr);
    }

    /// The text that pydantic writes for this value in an MCP result, which differs from `json.dumps` only in
    /// a small float.
    pub fn mcp_text(&self) -> String {
        let mut out = String::new();
        self.write(&mut out, false, pydantic_float);
        out
    }

    fn write(&self, out: &mut String, sorted: bool, float: fn(f64) -> String) {
        match self {
            J::Null => out.push_str("null"),
            J::Bool(value) => out.push_str(if *value { "true" } else { "false" }),
            J::Int(value) => out.push_str(&value.to_string()),
            J::Big(digits) => out.push_str(digits),
            J::Float(value) => out.push_str(&float(*value)),
            J::Str(value) => write_string(value, out),
            J::Arr(items) => {
                out.push('[');
                for (index, item) in items.iter().enumerate() {
                    if index > 0 {
                        out.push(',');
                    }
                    item.write(out, sorted, float);
                }
                out.push(']');
            }
            J::Obj(entries) => {
                let mut entries: Vec<&(String, J)> = entries.iter().collect();
                if sorted {
                    entries.sort_by(|left, right| left.0.cmp(&right.0));
                }
                out.push('{');
                for (index, (key, value)) in entries.into_iter().enumerate() {
                    if index > 0 {
                        out.push(',');
                    }
                    write_string(key, out);
                    out.push(':');
                    value.write(out, sorted, float);
                }
                out.push('}');
            }
        }
    }

    /// The bytes of `json.dumps(value, ensure_ascii=False)`, which puts a space after each separator (`wire.wire_bytes`).
    pub fn spaced_bytes(&self) -> usize {
        fn spaces(value: &J) -> usize {
            match value {
                J::Arr(items) => items.len().saturating_sub(1) + items.iter().map(spaces).sum::<usize>(),
                J::Obj(entries) => {
                    (2 * entries.len()).saturating_sub(1) + entries.iter().map(|(_, value)| spaces(value)).sum::<usize>()
                }
                _ => 0,
            }
        }
        let mut text = String::new();
        self.write_compact(&mut text, false);
        text.len() + spaces(self)
    }

    /// The canonical text the store keeps (`records._canonical_json`): compact, keys sorted.
    pub fn canonical(&self) -> String {
        let mut out = String::new();
        self.write_compact(&mut out, true);
        out
    }

    /// Read text that must be canonical, as `native_rows._json_value` does. Any other spelling, a duplicate
    /// key included, is none.
    pub fn from_canonical(text: &str) -> Option<J> {
        J::read(text, true)
    }

    /// Read compact text whose keys are in their own order, as the worker writes a part of a reply.
    pub fn from_compact(text: &str) -> Option<J> {
        J::read(text, false)
    }

    fn read(text: &str, sorted: bool) -> Option<J> {
        let mut reader = Reader { text, at: 0, sorted };
        let value = reader.value(0)?;
        let mut written = String::new();
        value.write_compact(&mut written, sorted);
        (reader.at == text.len() && written == text).then_some(value)
    }

    pub fn get(&self, name: &str) -> Option<&J> {
        match self {
            J::Obj(entries) => entries
                .iter()
                .find(|(key, _)| key == name)
                .map(|(_, value)| value),
            _ => None,
        }
    }
}

fn write_string(value: &str, out: &mut String) {
    out.push_str(&serde_json::to_string(value).expect("text serialises"));
}

/// Reads JSON without whitespace. `J::read` compares the spelling afterwards, so this only has to
/// find each value, never to judge how it is written.
struct Reader<'a> {
    text: &'a str,
    at: usize,
    sorted: bool,
}

impl Reader<'_> {
    fn rest(&self) -> &[u8] {
        &self.text.as_bytes()[self.at..]
    }

    fn eat(&mut self, token: &str) -> Option<()> {
        self.rest()
            .starts_with(token.as_bytes())
            .then(|| self.at += token.len())
    }

    fn value(&mut self, depth: usize) -> Option<J> {
        if depth > MAX_DEPTH {
            return None;
        }
        match self.rest().first()? {
            b'n' => self.eat("null").map(|()| J::Null),
            b't' => self.eat("true").map(|()| J::Bool(true)),
            b'f' => self.eat("false").map(|()| J::Bool(false)),
            b'"' => self.string().map(J::Str),
            b'[' => self.array(depth),
            b'{' => self.object(depth),
            _ => self.number(),
        }
    }

    fn string(&mut self) -> Option<String> {
        let rest = self.rest();
        let mut end = 1;
        while *rest.get(end)? != b'"' {
            end += if rest[end] == b'\\' { 2 } else { 1 };
        }
        let text = serde_json::from_slice(&rest[..=end]).ok()?;
        self.at += end + 1;
        Some(text)
    }

    fn number(&mut self) -> Option<J> {
        let length = self
            .rest()
            .iter()
            .take_while(|byte| matches!(byte, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E'))
            .count();
        let text = &self.text[self.at..self.at + length];
        self.at += length;
        let digits = text.strip_prefix('-').unwrap_or(text);
        if digits.is_empty() || !digits.bytes().all(|byte| byte.is_ascii_digit()) {
            let value: f64 = text.parse().ok()?;
            return value.is_finite().then_some(J::Float(value));
        }
        if let Ok(value) = text.parse() {
            return Some(J::Int(value));
        }
        (!digits.starts_with('0') && digits.len() <= MAX_INTEGER_DIGITS)
            .then(|| J::Big(text.to_owned()))
    }

    fn array(&mut self, depth: usize) -> Option<J> {
        self.eat("[")?;
        let mut items = Vec::new();
        if self.eat("]").is_some() {
            return Some(J::Arr(items));
        }
        loop {
            items.push(self.value(depth + 1)?);
            if self.eat("]").is_some() {
                return Some(J::Arr(items));
            }
            self.eat(",")?;
        }
    }

    fn object(&mut self, depth: usize) -> Option<J> {
        self.eat("{")?;
        let mut entries: Vec<(String, J)> = Vec::new();
        if self.eat("}").is_some() {
            return Some(J::Obj(entries));
        }
        loop {
            let key = self.string()?;
            // Canonical keys ascend, so an equal or lower key is a duplicate or another spelling.
            if self.sorted && entries.last().is_some_and(|(last, _)| *last >= key) {
                return None;
            }
            self.eat(":")?;
            entries.push((key, self.value(depth + 1)?));
            if self.eat("}").is_some() {
                return Some(J::Obj(entries));
            }
            self.eat(",")?;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_object_keeps_its_key_order_and_a_float_stays_a_float() {
        let value = J::obj([
            ("title", J::str("T")),
            ("id", J::Int(3)),
            ("a", J::Float(1500.0)),
            ("inf", J::Float(f64::INFINITY)),
        ]);
        assert_eq!(
            serde_json::to_string(&value).unwrap(),
            r#"{"title":"T","id":3,"a":1500.0,"inf":null}"#
        );
        // A step that Python spelled is sent on as it was.
        let text = r#"{"tool":"inspect_memory","args":{"operation":"media.image","all":[1,-2,0.5,true,null]}}"#;
        assert_eq!(serde_json::to_string(&serde_json::from_str::<J>(text).unwrap()).unwrap(), text);
    }

    /// Catches a depth limit that the stack of an engine thread does not hold.
    #[test]
    fn json_at_the_depth_limit_is_read_and_written_and_deeper_json_is_refused() {
        let nested = |depth: usize| "{\"a\":[".repeat(depth / 2) + "1" + &"]}".repeat(depth / 2);
        assert!(J::from_canonical(&nested(10_000)).is_none());
        let written = std::thread::spawn(move || {
            let value = J::from_canonical(&nested(MAX_DEPTH)).unwrap();
            assert_eq!(value.canonical(), value.mcp_text());
            assert_eq!(serde_json::to_string(&value.clone()).unwrap(), value.canonical());
        });
        written.join().unwrap();
    }

    #[test]
    fn a_small_float_takes_the_room_that_pydantic_gives_it() {
        for (value, text) in [
            (1.5e-5, "0.000015"),
            (1.5e-6, "1.5e-6"),
            (1.5e-10, "1.5e-10"),
            (1e16, "1e+16"),
            (-0.0, "-0.0"),
        ] {
            assert_eq!(J::Float(value).mcp_text(), text);
        }
    }

    /// Catches another last digit for a number that lies halfway between two texts. Python then finds another hash of the
    /// row than the engine, and saves nothing more in that collection.
    #[test]
    fn a_float_has_the_text_that_python_gives_it() {
        for (value, text) in [
            (8_800_000_001.0 / 1024.0, "8593750.000976562"),
            (65_537.0 / 131_072.0, "0.5000076293945312"),
            (-129.0 / 2_097_152.0, "-6.151199340820312e-05"),
            (2f64.powi(-25), "2.9802322387695312e-08"),
            (2f64.powi(-24), "5.960464477539063e-08"),
            (2f64.powi(-44), "5.684341886080802e-14"),
            (2f64.powi(60), "1.152921504606847e+18"),
            (1e-5, "1e-05"),
            (0.0001, "0.0001"),
            (1e15, "1000000000000000.0"),
            (1e16, "1e+16"),
            (1e23, "1e+23"),
            (5e-324, "5e-324"),
            (f64::MAX, "1.7976931348623157e+308"),
            (0.0, "0.0"),
            (f64::NEG_INFINITY, "-inf"),
        ] {
            assert_eq!(float_repr(value), text);
        }
    }

    #[test]
    fn compact_text_keeps_the_order_of_its_keys() {
        let text = r#"{"path":"a","error_code":["b",{}]}"#;
        assert_eq!(J::from_compact(text).unwrap().mcp_text(), text);
        assert_eq!(J::from_canonical(text), None);
    }

    #[test]
    fn only_the_canonical_spelling_of_a_stored_value_reads() {
        for text in [
            "null",
            r#"{"a":[1,-2.5,true],"b":{"c":"\u001f\n\"é"}}"#,
            "9223372036854775808",
            "1e+16",
            "1000000000000000.0",
            "0.0001",
            "1.5e-05",
            "-0.0",
            "[]",
        ] {
            assert_eq!(
                J::from_canonical(text)
                    .map(|value| value.canonical())
                    .as_deref(),
                Some(text)
            );
        }
        for text in [
            r#"{"b":1,"a":2}"#,
            r#"{"a":1,"a":2}"#,
            r#""\u00e9""#,
            "1.50",
            "1E5",
            "-0",
            "01",
            " 1",
            "[1, 2]",
            "NaN",
            "1e999",
            "[1",
            "\"a",
            "",
        ] {
            assert_eq!(J::from_canonical(text), None, "{text}");
        }
    }
}
