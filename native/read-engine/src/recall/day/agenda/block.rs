//! The agenda as the packet holds it, and how it is cut to its share (`agenda.block_for`).

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;

use super::rows::{keep, FollowUp, AGREED, ENDED, PARTS};

pub const KEY: &str = "agenda";

/// The texts and shares that the block is made with, each from its constant in `agenda.py`.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Texts {
    /// What the agent does with the rows of `agreed_undated`, and with a count of them alone.
    #[serde(rename = "move")]
    pub raise: String,
    pub move_alone: String,
    /// What the agent does with the rows that carry a mark.
    pub raise_rule: String,
    /// How the line that names the cut marked rows begins, beside the rule and without it, the characters of a title in
    /// it, and how many times its reserve the block with it may take.
    pub raise_more: String,
    pub raise_alone: String,
    pub raise_title: usize,
    pub raise_line_shares: i64,
    /// `declare_line` of one plan with the title `{plans}`.
    pub declare: String,
    pub declare_titles: usize,
    pub follow_up_tenths: i64,
    /// The words for each cause of a collection that is still warming.
    pub causes: BTreeMap<String, String>,
    pub commitment_field: String,
    pub status_field: String,
    /// The calls that read a plan and the Records collections, as the caller's surface spells them. The first one
    /// has `{collection}` for its collection, and that text alone for its filters.
    pub read_plan: String,
    pub read_records: String,
}

/// A row as the block shows it.
#[derive(Clone, Debug, Default)]
pub struct Shown {
    pub part: usize,
    pub collection: String,
    pub title: String,
    /// The title of the collection. None for a row that the store no longer has.
    pub label: Option<String>,
    pub state: Option<String>,
    pub starts: Option<String>,
    pub ends: Option<String>,
    pub due: Option<String>,
    pub id: Option<String>,
    /// The day and the words of a deferral that has passed.
    pub deferral: Option<(J, J)>,
    /// Whether the agent names this row unasked.
    pub raised: bool,
    /// Whether the row ends, so that `due` is its day to act by and `ends` its last day.
    pub ending: bool,
}

/// A plan that the agenda read.
#[derive(Clone, Debug, Default)]
pub struct Plan {
    pub title: String,
    pub follow_up: Option<FollowUp>,
    /// The agreed items without a date that it holds.
    pub agreed: i64,
}

/// What the agenda read of every collection (`agenda.Reading`).
#[derive(Clone, Debug, Default)]
pub struct Reading {
    pub day: String,
    /// The owner's day alone.
    pub today: String,
    pub counts: [i64; PARTS.len()],
    pub live: Vec<Shown>,
    pub agreed: Vec<Shown>,
    pub ended: Vec<String>,
    pub closed: i64,
    /// How many rows of the live parts each collection holds, by its title.
    pub per: BTreeMap<String, i64>,
    pub plans: BTreeMap<String, Plan>,
    pub put_off: i64,
    pub undeclared: BTreeMap<String, i64>,
    /// The plans among them that ask whose their rows are.
    pub unanswered: BTreeSet<String>,
    pub unknown: i64,
    pub in_records: BTreeSet<String>,
    pub warming: BTreeSet<String>,
    pub unavailable: BTreeSet<String>,
    pub undated: BTreeSet<String>,
    pub statuses: BTreeSet<String>,
    pub agreed_values: Vec<String>,
    pub open_statuses: Vec<String>,
    /// Each collection that the block can name or count a row of: the path of its manifest, its id and its generation.
    /// And each row that it can show: the same path, the key of the row and its version.
    pub from: Vec<(String, String, i64)>,
}

/// The characters that the block takes in a packet: its key, its body and the comma after it (`agenda.size`).
pub fn size(block: &J) -> i64 {
    (KEY.len() + 4 + compact(block).chars().count()) as i64
}

