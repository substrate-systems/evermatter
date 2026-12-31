//! Comparisons that read a projected container. Python searches and orders a list by its
//! printed representation, including the quotes and escapes of each string.

use unicode_properties::{GeneralCategoryGroup, UnicodeGeneralCategory};

use super::{filters, fold, Collection, Kind, Op, Reason, Spec, J};

fn plain(spec: &Spec) -> bool {
    spec.references.is_none() && match spec.kind {
        Kind::Array => spec.items.as_deref().is_some_and(plain),
        Kind::Object => spec.properties.iter().flatten().all(|(_, member)| plain(member)),
        Kind::Link => false,
        _ => true,
    }
}

/// A child table has its own projection. Reading a link while selecting can also require the live index.
pub(super) fn orders(collection: &Collection, spec: &Spec) -> bool {
    spec.kind == Kind::Array && collection.tables.is_empty() && plain(spec)
}

/// The query must keep the original operand even when comparison needs the text of a list.
pub(super) fn operand(collection: &Collection, spec: &Spec, op: Op, value: J) -> Option<J> {
    if matches!(op, Op::Exists | Op::Missing) && collection.tables.is_empty() && plain(spec) {
        return Some(value);
    }
    if !orders(collection, spec) {
        return None;
    }
    let as_text = |item: J| match item {
        J::Arr(_) => Some(J::Str(printed(&item).ok()?)),
        _ => Some(item),
    };
    match (op, value) {
        (Op::In | Op::Nin, J::Arr(items)) => Some(J::Arr(items.into_iter().map(as_text).collect::<Option<_>>()?)),
        (_, array @ J::Arr(_)) => as_text(array),
        (Op::Contains | Op::Icontains | Op::Startswith | Op::In | Op::Nin, scalar) => Some(scalar),
        _ => None,
    }
}

pub(super) fn value(stored: J) -> J {
    match stored {
        // The projector removes an empty top-level array before the evaluator sees it.
        J::Arr(items) if items.is_empty() => J::Null,
        // A presence test can still decide a list that the text comparisons refuse.
        J::Arr(_) => printed(&stored).map(J::Str).unwrap_or(stored),
        other => other,
    }
}

fn printed(value: &J) -> Result<String, Reason> {
    match value {
        J::Str(text) => quoted(text),
        J::Arr(items) => {
            let parts = items.iter().map(printed).collect::<Result<Vec<_>, _>>()?;
            Ok(format!("[{}]", parts.join(", ")))
        }
        // The order of object members matters to str(dict).
        other => filters::python_str(other).map_err(|_| Reason::ArgsUnported),
    }
}

/// Python's repr(str) chooses the quote that avoids escaping a single quote, and escapes
/// non-printing characters according to the interpreter's Unicode tables.
fn quoted(text: &str) -> Result<String, Reason> {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in text.chars() {
        match c {
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote || c == '\\' => {
                out.push('\\');
                out.push(c);
            }
            c if !fold::settled(c) => return Err(Reason::ArgsUnported),
            c if c != ' ' && matches!(c.general_category_group(), GeneralCategoryGroup::Other | GeneralCategoryGroup::Separator) => {
                let code = c as u32;
                out.push_str(&match code {
                    0..=255 => format!("\\x{code:02x}"),
                    256..=65535 => format!("\\u{code:04x}"),
                    _ => format!("\\U{code:08x}"),
                });
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    Ok(out)
}
