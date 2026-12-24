//! One page's entry in the block, the forms that it can take, and the fit (`subject_records._attach`).

use std::collections::BTreeMap;

use serde::Deserialize;

use super::super::manifest::{Column, Subject};
use super::super::records::read::compact;
use super::sums::{Newest, Sums};
use crate::json::J;
use crate::links;
use crate::protocol::Reason;

pub const KEY: &str = "subject_records";

/// The most of each thing in the block, as Python's constants set them.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Most {
    /// The entries that carry numbers.
    pub entries: usize,
    pub leads: usize,
    description_chars: usize,
    pub title_chars: usize,
    pub reference_chars: usize,
}

/// The sentences and names that Python puts in the block.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Texts {
    pub capped: String,
    no_room: String,
    pub unsummable: String,
    at_or_before: String,
    /// The members that say a row's age (`record_currency`).
    changed: String,
    basis: String,
    passed: String,
}

/// All that an entry is made with.
pub struct Maker<'a> {
    pub most: &'a Most,
    pub texts: &'a Texts,
    /// The symbol of each unit of the vocabulary.
    pub units: &'a BTreeMap<String, String>,
}

/// The page, its collection and the method that an entry names.
pub struct Head {
    pub anchor: (String, String),
    pub collection: (String, String),
    pub method: Option<J>,
}