/// The agenda's counts in one sentence, with what was not checked (`agenda.counts_line`).
pub fn counts_line(block: &J, horizon: i64) -> String {
    let count = |part: &str| match block.get("counts").and_then(|counts| counts.get(part)) {
        Some(J::Int(count)) => *count,
        _ => 0,
    };
    let [today, waiting, overdue, next_days, ended, agreed] = PARTS;
    let follow_ups = format!("agreed follow-up{} for you with no date", if count(agreed) == 1 { "" } else { "s" });
    let moving: Vec<String> = [
        (today, "today"),
        (waiting, "waiting on someone"),
        (overdue, "overdue"),
        (next_days, &format!("in the next {horizon} days")),
        (ended, "ended but still open"),
        (agreed, &follow_ups),
    ]
    .into_iter()
    .filter(|(part, _)| count(part) != 0)
    .map(|(part, words)| format!("{} {words}", count(part)))
    .collect();
    let mut line = match block.get("day") {
        Some(J::Str(day)) => format!("Agenda for {day}: "),
        _ => "Agenda: ".to_owned(),
    };
    if moving.is_empty() {
        line.push_str("no dated, waiting or overdue items found in the collections checked.");
    } else {
        line.push_str(&format!("{}.", moving.join(", ")));
    }
    if let Some(J::Obj(unchecked)) = block.get("unchecked") {
        let gaps = unchecked.iter().map(|(name, found)| {
            let name = name.replace('_', " ");
            match found {
                J::Arr(titles) => {
                    let titles: Vec<&str> =
                        titles.iter().filter_map(|title| if let J::Str(title) = title { Some(&**title) } else { None }).collect();
                    format!("{name} {}", titles.join(", "))
                }
                found => format!("{} {name}", compact(found)),
            }
        });
        line.push_str(&format!(" Not fully checked: {}.", gaps.collect::<Vec<_>>().join("; ")));
    }
    line + " File collections, if present, were unchecked."
}

fn compact(value: &J) -> String {
    let mut out = String::new();
    value.write_compact(&mut out, false);
    out
}

fn quoted(text: &str) -> String {
    compact(&J::str(text))
}

fn texts<'a>(all: impl IntoIterator<Item = &'a String>) -> J {
    J::Arr(all.into_iter().map(J::str).collect())
}

fn counted(all: &BTreeMap<String, i64>) -> J {
    J::Obj(all.iter().map(|(name, count)| (name.clone(), J::Int(*count))).collect())
}

/// What the block still shows. Each step of the fit takes one of these away.
struct Fit<'a> {
    names: bool,
    zeros: bool,
    flag: bool,
    day: bool,
    plans: bool,
    cut_names: bool,
    /// The marks and their rule, which are added when the dated rows fit, and the line of the marked rows that do not.
    marks: bool,
    line: bool,
    /// The same for the part `agreed_undated`, which is added last.
    part: bool,
    part_names: bool,
    read: bool,
    declare: bool,
    /// The live rows that stay, and how many of the drawn ones.
    live: Vec<&'a Shown>,
    agreed: usize,
}

struct Builder<'a> {
    reading: &'a Reading,
    texts: &'a Texts,
}

/// The block that fits `cap` characters. Its counts ride past the cap.
pub fn fitted(reading: &Reading, texts: &Texts, cap: i64) -> Result<J, Reason> {
    let builder = Builder { reading, texts };
    let mut fit = Fit {
        names: true,
        zeros: true,
        flag: true,
        day: true,
        plans: true,
        cut_names: true,
        marks: false,
        line: true,
        part: false,
        part_names: true,
        read: true,
        declare: true,
        live: reading.live.iter().collect(),
        agreed: reading.agreed.len(),
    };
    let mut block = builder.block(&fit)?;
    if size(&block) > cap {
        fit.names = false;
        block = builder.block(&fit)?;
    }
    while size(&block) > cap && !fit.live.is_empty() {
        let limit = fit.live.len() - 1;
        keep(&mut fit.live, limit, |row| (row.raised, row.ending));
        block = builder.block(&fit)?;
    }
    let last: [fn(&mut Fit); 3] = [|fit| fit.day = false, |fit| fit.zeros = false, |fit| fit.flag = false];
    for drop in last {
        if size(&block) <= cap {
            break;
        }
        drop(&mut fit);
        fit.cut_names = true;
        block = builder.block(&fit)?;
        if size(&block) > cap {
            fit.cut_names = false;
            block = builder.block(&fit)?;
        }
    }
    if size(&block) > cap {
        fit.plans = false;
        block = builder.block(&fit)?;
    }
    // The part takes the room that the dated rows leave, and at least its own share.
    let unmarked = size(&block);
    let limit = cap.max(unmarked + cap * texts.follow_up_tenths / 10);
    // The marks and their rule add their own size to the limit, so they take none of the part's room.
    fit.marks = true;
    let limit = limit + size(&builder.block(&fit)?) - unmarked;
    fit.part = true;
    block = builder.block(&fit)?;
    if size(&block) > limit {
        fit.part_names = false;
        block = builder.block(&fit)?;
    }
    while size(&block) > limit && fit.agreed > 1 {
        fit.agreed -= 1;
        block = builder.block(&fit)?;
    }
    let last: [fn(&mut Fit); 2] = [|fit| fit.read = false, |fit| fit.declare = false];
    for drop in last {
        if size(&block) > limit {
            drop(&mut fit);
            block = builder.block(&fit)?;
        }
    }
    if size(&block) > limit && fit.agreed > 0 {
        fit.agreed -= 1;
        block = builder.block(&fit)?;
    }
    if block.get("raise").is_some() && size(&block) > cap * texts.raise_line_shares {
        fit.line = false;
        block = builder.block(&fit)?;
    }
    Ok(block)
}

