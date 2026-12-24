//! `yaml.safe_dump(document, sort_keys=False, allow_unicode=True)`: a text that keeps the order of its keys.

use super::Document;
use crate::derive::value::{load, Loaded, V};
use crate::derive::yaml_dump::safe_dump_unicode;
use crate::save::Refusal;

/// The text of `document`. Refuses one that does not read back as the same document in the same order.
///
/// The renderer that the engine proves sorts the keys of a mapping. So this has it write one value at a time below the
/// keys that lead there, and leaves out the lines of those keys that stand in the text already. A line of a key is whole,
/// since the renderer refuses a key that needs more than one.
pub fn rendered(document: &Document) -> Result<String, Refusal> {
    let document = V::Map(document.clone());
    let mut values = Vec::new();
    collect(&document, &mut Vec::new(), &mut values);
    let (mut text, mut last) = (String::new(), Vec::new());
    for (path, value) in values {
        let one = path.iter().rev().fold(value.clone(), |value, key| V::Map(vec![((*key).clone(), value)]));
        let known = path.iter().zip(&last).take_while(|(key, held)| key == held).count();
        text.extend(safe_dump_unicode(&one)?.split_inclusive('\n').skip(known));
        last = path;
    }
    match load(&text)? {
        Loaded::Value { value, unique: true } if value == document => Ok(text),
        _ => Err(Refusal::EdgeCheck),
    }
}

/// Each value that is no mapping with entries, and the keys that lead to it.
fn collect<'a>(value: &'a V, path: &mut Vec<&'a V>, found: &mut Vec<(Vec<&'a V>, &'a V)>) {
    match value {
        V::Map(entries) if !entries.is_empty() => {
            for (key, value) in entries {
                path.push(key);
                collect(value, path, found);
                path.pop();
            }
        }
        _ => found.push((path.clone(), value)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(entries: &[(&str, V)]) -> V {
        V::Map(entries.iter().map(|(key, value)| (V::str(*key), value.clone())).collect())
    }

    /// The text is the one that PyYAML writes.
    #[test]
    fn the_keys_keep_their_order() {
        let list = V::Seq(vec![V::str("on"), V::str("a chisel")]);
        let row = map(&[("label", V::str("Chisel")), ("aliases", list), ("fine", map(&[])), ("bare", V::Seq(Vec::new()))]);
        let deep = map(&[("zinc", map(&[("b", V::str("1")), ("a", V::Null)]))]);
        let document = vec![(V::str("tools"), map(&[("rasp", row), ("awl", deep)])), (V::str("count"), V::Int(1))];
        let text = "tools:\n  rasp:\n    label: Chisel\n    aliases:\n    - 'on'\n    - a chisel\n    fine: {}\n    \
                    bare: []\n  awl:\n    zinc:\n      b: '1'\n      a: null\ncount: 1\n";
        assert_eq!(rendered(&document).ok().as_deref(), Some(text));
    }

    #[test]
    fn a_text_that_would_lose_an_order_is_refused() {
        let inner = V::Seq(vec![map(&[("b", V::Int(1)), ("a", V::Int(2))])]);
        assert_eq!(rendered(&vec![(V::str("list"), inner)]), Err(Refusal::EdgeCheck));
    }
}
