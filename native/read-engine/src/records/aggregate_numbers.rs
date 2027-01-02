//! Numeric spellings that the shared filter parser leaves undecided.

use std::fmt::Write as _;

use unicode_properties::{GeneralCategory, GeneralCategoryGroup, UnicodeGeneralCategory};

use crate::filters::{self, Totalled};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;

pub(super) fn add(totals: &mut Totalled, value: &J, extreme: bool) -> Result<(), Reason> {
    let decided = if extreme {
        filters::number(value).map(|number| totals.numbers.extend(number))
    } else {
        totals.add(value)
    };
    if decided.is_ok() {
        return Ok(());
    }

    // Python converts an int directly to a double, but raises when it rounds to infinity.
    if let J::Big(digits) = value {
        let number = digits.parse::<f64>().map_err(|_| Reason::ArgsUnported)?;
        if !number.is_finite() {
            return Err(Reason::ArgsUnported);
        }
        totals.numbers.push(number);
        return Ok(());
    }
    let J::Str(text) = value else { return Err(Reason::ArgsUnported) };
    let whole = text.trim_matches(fold::is_space);
    let text = whole.trim_start_matches(|ch| fold::is_space(ch) || "<>≤≥=~".contains(ch));
    if let Some((number, rest, plain)) = read(text, whole)? {
        let time = !extreme && rest.strip_prefix(':')
            .and_then(|tail| tail.chars().next()).map(decimal).transpose()?.flatten().is_some();
        if !time {
            totals.numbers.push(number);
            totals.in_part += usize::from(!extreme && !plain);
            return Ok(());
        }
    }
    totals.left_out += usize::from(!extreme && !whole.is_empty());
    Ok(())
}

/// The path here has a non-ASCII numeric character where the shared parser reads digits. A UUID made of
/// ASCII can never reach it.
fn read<'a>(text: &'a str, whole: &str) -> Result<Option<(f64, &'a str, bool)>, Reason> {
    let (date_digits, first) = digit_run(text)?;
    if (1..=4).contains(&date_digits.len()) && text[first..].strip_prefix(['-', '/'])
        .and_then(|tail| tail.chars().next()).map(decimal).transpose()?.flatten().is_some()
    {
        return Ok(None);
    }

    let unsigned = text.strip_prefix(['+', '-']).unwrap_or(text);
    let sign = &text[..text.len() - unsigned.len()];
    let (integral, end) = digit_run(unsigned)?;
    if integral.is_empty() {
        return Ok(None);
    }
    let mut end = end + sign.len();
    let mut normal = format!("{sign}{integral}");
    let mut grouped = false;
    if let Some(rest) = text[end..].strip_prefix(['.', ',']) {
        let (fraction, width) = digit_run(rest)?;
        if width > 0 {
            // The negative lookahead in Python's _GROUPED tests the ASCII zero alone.
            grouped = text.as_bytes()[end] == b',' && !unsigned.starts_with('0')
                && integral.len() <= 3 && fraction.len() == 3;
            end += 1 + width;
            normal.push('.');
            normal.push_str(&fraction);
        }
    }
    let number = normal.parse().map_err(|_| Reason::ArgsUnported)?;
    Ok(Some((number, &text[end..], &text[..end] == whole && !grouped)))
}

fn digit_run(text: &str) -> Result<(String, usize), Reason> {
    let mut digits = String::new();
    for (at, ch) in text.char_indices() {
        match decimal(ch)? {
            Some(digit) => digits.push(digit),
            None => return Ok((digits, at)),
        }
    }
    Ok((digits, text.len()))
}

/// Unicode decimal sets are ordered runs of ten. Adjacent sets still start at an offset divisible by ten.
fn decimal(ch: char) -> Result<Option<char>, Reason> {
    if ch.is_ascii() {
        return Ok(ch.is_ascii_digit().then_some(ch));
    }
    if !fold::settled(ch) {
        return Err(Reason::ArgsUnported);
    }
    if ch.general_category() != GeneralCategory::DecimalNumber {
        return Ok(None);
    }
    let mut start = u32::from(ch);
    while char::from_u32(start - 1).is_some_and(|prev| prev.general_category() == GeneralCategory::DecimalNumber) {
        start -= 1;
    }
    Ok(char::from_digit((u32::from(ch) - start) % 10, 10))
}

/// `repr(str)` for the column named in a numeric note.
pub(super) fn quoted(text: &str) -> Result<String, Reason> {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for ch in text.chars() {
        if !fold::settled(ch) {
            return Err(Reason::ArgsUnported);
        }
        match ch {
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            '\n' => out.push_str("\\n"),
            '\\' => out.push_str("\\\\"),
            ch if ch == quote => {
                out.push('\\');
                out.push(ch);
            }
            ch if ch != ' ' && matches!(ch.general_category_group(),
                GeneralCategoryGroup::Other | GeneralCategoryGroup::Separator) =>
            {
                let code = u32::from(ch);
                let escaped = match code {
                    0..=0xff => write!(out, "\\x{code:02x}"),
                    0x100..=0xffff => write!(out, "\\u{code:04x}"),
                    _ => write!(out, "\\U{code:08x}"),
                };
                escaped.expect("writing to a String cannot fail");
            }
            ch => out.push(ch),
        }
    }
    out.push(quote);
    Ok(out)
}