type Members = Vec<(&'static str, J)>;

impl Head {
    fn members(&self) -> Members {
        let named = |(reference, title): &(String, String)| {
            J::obj([("ref", J::str(reference)), ("title", J::str(title))])
        };
        vec![("anchor", named(&self.anchor)), ("collection", named(&self.collection))]
    }

    fn stub(&self, reason: &str) -> J {
        let members = [("reason", J::str(reason))].into_iter().chain(self.members());
        J::obj(members.chain([("state", J::str("omitted"))]))
    }
}

/// An entry's forms from the fullest to its stub, and the link field that its rows cite the page through.
pub struct Entry {
    pub reference: String,
    pub cites: (String, String),
    forms: Vec<J>,
}

impl Maker<'_> {
    /// A page past the first ones.
    pub fn capped(&self, head: &Head, cites: (String, String)) -> Entry {
        Entry { reference: head.anchor.0.clone(), cites, forms: vec![head.stub(&self.texts.capped)] }
    }

    /// The entry of a page whose rows add up, or whose rows no sum can hold.
    pub fn entry(
        &self, head: &Head, cites: (String, String), columns: &[Column], subject: &Subject,
        found: Option<(Sums, Vec<Newest>)>,
    ) -> Result<Entry, Reason> {
        let head_members = || head.members().into_iter().chain(head.method.clone().map(|method| ("method", method)));
        let mut forms = Vec::new();
        match found {
            Some((sums, newest)) => {
                let rows = newest.iter().map(|row| self.row(&cites.0, columns, row)).collect::<Result<Vec<_>, _>>()?;
                let whole = |rows: Option<Vec<J>>| {
                    let names = newest.iter().flat_map(|row| row.values.iter().map(|(name, _)| name));
                    let served = [&subject.measure].into_iter().chain(rows.iter().flat_map(|_| names.clone()));
                    let units = self.units(columns, served);
                    let summary = summary(head, subject, &sums, newest.first(), self.unit(columns, &subject.measure));
                    let described = columns.iter().find(|column| column.name == subject.measure);
                    let described = described.and_then(|column| column.description.as_deref()).map(|text| self.cut(text));
                    let described = described.filter(|text| !text.is_empty()).map(|text| ("description", J::str(text)));
                    let mut members: Members = vec![("summary", J::str(summary))];
                    members.extend(head_members());
                    let measure = [("field", J::str(&subject.measure))].into_iter().chain(described);
                    members.extend([("measure", J::obj(measure)), ("state", J::str("ready"))]);
                    if subject.state.is_some() {
                        let state = |group: &super::sums::Group| {
                            J::obj([
                                ("state", group.state.clone()),
                                ("sum", group.sum.clone().unwrap_or(J::Null)),
                                ("rows", J::Int(group.rows)),
                            ])
                        };
                        members.push(("by_state", J::Arr(sums.groups.iter().map(state).collect())));
                    }
                    let total = sums.total.clone().unwrap_or(J::Null);
                    members.push(("total", J::obj([("sum", total), ("rows", J::Int(sums.rows))])));
                    let undated = subject.order.as_ref().map(|_| ("order", J::Int(sums.unknown_order)));
                    let unknown = [("measure", J::Int(sums.unknown_measure))].into_iter().chain(undated);
                    members.push(("unknown", J::obj(unknown)));
                    members.extend(rows.map(|rows| ("newest", J::Arr(rows))));
                    members.extend(units);
                    J::obj(members)
                };
                if subject.recent > 0 {
                    forms.push(whole(Some(rows)));
                }
                forms.push(whole(None));
            }
            None => {
                let members = [("reason", J::str(&self.texts.unsummable))].into_iter().chain(head_members());
                forms.push(J::obj(members.chain([("state", J::str("unavailable"))])));
            }
        }
        forms.push(head.stub(&self.texts.no_room));
        Ok(Entry { reference: head.anchor.0.clone(), cites, forms })
    }

    /// A newest row with its age (`record_currency.mark`), whose members step aside for the collection's own fields.
    fn row(&self, collection: &str, columns: &[Column], row: &Newest) -> Result<J, Reason> {
        let slot = |name: &str| {
            let taken = |name: &str| matches!(name, "ref" | "values") || columns.iter().any(|column| column.name == name);
            let mut name = name.to_owned();
            while taken(&name) {
                name.insert_str(0, "row_");
            }
            name
        };
        let reference = links::row_ref("records", collection, &row.item).ok_or(Reason::PageUnported)?;
        let mut members = vec![
            ("ref".to_owned(), J::str(reference)),
            ("values".to_owned(), J::Obj(row.values.clone())),
            (slot(&self.texts.changed), J::str(&row.changed)),
        ];
        if row.bound {
            members.push((slot(&self.texts.basis), J::str(&self.texts.at_or_before)));
        }
        if !row.notes.is_empty() {
            members.push((slot(&self.texts.passed), J::Arr(row.notes.iter().map(J::str).collect())));
        }
        Ok(J::Obj(members))
    }

    fn cut(&self, text: &str) -> String {
        match text.char_indices().nth(self.most.description_chars) {
            None => text.to_owned(),
            Some(_) => {
                let kept: String = text.chars().take(self.most.description_chars - 1).collect();
                format!("{}\u{2026}", kept.trim_end_matches(crate::fold::is_space))
            }
        }
    }

    fn unit(&self, columns: &[Column], name: &str) -> Option<&str> {
        let unit = columns.iter().find(|column| column.name == name)?.unit.as_ref()?;
        self.units.get(unit).map(String::as_str)
    }

    /// `measurement_units.shown` of the fields that the entry serves.
    fn units<'n>(&self, columns: &[Column], served: impl Iterator<Item = &'n String>) -> Members {
        let (mut known, mut unknown): (Vec<(String, J)>, Vec<(String, J)>) = (Vec::new(), Vec::new());
        for name in served {
            let declared = columns.iter().find(|column| column.name == *name).and_then(|column| column.unit.as_ref());
            let Some(unit) = declared.filter(|_| !known.iter().chain(&unknown).any(|(shown, _)| shown == name)) else {
                continue;
            };
            match self.units.get(unit) {
                Some(symbol) => known.push((name.clone(), J::str(symbol))),
                None => unknown.push((name.clone(), J::str(unit))),
            }
        }
        let members = [("units", known), ("unresolved_units", unknown)];
        members.into_iter().filter(|(_, found)| !found.is_empty()).map(|(name, found)| (name, J::Obj(found))).collect()
    }
}

fn plural(count: i64) -> String {
    if count == 1 { "1 row".to_owned() } else { format!("{count} rows") }
}

