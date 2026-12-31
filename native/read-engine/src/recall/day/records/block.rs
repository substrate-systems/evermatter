//! The entries of the Records block, their forms from the fullest to the smallest, and the fit (`records_digest._attach`).

use std::collections::BTreeMap;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;

use super::super::agenda::day::{split, Zone};
use super::super::aged::notes;
use super::call::Template;
use super::reach::Reach;
use super::read::{compact, Found, Order, Page, Read, Row, Why};

pub const KEY: &str = "records";

/// The most of each thing in the block, as Python's constants and the vault's conventions set them.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Most {
    chars: i64,
    /// The collections whose rows are read.
    pub collections: usize,
    /// The collections that the block lists.
    listed: usize,
    /// The rows with a passed date that a sentence names.
    noted: usize,
    /// The largest exact total.
    counted: i64,
}

/// The sentences and names that Python puts in the block.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Texts {
    /// By the route of a weak reach: why its rows are not read.
    weak: BTreeMap<String, String>,
    served_above: String,
    capped: String,
    no_room_rows: String,
    no_room: String,
    block_unavailable: String,
    not_read: String,
    too_large: String,
    key_not_shown: String,
    building: String,
    /// What stands for the order of a collection that has no date: in an entry, and in a query.
    last_change: String,
    last_change_order: String,
    at_or_before: String,
}

/// The calls that read a collection: the plain one, and the one with a query.
pub struct Calls {
    pub plain: Template,
    pub query: Template,
}

/// All that a form is made with.
pub struct Maker<'a> {
    pub most: &'a Most,
    pub texts: &'a Texts,
    pub calls: &'a Calls,
    /// The symbol of each unit of the vocabulary.
    pub units: &'a BTreeMap<String, String>,
    pub zone: &'a Zone,
    /// The Unix time of the recall.
    pub now: i64,
}

/// One entry before it is fitted.
pub struct Item {
    pub reach: Reach,
    pub what: What,
}

pub enum What {
    Read(Read),
    /// A strong reach past the first ones, whose rows are not read.
    Omitted,
    Weak,
}

/// The block with the characters that it takes of the packet's budget. None when not even its frame fits, which the
/// reply's own gaps then say.
pub struct Fitted {
    pub block: Option<(J, i64)>,
    pub cuts: Vec<(String, J)>,
}

/// A form of an entry: a number of rows with their first values, or a line without rows.
#[derive(Clone, Copy)]
enum Form {
    Rows(usize, usize),
    Header(&'static str, Line),
}

#[derive(Clone, Copy)]
enum Line {
    Weak,
    Capped,
    NoRoomRows,
    NoRoom,
    Because(Why),
}

const UNREAD: &str = "header";
const UNAVAILABLE: &str = "unavailable";
const OMITTED: &str = "omitted";
const NO_ROOM: &str = "no_room";
const READY: &str = "ready";
const PARTIAL: &str = "partial";

impl Item {
    fn title(&self) -> &str {
        let read = match &self.what {
            What::Read(read) => read.title.as_str(),
            What::Omitted | What::Weak => "",
        };
        let mut names = [read, &self.reach.title].into_iter().filter(|name| !name.is_empty());
        names.next().unwrap_or(self.reach.selector())
    }

    fn page(&self) -> Option<&Page> {
        match &self.what {
            What::Read(Read { found: Found::Rows(page), .. }) => Some(page),
            _ => None,
        }
    }

    /// Whether its rows could not be read this time.
    pub fn unavailable(&self) -> bool {
        matches!(self.what, What::Read(Read { found: Found::Nothing(Why::Building), .. }))
    }

