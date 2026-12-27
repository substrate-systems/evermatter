//! What a dataset holds, column by column, and the Markdown card that says so (`query_data._profile_payload`,
//! `_profile_column`, `build_dataset_card`).

use std::collections::HashSet;

use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use super::reduce::values;
use super::rows::{self, undecided, Row, Table};
use super::{count, State};
use crate::filters;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::records::reduce;
use crate::store::Window;

/// The share of a column's values that must read as numbers, or as dates, to make it a column of them.
const MOST_OF_THEM: f64 = 0.6;

pub(super) fn payload(
    matched: &[&Row], table: &Table, path: &str, state: &State, window: &Window,
) -> Result<J, Reason> {
    let mut columns = Vec::new();
    let mut lines = Vec::new();
    let mut names = Vec::new();
    for name in &table.columns {
        // Python cannot write a card for the key `None`.
        let name = name.as_deref().ok_or(Reason::ArgsUnported)?;
        let (column, line) = column(matched, name, state, window)?;
        columns.push(column);
        lines.push(line);
        names.push(name);
    }
    let card = card(path, table.format, matched.len(), &names, &lines);
    let profile = J::obj([
        ("path", J::str(path)),
        ("format", J::str(table.format)),
        ("total_rows", count(matched.len())),
        ("columns", J::Arr(columns)),
    ]);
    Ok(J::obj([("profile", profile), ("dataset_card", J::Str(card))]))
}

/// The profile of one column, and its line on the card.
fn column(matched: &[&Row], name: &str, state: &State, window: &Window) -> Result<(J, String), Reason> {
    let most = state.limits.max_distinct;
    let (mut shown, mut seen) = (Vec::new(), HashSet::new());
    let (mut non_null, mut dated) = (0_usize, 0_usize);
    let mut numbers = Vec::new();
    let mut bounds: Option<(String, String)> = None;
    for value in values(matched, name, window) {
        let value = value?;
        if *value == J::Null || matches!(value, J::Str(text) if text.is_empty()) {
            continue;
        }
        non_null += 1;
        numbers.extend(filters::number(value).map_err(undecided)?);
        let text = rows::text(value)?;
        dated += usize::from(holds_date(&text)?);
        match &mut bounds {
            None => bounds = Some((text.clone(), text.clone())),
            Some((least, _)) if text < *least => least.clone_from(&text),
            Some((_, greatest)) if text > *greatest => greatest.clone_from(&text),
            Some(_) => {}
        }
        if seen.insert(text) && shown.len() < most {
            shown.push(value.clone());
        }
    }
    let part = MOST_OF_THEM * non_null as f64;
    let numeric = numbers.len() as f64 >= part;
    let distinct = seen.len();
    let mut entries = vec![("name", J::str(name))];
    let head = |kind: &str| [("kind", J::str(kind)), ("non_null", count(non_null)), ("distinct", count(distinct))];
    let named_date = || Ok(fold::lower(name).ok_or(Reason::PageUnported)?.contains("date"));
    let line = match bounds {
        Some((earliest, latest)) if !numeric && (dated as f64 >= part || named_date()?) => {
            let line = format!("- **{name}** (date): {earliest} \u{2192} {latest}");
            entries.extend(head("date"));
            entries.extend([("earliest", J::Str(earliest)), ("latest", J::Str(latest))]);
            line
        }
        Some(_) if numeric => {
            let [min, max, sum, avg] =
                ["min", "max", "sum", "avg"].map(|function| reduce(function, &numbers, state.compensated));
            if ![min, max, sum, avg].iter().all(|value| value.is_finite()) {
                return Err(Reason::PageUnported);
            }
            entries.extend(head("numeric"));
            entries.extend([("min", min), ("max", max), ("sum", sum), ("avg", avg)].map(|(key, value)| (key, J::Float(value))));
            let shown = [min, max, sum, hundredths(avg)];
            if !shown.iter().all(|value| rows::spelled(*value)) {
                return Err(Reason::PageUnported);
            }
            let [min, max, sum, avg] = shown.map(|value| J::Float(value).canonical());
            format!("- **{name}** (numeric): min {min}, max {max}, sum {sum}, avg {avg}")
        }
        _ => {
            let texts = shown.iter().map(rows::text).collect::<Result<Vec<_>, _>>()?.join(", ");
            let (kind, sample) = if distinct <= most { ("categorical", "") } else { ("text", " (sample)") };
            entries.extend(head(kind));
            let cut = distinct > shown.len();
            entries.push(("top_values", J::Arr(shown)));
            if cut {
                entries.push(("distinct_truncated", J::Bool(true)));
            }
            return Ok((J::obj(entries), format!("- **{name}** ({kind}, {distinct} distinct){sample}: {texts}")));
        }
    };
    if distinct > shown.len() {
        entries.push(("distinct_truncated", J::Bool(true)));
    }
    Ok((J::obj(entries), line))
}