/// A value in a sentence: a text as itself, and any other as its JSON.
fn said(value: &J) -> String {
    match value {
        J::Str(text) => text.clone(),
        value => compact(value),
    }
}

/// `_summary`: a ready entry in one sentence that the agent can repeat.
fn summary(head: &Head, subject: &Subject, sums: &Sums, newest: Option<&Newest>, unit: Option<&str>) -> String {
    let measure = &subject.measure;
    let amount = |value: &J| unit.map_or_else(|| said(value), |unit| format!("{} {unit}", said(value)));
    let (reference, title) = &head.anchor;
    let total = match &sums.total {
        Some(total) => format!("{measure} sums to {}", amount(total)),
        None => format!("no {measure} is known"),
    };
    let named = if title.is_empty() { reference } else { title };
    let mut text = format!("{named} in {}: {total} over {}", head.collection.1, plural(sums.rows));
    if let Some(state) = subject.state.as_ref().filter(|_| !sums.groups.is_empty()) {
        let groups: Vec<String> = sums
            .groups
            .iter()
            .map(|group| {
                let led = if group.state == J::Null { format!("no {state} ") } else { format!("{} ", said(&group.state)) };
                let sum = group.sum.as_ref().map_or_else(|| format!("no known {measure}"), amount);
                format!("{led}{sum} over {}", plural(group.rows))
            })
            .collect();
        text.push_str(&format!(" ({})", groups.join(", ")));
    }
    let unknown = [(Some(measure), sums.unknown_measure), (subject.order.as_ref(), sums.unknown_order)];
    for (field, count) in unknown {
        if let Some(field) = field.filter(|_| count > 0) {
            let has = if count == 1 { "has" } else { "have" };
            text.push_str(&format!("; {} {has} no {field}", plural(count)));
        }
    }
    let latest = newest.zip(subject.order.as_ref()).and_then(|(row, order)| {
        row.values.iter().find(|(name, value)| name == order && *value != J::Null).map(|(_, value)| (order, value))
    });
    if let Some((order, value)) = latest {
        text.push_str(&format!("; newest {order} {}", said(value)));
    }
    text + "."
}

fn length(value: &J) -> i64 {
    compact(value).chars().count() as i64
}

/// The key of the block in the packet, with its colon and its comma.
fn keyed(block: &J) -> i64 {
    (format!("\"{KEY}\":,").len()) as i64 + length(block)
}

/// The block that fits.
pub struct Fitted {
    pub block: J,
    pub charge: i64,
    /// The pages whose newest rows it lists, each with the field that those rows cite it through.
    pub listed: Vec<(String, (String, String))>,
}

/// The fullest form of each entry that the room holds, in order. None when not even the block's frame fits.
pub fn fit(entries: &[Entry], room: i64) -> Option<Fitted> {
    let block = |kept: Vec<J>, omitted: usize| J::obj([("entries", J::Arr(kept)), ("omitted", J::Int(omitted as i64))]);
    let mut spent = keyed(&block(Vec::new(), entries.len()));
    if entries.is_empty() || spent > room {
        return None;
    }
    let (mut kept, mut omitted, mut listed) = (Vec::new(), 0, Vec::new());
    for entry in entries {
        let form = entry.forms.iter().find(|form| spent + length(form) < room);
        let state = |form: &J| match form.get("state") {
            Some(J::Str(state)) => state.clone(),
            _ => String::new(),
        };
        if form.is_none_or(|form| state(form) == "omitted") {
            omitted += 1;
        }
        let Some(form) = form else { continue };
        spent += length(form) + 1;
        if state(form) == "ready" && matches!(form.get("newest"), Some(J::Arr(rows)) if !rows.is_empty()) {
            listed.push((entry.reference.clone(), entry.cites.clone()));
        }
        kept.push(form.clone());
    }
    let block = block(kept, omitted);
    Some(Fitted { charge: keyed(&block), block, listed })
}
