//! What a call of `create_note` says in `fields` and `domain`, as lines of the new page's header
//! (`public_tools._create_note`, `note._validate`, `note._FIELD_LINES`).
//!
//! Python states the fields of each type (`evermatter.save_state_typed`). A value that it refuses, that changes a
//! registry or that a page would hold in another form gives the call back.

use std::collections::BTreeSet;

use serde::Deserialize;
use serde_json::{Map, Value};

use super::{back, require};
use crate::derive::text::is_line_end;
use crate::derive::unicode::{casefold, strip};
use crate::derive::units::calendar_date;
use crate::edge::text::typed::{is_bare, line, top, Spelling};
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;

/// `note.summary_refusal`.
const MAX_SUMMARY: usize = 1_024;
/// How much of a date says its month.
pub const MONTH: usize = "2026-03".len();

/// What a new note of one type takes.
#[derive(Deserialize)]
pub struct Takes {
    /// In the order of their lines.
    fields: Vec<Field>,
    /// The registered topics. Any other word changes a registry, or stands for one of these.
    topics: BTreeSet<String>,
    /// The field with the domain or the medium by which the type files its pages.
    filed_by: Option<String>,
}

#[derive(Deserialize)]
struct Field {
    name: String,
    kind: Kind,
    spelling: Spelling,
    /// The values that the type accepts, or None where it takes any.
    values: Option<BTreeSet<String>>,
    /// Whether the line follows the dates of the page, and not its projects.
    is_lead: bool,
    is_required: bool,
    /// Whether the file name starts with the month of the value.
    opens_name: bool,
    /// The line of a note whose call does not give the field.
    absent: Option<String>,
    /// Whether the line of the note in the index names the value.
    is_listed: bool,
    /// Whether its entry in the log does.
    is_logged: bool,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Kind {
    Text,
    Day,
    Number,
    /// The key of a registry, which a caller may write in any case.
    Key,
}

/// The lines that a call adds to the header of its page, by their place.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Typed {
    /// Below the title.
    pub top: Vec<String>,
    /// Below the dates.
    pub lead: Vec<String>,
    /// Below the projects.
    pub tail: Vec<String>,
    /// The value that the index names.
    pub listed: Option<String>,
    /// What the log says of the fields.
    pub logged: String,
    /// The field that files the page, and its value.
    pub filed: Option<(String, String)>,
    /// The month with which the file name starts.
    pub month: Option<String>,
}

/// `is_plain` says whether Python stores a text as it is.
pub fn read(
    fields: Option<Map<String, Value>>,
    domain: Option<String>,
    takes: Option<&Takes>,
    is_plain: impl Fn(&str) -> bool,
) -> Result<Typed, Refusal> {
    let mut fields = fields.unwrap_or_default();
    let Some(takes) = takes else {
        require(fields.is_empty() && domain.is_none(), ArgsUnported)?;
        return Ok(Typed::default());
    };
    let mut given = |name: &str| fields.remove(name).filter(|value| !value.is_null());
    let summary = given("summary").map(summary).transpose()?;
    // A link in the header would relate the page.
    require(summary.as_ref().is_none_or(|text| is_plain(text) && !text.contains("[[")), ArgsUnported)?;
    let topics = takes.topics(given("topics"), domain)?;
    let top = top(summary.as_deref(), topics.as_deref()).ok_or_else(|| back(ArgsUnported))?;
    let mut typed = Typed { top, ..Typed::default() };
    if let Some(name) = &takes.filed_by {
        let value = text(given(name).ok_or_else(|| back(ArgsUnported))?)?;
        // Python writes the value into the header, the index and the log as it stands.
        require(is_plain(&value) && is_bare(&value) && !value.contains("[["), ArgsUnported)?;
        typed.filed = Some((name.clone(), value));
    }
    for field in &takes.fields {
        let line = match given(&field.name) {
            Some(value) => {
                let value = field.read(value)?;
                require(is_plain(&value), ArgsUnported)?;
                let line = line(&field.name, &value, field.spelling).ok_or_else(|| back(ArgsUnported))?;
                if field.opens_name {
                    typed.month = Some(value.chars().take(MONTH).collect());
                }
                if field.is_logged {
                    typed.logged.push_str(&format!(" {}={value}.", field.name));
                }
                if field.is_listed {
                    // Python lists several in an order that is not the order of the type's fields.
                    require(typed.listed.is_none(), ArgsUnported)?;
                    typed.listed = Some(value);
                }
                Some(line)
            }
            None => {
                require(!field.is_required, ArgsUnported)?;
                field.absent.clone()
            }
        };
        if field.is_lead { &mut typed.lead } else { &mut typed.tail }.extend(line);
    }
    // Python passes over some fields that the type does not have, and refuses the others.
    require(fields.is_empty(), ArgsUnported)?;
    Ok(typed)
}

fn text(value: Value) -> Result<String, Refusal> {
    match value {
        Value::String(text) => Ok(text),
        _ => Err(back(ArgsUnported)),
    }
}

/// `note.folded_summary`, for a summary that Python takes.
fn summary(value: Value) -> Result<String, Refusal> {
    let folded = folded(&text(value)?);
    require(folded.chars().count() <= MAX_SUMMARY && !folded.contains(is_line_end), ArgsUnported)?;
    Ok(folded)
}