impl Builder<'_> {
    fn block(&self, fit: &Fit) -> Result<J, Reason> {
        let reading = self.reading;
        let live = &fit.live;
        let mut block: Vec<(&str, J)> = Vec::new();
        if fit.flag {
            block.push(("available", J::Bool(true)));
        }
        if fit.day {
            block.push(("day", J::str(&reading.day)));
        }
        let mut counts = Vec::new();
        for (part, name) in PARTS.into_iter().enumerate() {
            let count = if part == AGREED && !fit.part { 0 } else { reading.counts[part] };
            if count != 0 || fit.zeros {
                counts.push((name, J::Int(count)));
            }
        }
        block.push(("counts", J::obj(counts)));
        if !reading.plans.is_empty() && fit.plans {
            let mut titles: Vec<&String> = reading.plans.values().map(|plan| &plan.title).collect();
            titles.sort_unstable();
            block.push(("plans", if fit.names { texts(titles) } else { J::Int(titles.len() as i64) }));
        }
        if reading.closed != 0 {
            block.push(("closed_left_out", J::Int(reading.closed)));
        }
        let ruled = fit.marks && live.iter().any(|row| row.raised);
        if ruled {
            block.push(("raise_rule", J::str(&self.texts.raise_rule)));
        }
        if fit.marks && fit.line {
            block.extend(self.line(live, ruled).map(|line| ("raise", J::Str(line))));
        }
        for (part, name) in PARTS.into_iter().enumerate().take(ENDED) {
            let rows: Vec<J> = live.iter().filter(|row| row.part == part).map(|row| dated(row, fit.marks)).collect();
            if !rows.is_empty() {
                block.push((name, J::Arr(rows)));
            }
        }
        if !reading.ended.is_empty() && fit.names {
            block.push((PARTS[ENDED], texts(&reading.ended)));
        }
        if fit.part {
            let part = self.agreed(fit)?;
            if !part.is_empty() {
                block.push((PARTS[AGREED], J::obj(part)));
            }
        }
        let unchecked: Vec<(&str, J)> = [
            ("warming", &reading.warming),
            ("unavailable", &reading.unavailable),
            ("no_dates", &reading.undated),
            ("unchecked_statuses", &reading.statuses),
        ]
        .into_iter()
        .filter(|(_, found)| !found.is_empty())
        .map(|(name, found)| (name, if fit.names { texts(found) } else { J::Int(found.len() as i64) }))
        .collect();
        if !unchecked.is_empty() {
            block.push(("unchecked", J::obj(unchecked)));
        }
        if let Some(cut) = self.cut(live, fit) {
            block.push(("cut", cut));
        }
        Ok(J::obj(block))
    }

    /// The line that names the marked rows that the cut leaves out (`agenda.raise_line`).
    fn line(&self, live: &[&Shown], ruled: bool) -> Option<String> {
        let left = self.reading.live.iter().filter(|row| row.raised && !row.title.is_empty());
        let left = left.filter(|row| !live.iter().any(|kept| std::ptr::eq(*kept, *row)));
        let named: Vec<String> = left.map(|row| self.item(row)).collect();
        let lead = if ruled { &self.texts.raise_more } else { &self.texts.raise_alone };
        (!named.is_empty()).then(|| format!("{lead}{}", named.join("; ")))
    }

    /// `agenda._raise_item`.
    fn item(&self, row: &Shown) -> String {
        let limit = self.texts.raise_title;
        let mut title = row.title.clone();
        if title.chars().count() > limit {
            title = title.chars().take(limit - 1).chain(['\u{2026}']).collect();
        }
        let date = |when: &String| when.chars().take(10).collect::<String>();
        let days = [(&row.due, "act by "), (&row.ends, "ends ")];
        let mut days: Vec<(String, &str)> =
            days.into_iter().filter_map(|(when, words)| Some((date(when.as_ref()?), words))).collect();
        days.sort_unstable();
        let two = days.len() == 2 && row.starts.is_none();
        let next = days.iter().find(|(day, _)| *day >= self.reading.today).or(days.last());
        let (day, words) = match next {
            Some((day, words)) => (day.clone(), if two { *words } else { "" }),
            None => (row.starts.as_ref().map(date).unwrap_or_default(), ""),
        };
        format!("{}, {words}{day}", quoted(&title))
    }

    /// The rows that the counts hold and the block does not show, and the collections that hold them.
    fn cut(&self, live: &[&Shown], fit: &Fit) -> Option<J> {
        let mut left = self.reading.per.clone();
        for row in live {
            if let Some(count) = left.get_mut(row.label.as_deref().unwrap_or_default()) {
                *count -= 1;
            }
        }
        left.retain(|_, count| *count > 0);
        if left.is_empty() {
            return None;
        }
        let mut cut = vec![("rows", J::Int(left.values().sum()))];
        if fit.cut_names {
            cut.push(("collections", if fit.names { texts(left.keys()) } else { J::Int(left.len() as i64) }));
        }
        Some(J::obj(cut))
    }

    /// The part `agreed_undated`: its rows, what it did not serve, and what it could not decide.
    fn agreed(&self, fit: &Fit) -> Result<Vec<(&'static str, J)>, Reason> {
        let (reading, texts_) = (self.reading, self.texts);
        let agreed = &reading.agreed[..fit.agreed];
        let mut part = Vec::new();
        if !agreed.is_empty() {
            part.push(("rows", J::Arr(agreed.iter().map(undated).collect())));
        }
        let more = reading.counts[AGREED] - agreed.len() as i64;
        if more != 0 {
            part.push(("more", J::Int(more)));
            let left: Vec<(&String, &Plan, i64)> = reading
                .plans
                .iter()
                .map(|(id, plan)| {
                    let served = agreed.iter().filter(|row| row.collection == *id).count() as i64;
                    (id, plan, plan.agreed - served)
                })
                .filter(|(.., count)| *count > 0)
                .collect();
            match left.as_slice() {
                _ if !fit.read => {}
                [] => {}
                [(id, plan, _)] => part.push(("read", self.ready(id, plan)?)),
                several => {
                    // Python builds a dict: a title that two plans share keeps its first place and its last count.
                    let mut plans: Vec<(String, J)> = Vec::new();
                    for (_, plan, count) in several {
                        match plans.iter_mut().find(|(title, _)| *title == plan.title) {
                            Some(known) => known.1 = J::Int(*count),
                            None => plans.push((plan.title.clone(), J::Int(*count))),
                        }
                    }
                    part.push(("read", J::obj([("plans", J::Obj(plans))])));
                }
            }
        }
        if reading.put_off != 0 {
            part.push(("put_off", J::Int(reading.put_off)));
        }
        let gaps = self.gaps(fit)?;
        if !gaps.is_empty() {
            part.push(("gaps", J::obj(gaps)));
        }
        if !reading.unanswered.is_empty() && fit.declare {
            part.push(("declare", J::Str(self.declare())));
        }
        if !agreed.is_empty() {
            part.push(("move", J::str(&texts_.raise)));
        } else if more != 0 {
            part.push(("move", J::str(&texts_.move_alone)));
        }
        Ok(part)
    }

    fn gaps(&self, fit: &Fit) -> Result<Vec<(&'static str, J)>, Reason> {
        let reading = self.reading;
        let mut gaps = Vec::new();
        if !reading.undeclared.is_empty() {
            let found = if fit.part_names {
                counted(&reading.undeclared)
            } else {
                J::Int(reading.undeclared.values().sum())
            };
            gaps.push(("owner_not_declared", found));
        }
        if reading.unknown != 0 {
            gaps.push(("unknown_commitment", J::Int(reading.unknown)));
        }
        if !reading.in_records.is_empty() {
            let count = J::Int(reading.in_records.len() as i64);
            let mut found = vec![("collections", if fit.part_names { texts(&reading.in_records) } else { count })];
            if fit.read {
                found.push(("read_with", template(&self.texts.read_records)?));
            }
            gaps.push(("follow_ups_in_records", J::obj(found)));
        }
        Ok(gaps)
    }

    /// `agenda.declare_line`.
    fn declare(&self) -> String {
        let limit = self.texts.declare_titles;
        let titles = &self.reading.unanswered;
        let mut plans = titles.iter().take(limit).map(|title| quoted(title)).collect::<Vec<_>>().join(", ");
        if let Some(more) = titles.len().checked_sub(limit).filter(|more| *more > 0) {
            plans.push_str(&format!(" and {more} more plan{}", if more > 1 { "s" } else { "" }));
        }
        self.texts.declare.replacen("\"{plans}\"", &plans, 1)
    }

    /// `agenda._ready_read`: a call that reads one plan's agreed items for the owner.
    fn ready(&self, id: &str, plan: &Plan) -> Result<J, Reason> {
        let any = |column: J, values: J| J::obj([("column", column), ("op", J::str("in")), ("value", values)]);
        let mut note = "The call may also return dated or put-off items.".to_owned();
        let mut filters = Vec::new();
        if let Some(follow_up) = &plan.follow_up {
            let owners = follow_up.vault_owner.as_deref().unwrap_or_default();
            let column = follow_up.owner.as_deref().filter(|column| !column.is_empty());
            if !owners.is_empty() && !follow_up.vault_owner_default {
                filters.push(any(follow_up.owner.as_ref().map_or(J::Null, J::str), texts(owners)));
            } else if let Some(column) = column {
                note.push_str(&format!(
                    " It also returns other people's items: raise only those whose {column} is empty"
                ));
                if !owners.is_empty() {
                    let owners: Vec<String> = owners.iter().map(|owner| quoted(owner)).collect();
                    note.push_str(&format!(" or one of {}", owners.join(", ")));
                }
                note.push('.');
            }
        }
        let field = |name: &String| J::str(name);
        filters.push(any(field(&self.texts.commitment_field), texts(&self.reading.agreed_values)));
        filters.push(any(field(&self.texts.status_field), texts(&self.reading.open_statuses)));
        let mut route = template(&self.texts.read_plan)?;
        fill(&mut route, id, &J::Arr(filters));
        Ok(J::obj([("route", route), ("note", J::Str(note))]))
    }
}

