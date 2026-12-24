//! A call as a sentence spells it (`operation_entries.format_call`), from the template that the worker sent.

use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;

/// A call of the caller's surface, with places for what a collection fills in.
#[derive(Clone, Debug)]
pub struct Template {
    tool: String,
    arguments: J,
}

impl Template {
    pub fn new(text: &str) -> Result<Template, Reason> {
        let route = J::from_compact(text).ok_or(Reason::BadFrame)?;
        match (route.get("tool"), route.get("args")) {
            (Some(J::Str(tool)), Some(arguments @ J::Obj(_))) => {
                Ok(Template { tool: tool.clone(), arguments: arguments.clone() })
            }
            _ => Err(Reason::BadFrame),
        }
    }

    /// The arguments, with each named place filled.
    pub fn arguments(&self, places: &[(&str, J)]) -> J {
        let mut arguments = self.arguments.clone();
        fill(&mut arguments, places);
        arguments
    }

    /// The call as one line of Python.
    pub fn text(&self, places: &[(&str, J)]) -> Result<String, Reason> {
        let mut out = format!("{}(", self.tool);
        if let J::Obj(arguments) = self.arguments(places) {
            for (at, (name, value)) in arguments.iter().enumerate() {
                out.push_str(if at == 0 { "" } else { ", " });
                out.push_str(name);
                out.push('=');
                spell(value, &mut out)?;
            }
        }
        out.push(')');
        Ok(out)
    }
}

fn fill(value: &mut J, places: &[(&str, J)]) {
    match value {
        J::Str(text) => {
            if let Some((_, held)) = places.iter().find(|(place, _)| place == text) {
                *value = held.clone();
            }
        }
        J::Arr(items) => items.iter_mut().for_each(|item| fill(item, places)),
        J::Obj(entries) => entries.iter_mut().for_each(|(_, item)| fill(item, places)),
        _ => {}
    }
}

/// Python's `repr`.
pub(crate) fn spell(value: &J, out: &mut String) -> Result<(), Reason> {
    match value {
        J::Null => out.push_str("None"),
        J::Bool(true) => out.push_str("True"),
        J::Bool(false) => out.push_str("False"),
        J::Int(_) | J::Big(_) | J::Float(_) => value.write_compact(out, false),
        J::Str(text) => quote(text, out)?,
        J::Arr(items) => {
            out.push('[');
            for (at, item) in items.iter().enumerate() {
                out.push_str(if at == 0 { "" } else { ", " });
                spell(item, out)?;
            }
            out.push(']');
        }
        J::Obj(entries) => {
            out.push('{');
            for (at, (name, item)) in entries.iter().enumerate() {
                out.push_str(if at == 0 { "" } else { ", " });
                quote(name, out)?;
                out.push_str(": ");
                spell(item, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

/// Python's `repr` of a text. It escapes what its own tables do not call printable, so a character that some Python does
/// not know yet is refused.
fn quote(text: &str, out: &mut String) -> Result<(), Reason> {
    if !text.chars().all(fold::settled) {
        return Err(Reason::NotPorted);
    }
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    out.push(quote);
    for character in text.chars() {
        match character {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            _ if character == quote => out.extend(['\\', quote]),
            ' '..='~' => out.push(character),
            _ if printable(character) => out.push(character),
            _ => out.push_str(&match character as u32 {
                code @ 0..=0xff => format!("\\x{code:02x}"),
                code @ 0x100..=0xffff => format!("\\u{code:04x}"),
                code => format!("\\U{code:08x}"),
            }),
        }
    }
    out.push(quote);
    Ok(())
}

fn printable(character: char) -> bool {
    use GeneralCategory::*;
    !matches!(
        character.general_category(),
        Unassigned | Control | Format | Surrogate | PrivateUse | SpaceSeparator | LineSeparator | ParagraphSeparator
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A quote in a collection's name must not end the text of the call that the reply tells the agent to repeat. The
    /// expected lines are Python's.
    #[test]
    fn a_call_is_spelled_as_python_spells_it() {
        let query = r#"{"tool":"record_memory","args":{"action":"query","collection":"{collection}","query":"{query}"}}"#;
        let template = Template::new(query).unwrap();
        let order = J::from_compact(r#"{"version":1,"order_by":[{"field":"day","direction":"desc"}]}"#).unwrap();
        for (name, spelled) in [
            ("Tools", "'Tools'"),
            ("Ann's tools", "\"Ann's tools\""),
            ("Ann's \"new\" tools", "'Ann\\'s \"new\" tools'"),
            ("b\nc\u{a0}d\u{200b}e\u{2028}f\u{ad}g\u{e9}\\", r"'b\nc\xa0d\u200be\u2028f\xadgé\\'"),
        ] {
            let text = template.text(&[("{collection}", J::str(name)), ("{query}", order.clone())]).unwrap();
            assert_eq!(
                text,
                format!(
                    "record_memory(action='query', collection={spelled}, query={{'version': 1, \
                     'order_by': [{{'field': 'day', 'direction': 'desc'}}]}})"
                )
            );
        }
        // Unicode 15 added this one, and an older Python escapes it.
        assert!(template.text(&[("{collection}", J::str("\u{1fae8}"))]).is_err());
    }
}