    /// The forms from the fullest to the smallest. The last one is a line without rows.
    fn forms(&self) -> Vec<Form> {
        let page = match &self.what {
            What::Omitted => return vec![Form::Header(OMITTED, Line::Capped)],
            What::Weak => return vec![Form::Header(UNREAD, Line::Weak)],
            What::Read(Read { found: Found::Nothing(why), .. }) => {
                let state = if *why == Why::Building { UNAVAILABLE } else { UNREAD };
                return vec![Form::Header(state, Line::Because(*why))];
            }
            What::Read(Read { found: Found::Rows(page), .. }) => page,
        };
        let wide = wide(page);
        let mut shapes: Vec<(usize, usize)> = (1..=page.rows.len()).rev().map(|count| (count, wide)).collect();
        shapes.extend([6, 3, 1, 0].into_iter().filter(|fields| *fields < wide).map(|fields| (1, fields)));
        if page.rows.is_empty() {
            shapes = vec![(0, 0)];
        }
        let mut forms: Vec<Form> = shapes.into_iter().map(|(count, fields)| Form::Rows(count, fields)).collect();
        forms.push(Form::Header(UNREAD, Line::NoRoomRows));
        forms
    }
}

/// The most values that a row of the page has.
fn wide(page: &Page) -> usize {
    page.rows.iter().map(|row| row.values.len()).max().unwrap_or(0)
}

fn size(entry: &J) -> i64 {
    compact(entry).chars().count() as i64 + 1
}

fn plural(count: i64) -> String {
    if count == 1 { format!("{count} row") } else { format!("{count} rows") }
}

/// A served entry, with what the block's own state and the cuts ask of it.
struct Entry {
    entry: J,
    size: i64,
    state: &'static str,
    /// Whether it shows all the rows of its collection.
    whole: bool,
}

impl Maker<'_> {
    /// Take each entry's fullest form that fits, while every later entry keeps room for its line without rows. `room` is
    /// what the packet has left. A block with a strong reach has a room of its own and takes nothing of the packet's.
    pub fn fit(&self, items: &[Item], room: i64) -> Result<Fitted, Reason> {
        let own = items.iter().any(|item| item.reach.strong());
        let room = if own { self.most.chars } else { room.min(self.most.chars) };
        let (listed, beyond) = items.split_at(items.len().min(self.most.listed));
        let mut omitted = beyond.len();
        let cut = |item: &Item| (item.title().to_owned(), self.arguments(item, true));
        let widest = J::obj([
            ("state", J::str(UNAVAILABLE)),
            ("reason", J::str(&self.texts.block_unavailable)),
            ("entries", J::Arr(Vec::new())),
            ("omitted", J::Int(items.len() as i64)),
        ]);
        let mut spent = keyed(&widest);
        if spent > room {
            let cuts = items.iter().filter(|item| item.reach.strong()).map(cut).collect();
            return Ok(Fitted { block: None, cuts });
        }
        let mut forms = Vec::with_capacity(listed.len());
        for item in listed {
            let mut fuller = item.forms();
            let last = fuller.pop().ok_or(Reason::BadFrame)?;
            forms.push((fuller, self.entry(item, last)?));
        }
        let mut tail: i64 = forms.iter().map(|(_, bare)| bare.size).sum();
        let mut kept: Vec<Option<Entry>> = Vec::with_capacity(listed.len());
        for (item, (fuller, bare)) in listed.iter().zip(forms) {
            tail -= bare.size;
            let mut fitted = None;
            for form in fuller {
                let entry = self.entry(item, form)?;
                if spent + entry.size + tail <= room {
                    fitted = Some(entry);
                    break;
                }
            }
            if fitted.is_none() && spent + bare.size + tail <= room {
                fitted = Some(bare);
            }
            if fitted.is_none() {
                let stub = self.entry(item, Form::Header(NO_ROOM, Line::NoRoom))?;
                fitted = (spent + stub.size <= room).then_some(stub);
            }
            omitted += usize::from(fitted.as_ref().is_none_or(|entry| matches!(entry.state, OMITTED | NO_ROOM)));
            spent += fitted.as_ref().map_or(0, |entry| entry.size);
            kept.push(fitted);
        }
        let above = |item: &Item| matches!(item.what, What::Read(Read { found: Found::Nothing(Why::ServedAbove), .. }));
        let lacks = |(item, entry): (&Item, &Option<Entry>)| {
            item.reach.strong() && !above(item) && !entry.as_ref().is_some_and(|entry| entry.whole)
        };
        let mut cuts: Vec<(String, J)> =
            listed.iter().zip(&kept).filter(|pair| lacks(*pair)).map(|(item, _)| cut(item)).collect();
        cuts.extend(beyond.iter().filter(|item| item.reach.strong()).map(cut));

        let strong = listed.iter().zip(&kept).filter(|(item, _)| item.reach.strong());
        let mut states = strong.filter_map(|(_, entry)| entry.as_ref()).map(|entry| entry.state).peekable();
        let unread = states.peek().is_some() && states.all(|state| state == UNAVAILABLE);
        let lacking = |entry: &Entry| matches!(entry.state, PARTIAL | UNAVAILABLE | OMITTED | NO_ROOM);
        let state = match () {
            _ if unread => UNAVAILABLE,
            _ if omitted > 0 || kept.iter().flatten().any(lacking) => PARTIAL,
            _ => READY,
        };
        let mut block = vec![("state", J::str(state))];
        if unread {
            block.push(("reason", J::str(&self.texts.block_unavailable)));
        }
        block.push(("entries", J::Arr(kept.into_iter().flatten().map(|entry| entry.entry).collect())));
        block.push(("omitted", J::Int(omitted as i64)));
        let block = J::obj(block);
        let charge = if own { 0 } else { keyed(&block) };
        Ok(Fitted { block: Some((block, charge)), cuts })
    }