/// `DATE_LIKE.search`: somewhere a digit, `-` or `/`, and a digit, of any script.
fn holds_date(text: &str) -> Result<bool, Reason> {
    let mut before = [' '; 2];
    for character in text.chars() {
        if matches!(before[1], '-' | '/') && digit(before[0])? && digit(character)? {
            return Ok(true);
        }
        before = [before[1], character];
    }
    Ok(false)
}

fn digit(character: char) -> Result<bool, Reason> {
    if character.is_ascii() {
        return Ok(character.is_ascii_digit());
    }
    // A Python that does not know the character yet takes it for none.
    if !fold::settled(character) {
        return Err(Reason::PageUnported);
    }
    Ok(character.general_category() == GeneralCategory::DecimalNumber)
}

/// `round(value, 2)`: the nearest hundredth of the exact value, and of two that are as near the even one.
fn hundredths(value: f64) -> f64 {
    format!("{value:.2}").parse().unwrap_or(value)
}

fn card(path: &str, format: &str, rows: usize, names: &[&str], lines: &[String]) -> String {
    // `Path(path).stem`; an admitted path has one dot in its last name.
    let name = path.rsplit('/').next().unwrap_or(path);
    let title = name.rsplit_once('.').map_or(name, |(stem, _)| stem);
    let head = format!(
        "---\ntype: dataset\ntitle: {title}\ndata_file: {path}\nformat: {format}\nrows: {rows}\n---\n\n# {title}\n\n\
         ## What this holds\n\n\
         <!-- TODO: one-line prose summary of what this dataset contains (Claude fills this in) -->\n\n\
         ## Profile\n\n\
         _Auto-generated from {path} ({rows} rows) \u{2014} regenerate when the data changes._\n\n\
         Columns: {}\n\n",
        names.join(", "),
    );
    // Without a column the last empty line still ends the card.
    head + &lines.iter().map(|line| format!("{line}\n")).collect::<String>()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The expected numbers are those of Python's `round`.
    #[test]
    fn a_number_rounds_as_in_python() {
        for (value, rounded) in [
            (0.125, 0.12), (0.375, 0.38), (0.625, 0.62), (0.875, 0.88), (-0.125, -0.12), (-0.375, -0.38), (2.675, 2.67),
            (1.005, 1.0), (1e300, 1e300), (46.716666666666, 46.72), (3.0, 3.0), (1e16, 1e16), (4503599627370.625, 4503599627370.62),
        ] {
            assert_eq!(hundredths(value), rounded, "{value}");
        }
        assert!(hundredths(-0.001).is_sign_negative());
    }

    #[test]
    fn a_date_is_seen_inside_a_text() {
        for (text, dated) in [
            ("on 2024-07", true), ("1/2", true), ("a-1", false), ("1-a", false), ("1e-05", false), ("1--2", false),
            ("\u{661}-\u{662}", true), ("\u{b2}-1", false), ("", false),
        ] {
            assert_eq!(holds_date(text), Ok(dated), "{text}");
        }
    }
}
