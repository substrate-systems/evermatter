//! Which units of a reading the shipped vocabulary recognises: the selection of `interpret_neutral_summary`.

use std::collections::HashMap;

use super::inputs::Headings;
use super::units::{block_label, registry_label, Form, Unit, Units};

impl Headings {
    /// `_resolve_block_type`: whether a heading opens a unit of a shipped kind.
    pub fn opens_unit(&self, title: &str) -> bool {
        self.written.contains(&block_label(title)) || self.resolved.contains(&registry_label(title))
    }
}

/// The rich units whose heading the vocabulary knows and that stand in no other such unit, and the compact units
/// outside them, in source order.
pub fn recognised<'a>(found: &'a Units, headings: &Headings) -> Vec<&'a Unit> {
    let mut suppressed_through = 0;
    // The lines of each heading that opened a unit, also of one with nothing under it: it hides its descendants, and
    // only its own unit is missing.
    let mut opened = Vec::new();
    for heading in &found.headings {
        if heading.span.line > suppressed_through && heading.level > 1 && headings.opens_unit(&heading.title) {
            suppressed_through = heading.span.end_line;
            if heading.substantive_body {
                opened.push((heading.span.line, heading.span.end_line));
            }
        }
    }
    let mut next = 0;
    let mut units = Vec::new();
    for unit in &found.units {
        let line = unit.span.line;
        while next < opened.len() && line > opened[next].1 {
            next += 1;
        }
        let range = opened.get(next);
        if match unit.form {
            Form::Rich => range.is_some_and(|&(first, _)| line == first),
            Form::Compact => range.is_none_or(|&(first, _)| line < first),
        } {
            units.push(unit);
        }
    }
    units
}

/// Leaves a unit without a name that is `recognised` one print for each equal unit without a name up to itself there,
/// so that its own comes last (`semantic_units._bind_identities`). A stored reading also counts the equal units with a
/// name and those that no vocabulary knows.
pub fn number(found: &mut Units, headings: &Headings) {
    let mut places = Vec::new();
    {
        let mut seen: HashMap<&str, usize> = HashMap::new();
        for unit in recognised(found, headings) {
            if unit.anchor.as_ref().is_none_or(String::is_empty) {
                let count = seen.entry(&unit.identity.signature).or_default();
                *count += 1;
                places.push((unit.span.line, *count));
            }
        }
    }
    let mut places = places.into_iter().peekable();
    for unit in &mut found.units {
        if let Some((_, count)) = places.next_if(|(line, _)| *line == unit.span.line) {
            unit.identity.fingerprints.truncate(count);
        }
    }
}
