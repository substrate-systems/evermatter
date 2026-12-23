//! `json.dumps` as Python writes it. The stored JSON columns are compared and hashed as text, so spacing, key order,
//! escapes and float digits all count.

use crate::json::J;

#[derive(Clone, Copy)]
pub struct Style {
    pub ascii: bool,
    /// `separators=(",", ":")` instead of the default `", "` and `": "`.
    pub compact: bool,
    pub sort_keys: bool,
}

/// `json.dumps(value)`.
pub const DEFAULT: Style = Style { ascii: true, compact: false, sort_keys: false };
/// `json.dumps(value, sort_keys=True)`.
pub const SORTED: Style = Style { ascii: true, compact: false, sort_keys: true };
/// `json.dumps(value, separators=(",", ":"))`.
pub const COMPACT: Style = Style { ascii: true, compact: true, sort_keys: false };
/// `json.dumps(value, sort_keys=True, separators=(",", ":"))`.
pub const COMPACT_SORTED: Style = Style { ascii: true, compact: true, sort_keys: true };
/// `json.dumps(value, ensure_ascii=False)`.
pub const UNICODE: Style = Style { ascii: false, compact: false, sort_keys: false };
/// `json.dumps(value, ensure_ascii=False, sort_keys=True)`.
pub const UNICODE_SORTED: Style = Style { ascii: false, compact: false, sort_keys: true };
/// `json.dumps(value, ensure_ascii=False, separators=(",", ":"))`.
pub const UNICODE_COMPACT: Style = Style { ascii: false, compact: true, sort_keys: false };
/// `json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)`.
pub const UNICODE_COMPACT_SORTED: Style = Style { ascii: false, compact: true, sort_keys: true };

pub fn dumps(value: &J, style: Style) -> String {
    let mut out = String::new();
    write(value, style, &mut out);
    out
}

fn write(value: &J, style: Style, out: &mut String) {
    let (comma, colon) = if style.compact { (",", ":") } else { (", ", ": ") };
    match value {
        J::Null => out.push_str("null"),
        J::Bool(value) => out.push_str(if *value { "true" } else { "false" }),
        J::Int(value) => out.push_str(&value.to_string()),
        J::Big(digits) => out.push_str(digits),
        J::Float(value) if value.is_nan() => out.push_str("NaN"),
        J::Float(value) if value.is_infinite() => out.push_str(if *value > 0.0 { "Infinity" } else { "-Infinity" }),
        J::Float(value) => out.push_str(&float_repr(*value)),
        J::Str(value) => quote(value, style.ascii, out),
        J::Arr(items) => {
            out.push('[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push_str(comma);
                }
                write(item, style, out);
            }
            out.push(']');
        }
        J::Obj(entries) => {
            out.push('{');
            let mut order: Vec<&(String, J)> = entries.iter().collect();
            if style.sort_keys {
                order.sort_by(|a, b| a.0.cmp(&b.0));
            }
            for (at, (key, item)) in order.into_iter().enumerate() {
                if at > 0 {
                    out.push_str(comma);
                }
                quote(key, style.ascii, out);
                out.push_str(colon);
                write(item, style, out);
            }
            out.push('}');
        }
    }
}

fn quote(text: &str, ascii: bool, out: &mut String) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x0c' => out.push_str("\\f"),
            '\x08' => out.push_str("\\b"),
            '\0'..='\x1f' => out.push_str(&format!("\\u{:04x}", c as u32)),
            // Python escapes DEL under `ensure_ascii` alone: its pattern there is `[^ -~]`.
            _ if ascii && !(' '..='~').contains(&c) => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
            _ => out.push(c),
        }
    }
    out.push('"');
}

/// `repr(float)`: the shortest digits that read back, in exponent form below 1e-4 and from 1e16.
pub fn float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".into();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.into();
    }
    let magnitude = value.abs();
    if magnitude != 0.0 && !(1e-4..1e16).contains(&magnitude) {
        let text = format!("{value:e}");
        let (digits, exponent) = text.split_once('e').unwrap_or((&text, "0"));
        let (sign, exponent) = match exponent.strip_prefix('-') {
            Some(exponent) => ('-', exponent),
            None => ('+', exponent),
        };
        return format!("{digits}e{sign}{exponent:0>2}");
    }
    let text = format!("{value}");
    if text.contains('.') {
        text
    } else {
        text + ".0"
    }
}