    fn entry(&self, item: &Item, form: Form) -> Result<Entry, Reason> {
        let (state, summary, more, whole) = match (form, item.page()) {
            (Form::Rows(count, fields), Some(page)) => {
                let state = if page.total.is_some() { READY } else { PARTIAL };
                let whole = page.total.is_some_and(|total| total <= count as i64);
                (state, self.sentence(item, page, count)?, self.rows(page, count, fields, whole)?, whole)
            }
            (Form::Header(state, line), _) => {
                let reason = match line {
                    Line::Weak => self.texts.weak.get(item.reach.route.name()).ok_or(Reason::BadFrame)?,
                    Line::Capped => &self.texts.capped,
                    Line::NoRoomRows => &self.texts.no_room_rows,
                    Line::NoRoom => &self.texts.no_room,
                    Line::Because(Why::ServedAbove) => &self.texts.served_above,
                    Line::Because(Why::NotRead) => &self.texts.not_read,
                    Line::Because(Why::TooLarge) => &self.texts.too_large,
                    Line::Because(Why::KeyNotShown) => &self.texts.key_not_shown,
                    Line::Because(Why::Building) => &self.texts.building,
                };
                let summary = format!("{}: {reason} Read it with: {}.", item.title(), self.call(item)?);
                (state, summary, Vec::new(), false)
            }
            (Form::Rows(..), None) => return Err(Reason::BadFrame),
        };
        let Reach { route, reference, path, via, .. } = &item.reach;
        let named = reference.as_ref().or(path.as_ref()).map_or("", String::as_str);
        let mut entry = vec![
            ("summary", J::Str(summary)),
            ("collection", J::obj([("title", J::str(item.title())), ("ref", J::str(named))])),
            ("reached_by", J::str(route.name())),
            ("state", J::str(state)),
        ];
        entry.extend(more);
        entry.extend(via.as_ref().map(|via| ("via", J::str(via))));
        let entry = J::obj(entry);
        Ok(Entry { size: size(&entry), entry, state, whole })
    }

    /// The members of an entry that shows its first `count` rows, each with its first `fields` values.
    fn rows(&self, page: &Page, count: usize, fields: usize, whole: bool) -> Result<Vec<(&'static str, J)>, Reason> {
        let (day, seconds) = split(self.now).ok_or(Reason::BadFrame)?;
        let read_at = format!("{day}T{:02}:{:02}:{:02}Z", seconds / 3_600, seconds / 60 % 60, seconds % 60);
        let order = match &page.order {
            Order::By(field) => field,
            Order::LastChange => &self.texts.last_change,
        };
        let shown = &page.rows[..count];
        let mut members = vec![
            ("order", J::str(order)),
            ("read_at", J::Str(read_at)),
            ("total", page.total.map_or(J::Null, J::Int)),
            ("truncated", J::Bool(!whole)),
            ("rows", J::Arr(shown.iter().map(|row| self.row(row, fields)).collect())),
        ];
        if page.total.is_none() {
            members.push(("more_than", J::Int(self.most.counted)));
        }
        let left_rows = page.rows.len() - count;
        let left_fields = page.fields_left + if count > 0 { wide(page) - fields } else { 0 };
        if left_rows > 0 || left_fields > 0 {
            let left = [("rows", J::Int(left_rows as i64)), ("fields", J::Int(left_fields as i64))];
            members.push(("left_out", J::obj(left)));
        }
        let told = |name: &str| shown.iter().any(|row| row.values.iter().take(fields).any(|(known, _)| known == name));
        let (mut known, mut unknown) = (Vec::new(), Vec::new());
        for (name, unit) in page.units.iter().filter(|(name, _)| told(name)) {
            match self.units.get(unit) {
                Some(symbol) => known.push((name.clone(), J::str(symbol))),
                None => unknown.push((name.clone(), J::str(unit))),
            }
        }
        for (member, found) in [("units", known), ("unresolved_units", unknown)] {
            if !found.is_empty() {
                members.push((member, J::Obj(found)));
            }
        }
        Ok(members)
    }