fn template(text: &str) -> Result<J, Reason> {
    J::from_compact(text).ok_or(Reason::BadFrame)
}

/// Put the collection and the filters where a call's template holds their places.
fn fill(value: &mut J, id: &str, filters: &J) {
    match value {
        J::Str(text) if text == "{collection}" => *text = id.to_owned(),
        J::Str(text) if text == "{filters}" => *value = filters.clone(),
        J::Arr(items) => items.iter_mut().for_each(|item| fill(item, id, filters)),
        J::Obj(entries) => entries.iter_mut().for_each(|(_, item)| fill(item, id, filters)),
        _ => {}
    }
}

/// The fields of a row that hold something.
fn body<const N: usize>(fields: [(&str, Option<&String>); N]) -> Vec<(String, J)> {
    fields
        .into_iter()
        .filter_map(|(name, value)| value.filter(|value| !value.is_empty()).map(|value| (name.to_owned(), J::str(value))))
        .collect()
}

/// `agenda._row_body`, with the mark of a row to raise when `marks` are shown.
fn dated(row: &Shown, marks: bool) -> J {
    let mut shown = body([
        ("title", Some(&row.title)),
        ("in", row.label.as_ref()),
        ("state", row.state.as_ref()),
        ("starts", row.starts.as_ref()),
        ("ends", row.ends.as_ref()),
        ("due", row.due.as_ref()),
        ("id", row.id.as_ref()),
    ]);
    if marks && row.raised {
        shown.push(("raise".to_owned(), J::Bool(true)));
    }
    J::Obj(shown)
}

/// `agenda._agreed_body`.
fn undated(row: &Shown) -> J {
    let mut shown = body([
        ("title", Some(&row.title)),
        ("in", row.label.as_ref()),
        ("state", row.state.as_ref()),
        ("id", row.id.as_ref()),
    ]);
    if let Some((until, words)) = &row.deferral {
        shown.push(("deferred_until".to_owned(), until.clone()));
        shown.push(("deferral_note".to_owned(), words.clone()));
    }
    J::Obj(shown)
}