/// `one_line.fold_line_breaks`: each run of line breaks and tabs, with the blanks right around it, as one blank.
fn folded(text: &str) -> String {
    let is_break = |c: char| matches!(c, '\r' | '\n' | '\t' | '\u{2028}' | '\u{2029}');
    let (mut line, mut rest) = (String::with_capacity(text.len()), text);
    while let Some(at) = rest.find(is_break) {
        line.push_str(rest[..at].trim_end_matches(' '));
        line.push(' ');
        rest = rest[at..].trim_start_matches(is_break).trim_start_matches(' ');
    }
    line.push_str(rest);
    strip(&line).to_owned()
}

impl Takes {
    /// `public_tools._topics_with_domain` and `vocabulary_resolution.plan_topic_registrations`: each topic once.
    fn topics(&self, sent: Option<Value>, domain: Option<String>) -> Result<Option<Vec<String>>, Refusal> {
        let sent = match sent {
            None if domain.is_none() => return Ok(None),
            None => Vec::new(),
            Some(Value::Array(topics)) => topics.into_iter().map(text).collect::<Result<_, _>>()?,
            Some(topic) => vec![text(topic)?],
        };
        let mut topics = Vec::new();
        for topic in sent.into_iter().chain(domain) {
            require(self.topics.contains(&topic), ArgsUnported)?;
            if !topics.contains(&topic) {
                topics.push(topic);
            }
        }
        Ok(Some(topics))
    }
}

impl Field {
    /// The value as Python would store it.
    fn read(&self, value: Value) -> Result<String, Refusal> {
        let value = match self.kind {
            Kind::Number => number(value).ok_or_else(|| back(ArgsUnported))?,
            Kind::Text => text(value)?,
            Kind::Key => casefold(strip(&text(value)?)),
            Kind::Day => {
                let day = text(value)?;
                let read = calendar_date(Some(&day)).map(|read| read.iso());
                require(read.as_ref() == Some(&day), ArgsUnported)?;
                day
            }
        };
        // Python leaves out some blank values and refuses others.
        require(!strip(&value).is_empty(), ArgsUnported)?;
        require(self.values.as_ref().is_none_or(|values| values.contains(&value)), ArgsUnported)?;
        Ok(value)
    }
}

/// A whole number, as such or as the text that Python would write for it.
fn number(value: Value) -> Option<String> {
    let number = match &value {
        Value::Number(number) => number.as_i64()?,
        Value::String(text) => text.parse::<i64>().ok().filter(|number| number.to_string() == *text)?,
        _ => return None,
    };
    Some(number.to_string())
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use serde_json::json;

    use super::*;
    use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
    use crate::json::J;

    /// The file of calls, each with what Python states of its type.
    const TYPED: &str = "EVERMATTER_NOTE_TYPED";

    #[test]
    #[ignore = "native/test_note_typed.py gives the calls and runs it"]
    fn read_the_fields() {
        let file = PathBuf::from(std::env::var_os(TYPED).expect("the file of calls"));
        let calls: Vec<Value> = serde_json::from_slice(&std::fs::read(&file).expect("the calls")).expect("JSON");
        let lines = |lines: Vec<String>| J::Arr(lines.into_iter().map(J::Str).collect());
        let made = calls.iter().map(|call| {
            let takes = Takes::deserialize(&call["takes"]).expect("what a type takes");
            let fields = call["fields"].as_object().cloned();
            match read(fields, call["domain"].as_str().map(str::to_owned), Some(&takes), |_| true) {
                Ok(Typed { top, lead, tail, listed, logged, filed, month }) => {
                    let filed = filed.map_or(Vec::new(), |(name, value)| vec![name, value]);
                    let listed = listed.into_iter().collect();
                    J::Arr([top, lead, tail, listed, vec![logged], filed, Vec::from_iter(month)].map(lines).into())
                }
                Err(refusal) => J::str(refusal.as_str()),
            }
        });
        std::fs::write(file.with_extension("made"), dumps(&J::Arr(made.collect()), UNICODE_COMPACT)).expect("written");
    }

    /// A type that a door of an older release states without its values: a field that passed would be lost.
    #[test]
    fn a_type_without_stated_values_takes_none() {
        let fields = |value: Value| value.as_object().cloned();
        assert_eq!(read(None, None, None, |_| true), Ok(Typed::default()));
        assert_eq!(read(fields(json!({})), None, None, |_| true), Ok(Typed::default()));
        assert!(read(fields(json!({"summary": "a"})), None, None, |_| true).is_err());
        assert!(read(None, Some("harbor".to_owned()), None, |_| true).is_err());
    }

    /// Python takes a secret out of every text of a page.
    #[test]
    fn a_text_that_python_changes_gives_the_call_back() {
        let field = json!({"name": "hull", "kind": "text", "spelling": "quoted", "values": null, "is_lead": true,
                           "is_required": false, "opens_name": false, "absent": null, "is_listed": false, "is_logged": false});
        let takes = Takes::deserialize(json!({"fields": [field], "topics": []})).expect("what a type takes");
        for name in ["summary", "hull"] {
            let made = |text: &str| {
                let fields = json!({ name: text }).as_object().cloned();
                read(fields, None, Some(&takes), |text| !text.contains("secret"))
            };
            assert!(made("oak").is_ok() && made("a secret").is_err(), "{name}");
        }
    }
}