    fn row(&self, row: &Row, fields: usize) -> J {
        let mut out = vec![("id", J::str(&row.id))];
        out.extend(row.key.as_ref().map(|key| ("key", J::str(key))));
        out.extend(row.reference.as_ref().map(|reference| ("ref", J::str(reference))));
        out.push(("changed", J::str(&row.changed)));
        if row.bound {
            out.push(("changed_basis", J::str(&self.texts.at_or_before)));
        }
        if !row.values.is_empty() && fields > 0 {
            out.push(("values", J::Obj(row.values.iter().take(fields).cloned().collect())));
        }
        J::obj(out)
    }

    /// A served entry in one sentence that the agent can repeat: how many rows, of how many, in what order, read when.
    fn sentence(&self, item: &Item, page: &Page, count: usize) -> Result<String, Reason> {
        let title = item.title();
        let (_, seconds) = split(self.now).ok_or(Reason::BadFrame)?;
        let when = format!("read at {:02}:{:02} UTC", seconds / 3_600, seconds / 60 % 60);
        let by = match &page.order {
            Order::By(field) => format!("by {field}"),
            Order::LastChange => "by last change".to_owned(),
        };
        let call = self.call(item)?;
        let rest = "read one page at a time with";
        let shown = count as i64;
        let lead = match page.total {
            Some(0) => format!("{title} holds no rows, {when}; read again with: {call}."),
            Some(total) if total <= shown => {
                format!("All {} of {title}, {by}, {when}; to read again: {call}.", plural(shown))
            }
            Some(total) => {
                format!("Showing {count} of {total} rows of {title}, newest {by}, {when}; {rest}: {call}.")
            }
            None => {
                let most = self.most.counted;
                format!("Showing {count} rows of {title}, newest {by}, {when} (more than {most} rows); {rest}: {call}.")
            }
        };
        Ok(match self.passed(&page.rows[..count])? {
            Some(noted) => format!("{lead} {noted}"),
            None => lead,
        })
    }

    /// `record_currency.summary`: the rows whose date passed after the row last changed, the last changed ones first.
    fn passed(&self, rows: &[Row]) -> Result<Option<String>, Reason> {
        let mut noted: Vec<(&str, String)> = Vec::new();
        for row in rows {
            let notes = notes(self.zone, self.now, &row.changed, &row.dates)?;
            if !notes.is_empty() {
                let label = row.key.as_ref().or(row.reference.as_ref()).unwrap_or(&row.id);
                noted.push((&row.changed, format!("{label}: {}", notes.join(", "))));
            }
        }
        if noted.is_empty() {
            return Ok(None);
        }
        noted.sort_by(|left, right| right.0.cmp(left.0));
        let rest = noted.len().saturating_sub(self.most.noted);
        let named: Vec<String> = noted.into_iter().take(self.most.noted).map(|(_, note)| note).collect();
        let more = match rest {
            0 => String::new(),
            1 => " 1 more row carries such a note.".to_owned(),
            _ => format!(" {rest} more rows carry such a note."),
        };
        Ok(Some(format!("A date passed since the row last changed: {}.{more}", named.join("; "))))
    }

    /// The query that reads the page and goes on from it (`records_digest._arguments`). None is the plain call.
    fn query(&self, item: &Item, columns: bool) -> Option<J> {
        let page = item.page().filter(|page| !page.rows.is_empty())?;
        let mut query = vec![("version", J::Int(1))];
        let last = page.order == Order::LastChange;
        if (columns || last) && !page.select.is_empty() {
            query.push(("select", J::Arr(page.select.iter().map(J::str).collect())));
        }
        let order = match &page.order {
            Order::By(field) => {
                J::Arr(vec![J::obj([("field", J::str(field)), ("direction", J::str("desc"))])])
            }
            Order::LastChange => J::str(&self.texts.last_change_order),
        };
        query.push(("order_by", order));
        Some(J::obj(query))
    }

    fn arguments(&self, item: &Item, columns: bool) -> J {
        let named = ("{collection}", J::str(item.reach.selector()));
        match self.query(item, columns) {
            Some(query) => self.calls.query.arguments(&[named, ("{query}", query)]),
            None => self.calls.plain.arguments(&[named]),
        }
    }

    fn call(&self, item: &Item) -> Result<String, Reason> {
        let named = ("{collection}", J::str(item.reach.selector()));
        match self.query(item, false) {
            Some(query) => self.calls.query.text(&[named, ("{query}", query)]),
            None => self.calls.plain.text(&[named]),
        }
    }
}

