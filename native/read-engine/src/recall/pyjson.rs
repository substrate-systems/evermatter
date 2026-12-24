//! `json.dumps(value, sort_keys=True)`: the text that Python digests to name a generation.

use std::fmt::Write;

use crate::json::J;
use crate::protocol::Reason;

pub fn sorted(value: &J) -> Result<String, Reason> {
    let mut out = String::new();
    write(value, true, &mut out)?;
    Ok(out)
}

/// The same with `ensure_ascii=False`.
pub fn sorted_as_written(value: &J) -> Result<String, Reason> {
    let mut out = String::new();
    write(value, false, &mut out)?;
    Ok(out)
}

fn write(value: &J, ascii: bool, out: &mut String) -> Result<(), Reason> {
    match value {
        J::Null => out.push_str("null"),
        J::Bool(value) => out.push_str(if *value { "true" } else { "false" }),
        J::Int(value) => {
            let _ = write!(out, "{value}");
        }
        // Python writes a float by its own shortest form. No digested value needs one, or an integer beyond 64 bits.
        J::Float(_) | J::Big(_) => return Err(Reason::PageUnported),
        J::Str(value) => string(value, ascii, out),
        J::Arr(items) => {
            out.push('[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push_str(", ");
                }
                write(item, ascii, out)?;
            }
            out.push(']');
        }
        J::Obj(entries) => {
            let mut entries: Vec<_> = entries.iter().collect();
            entries.sort_by(|left, right| left.0.cmp(&right.0));
            out.push('{');
            for (at, (key, value)) in entries.into_iter().enumerate() {
                if at > 0 {
                    out.push_str(", ");
                }
                string(key, ascii, out);
                out.push_str(": ");
                write(value, ascii, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

fn string(text: &str, ascii: bool, out: &mut String) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            '\u{20}'..='\u{7e}' => out.push(c),
            '\u{7f}'.. if !ascii => out.push(c),
            _ => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_text_is_the_one_python_digests() {
        let value = J::obj([
            ("b", J::Arr(vec![J::Int(1), J::Null, J::Bool(true)])),
            ("a", J::str("\u{e9}\u{1f600}\u{7f}\"\\\n\u{1}")),
        ]);
        assert_eq!(
            sorted(&value).unwrap(),
            r#"{"a": "\u00e9\ud83d\ude00\u007f\"\\\n\u0001", "b": [1, null, true]}"#
        );
        assert_eq!(
            sorted_as_written(&value).unwrap(),
            "{\"a\": \"\u{e9}\u{1f600}\u{7f}\\\"\\\\\\n\\u0001\", \"b\": [1, null, true]}"
        );
    }
}
