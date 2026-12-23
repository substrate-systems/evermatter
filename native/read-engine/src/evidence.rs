//! The version of a retained page (`provenance.evidence_version`): a digest of its typed frontmatter and its body
//! that no backlink changes.

use crate::calendar::{iso_date, Day};
use crate::json::J;
use crate::sha256;
use crate::yaml::Y;

/// None where Python finds a value that it cannot bind, and leaves the field out.
pub fn version(frontmatter: &Y, body: &str) -> Option<String> {
    let Y::Map(entries) = frontmatter else {
        return None;
    };
    // The backlink that an ingest writes; every other key is the page's own.
    let kept = entries.iter().filter(|(key, _)| key != "ingested_into").cloned().collect();
    let bound = J::Arr(vec![J::str("exomem-evidence-v1"), typed(&Y::Map(kept))?, J::str(body)]);
    Some(sha256::hex_digest(text(&bound).as_bytes()))
}

fn text(value: &J) -> String {
    let mut out = String::new();
    value.write_compact(&mut out, false);
    out
}

/// `provenance._canonical_value`: the value beside the name of its Python type.
fn typed(value: &Y) -> Option<J> {
    let (kind, value) = match value {
        Y::Null => ("NoneType", J::Null),
        Y::Bool(value) => ("bool", J::Bool(*value)),
        Y::Int(value) => ("int", J::Int(*value)),
        Y::Float(value) => ("float", J::Float(Some(*value).filter(|value| value.is_finite())?)),
        Y::Str(value) => ("str", J::str(value)),
        Y::Time(value) if !value.contains('T') => ("date", J::str(value)),
        Y::Time(value) => ("datetime", J::Str(utc(value)?)),
        Y::Seq(items) => ("list", J::Arr(items.iter().map(typed).collect::<Option<_>>()?)),
        Y::Map(entries) => {
            let mut pairs = Vec::new();
            for (key, value) in entries {
                let key = J::Arr(vec![J::str("str"), J::str(key)]);
                pairs.push((text(&key), J::Arr(vec![key, typed(value)?])));
            }
            pairs.sort_by(|left, right| left.0.cmp(&right.0));
            ("dict", J::Arr(pairs.into_iter().map(|(_, pair)| pair).collect()))
        }
    };
    Some(J::Arr(vec![J::str(kind), value]))
}

/// `stamp.astimezone(UTC).isoformat()` of a timestamp as `yaml` writes it. One without an offset stays as it is.
fn utc(stamp: &str) -> Option<String> {
    // `YYYY-MM-DDTHH:MM:SS`, an optional fraction, then `Z` or `+HH:MM`.
    let Some(zone) = stamp.rfind(['Z', '+', '-']).filter(|at| *at >= 19) else {
        return Some(stamp.to_owned());
    };
    let number = |from: usize| stamp.get(from..from + 2)?.parse::<i64>().ok();
    let ahead = match stamp.as_bytes()[zone] {
        b'Z' => 0,
        sign => (number(zone + 1)? * 60 + number(zone + 4)?) * if sign == b'-' { -1 } else { 1 },
    };
    let minutes = iso_date(&stamp[..10])?.ordinal() * 1440 + number(11)? * 60 + number(14)? - ahead;
    let day = Day::from_ordinal(minutes.div_euclid(1440))?.iso();
    let minute = minutes.rem_euclid(1440);
    Some(format!("{day}T{:02}:{:02}{}+00:00", minute / 60, minute % 60, &stamp[16..zone]))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a day lost where the offset crosses midnight, and an offset dropped or kept.
    #[test]
    fn a_timestamp_is_bound_in_utc() {
        for (stamp, bound) in [
            ("2026-12-21T01:30:05.500000+02:00", Some("2026-12-20T23:30:05.500000+00:00")),
            ("2026-12-31T22:00:00-05:30", Some("2027-01-01T03:30:00+00:00")),
            ("2026-12-21T10:00:00Z", Some("2026-12-21T10:00:00+00:00")),
            ("2026-12-21T10:00:00.000001", Some("2026-12-21T10:00:00.000001")),
            ("0001-01-01T00:00:00+01:00", None),
        ] {
            assert_eq!(utc(stamp).as_deref(), bound, "{stamp}");
        }
    }
}