/// The characters of the block with its key in the packet.
fn keyed(block: &J) -> i64 {
    (format!("\"{KEY}\":,").len() + compact(block).chars().count()) as i64
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::super::reach::Route;
    use super::*;

    fn collection(at: i64, rows: i64) -> Item {
        let reach = Reach {
            route: Route::ExactAlias,
            title: String::new(),
            reference: None,
            path: Some(format!("Log {at}")),
            via: None,
            entity: false,
        };
        let row = |at: i64| Row {
            key: Some(format!("Row {at}")),
            reference: None,
            changed: "2030-02-01T00:00:00Z".to_owned(),
            bound: false,
            id: format!("id-{at}"),
            item: format!("item-{at}"),
            version: 1,
            values: vec![("note".to_owned(), J::str("a remark ".repeat(12)))],
            dates: Vec::new(),
        };
        let page = Page {
            order: Order::By("day".to_owned()),
            rows: (0..rows).map(row).collect(),
            total: Some(rows),
            fields_left: 0,
            select: vec!["day".to_owned(), "note".to_owned()],
            units: Vec::new(),
        };
        Item { reach, what: What::Read(Read { title: format!("Log {at}"), found: Found::Rows(Arc::new(page)) }) }
    }

    /// Catches a reply that leaves out rows of a collection that the turn names, and gives no call that reads the rest
    /// (`next_action` takes its call from the cuts), or that offers such a call for a collection that it shows whole.
    #[test]
    fn each_named_collection_that_is_not_shown_whole_is_a_cut() {
        let texts = Texts {
            weak: BTreeMap::new(),
            served_above: "above".to_owned(),
            capped: "capped".to_owned(),
            no_room_rows: "no room for rows".to_owned(),
            no_room: "no room".to_owned(),
            block_unavailable: "unavailable".to_owned(),
            not_read: "not read".to_owned(),
            too_large: "too large".to_owned(),
            key_not_shown: "key not shown".to_owned(),
            building: "building".to_owned(),
            last_change: "last change".to_owned(),
            last_change_order: "last_change".to_owned(),
            at_or_before: "at or before".to_owned(),
        };
        let calls = Calls {
            plain: Template::new(r#"{"tool":"read","args":{"collection":"{collection}"}}"#).unwrap(),
            query: Template::new(r#"{"tool":"read","args":{"collection":"{collection}","query":"{query}"}}"#)
                .unwrap(),
        };
        let zone = Zone { name: None, why: None, offsets: Vec::new(), until: 0 };
        let units = BTreeMap::new();
        let fit = |chars: i64, items: &[Item]| {
            let most = Most { chars, collections: 3, listed: 2, noted: 2, counted: 10_000 };
            let maker = Maker { most: &most, texts: &texts, calls: &calls, units: &units, zone: &zone, now: 0 };
            maker.fit(items, 0).unwrap()
        };
        let names = |fitted: &Fitted| fitted.cuts.iter().map(|(name, _)| name.clone()).collect::<Vec<_>>();
        let state = |fitted: &Fitted| match fitted.block.as_ref().and_then(|(block, _)| block.get("state")) {
            Some(J::Str(state)) => state.clone(),
            _ => String::new(),
        };

        let whole = fit(20_000, &[collection(0, 2), collection(1, 0)]);
        assert_eq!((state(&whole).as_str(), names(&whole)), ("ready", Vec::new()));

        let cut = fit(2_000, &[collection(0, 1), collection(1, 19)]);
        assert_eq!((state(&cut).as_str(), names(&cut)), ("ready", vec!["Log 1".to_owned()]));
        let call = compact(&cut.cuts[0].1);
        assert!(call.contains(r#""order_by":[{"field":"day","direction":"desc"}]"#), "{call}");
        assert!(call.contains(r#""select":["day","note"]"#), "{call}");

        // Past the listed ones, a collection is only counted. Its cut still names it.
        let beyond = fit(20_000, &[collection(0, 1), collection(1, 1), collection(2, 1)]);
        assert_eq!((state(&beyond).as_str(), names(&beyond)), ("partial", vec!["Log 2".to_owned()]));

        // Without room for the block's own frame there is no block, and nothing was shown.
        let none = fit(40, &[collection(0, 1), collection(1, 1)]);
        assert!(none.block.is_none());
        assert_eq!(names(&none), ["Log 0", "Log 1"]);
    }
}
