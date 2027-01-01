//! The dates of a row, by which the agenda finds it (`collection_store.date_index`).

use rusqlite::{params, Connection, OptionalExtension};

use super::{header_value, plan, Profile};
use crate::calendar::{self, iso_date, Day};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::records::{Kind, Spec};
use crate::save::Refusal;
use crate::store::Control;
use crate::yaml::Y;

/// A date or an instant as the index compares it, and which of the two it is.
type Dated = (Option<String>, Option<&'static str>);

/// The fields of a collection that hold a date of its rows (`date_index.Indexed`).
#[derive(Default)]
pub struct Dates {
    starts: Option<String>,
    ends: Option<String>,
    due: Option<String>,
    state: Option<String>,
    /// For a plan, by which its owner is asked about it.
    plan: Option<Followed>,
}

/// The fields of a plan item that say whether and when its owner is asked about it.
#[derive(Default)]
struct Followed {
    owner: Option<String>,
    deferred: Option<String>,
}

/// The parts of a manifest that name a field for each of their roles, and what else each may say
/// (`structured_collections.parse_dated`, `parse_follow_up`).
const DATED: [&str; 6] = ["starts", "ends", "due", "state", "closed_states", "label"];
const FOLLOW_UP: [&str; 5] = ["owner", "deferred_until", "deferral_note", "vault_owner", "vault_owner_default"];
const DAYS: [Kind; 2] = [Kind::Date, Kind::Datetime];
const WORDS: [Kind; 2] = [Kind::Enum, Kind::String];
/// How many values such a part may list, and how long one of the vault owner may be
/// (`MAX_DATED_CLOSED_STATES`, `MAX_VAULT_OWNER_VALUES`, `MAX_VAULT_OWNER_CHARS`).
const MOST_VALUES: usize = 32;
const LONGEST_OWNER: usize = 200;

struct Roles<'a> {
    roles: Vec<(String, Y)>,
    fields: &'a [(String, Spec)],
}

impl<'a> Roles<'a> {
    /// Python ignores a part that is not what it should be, so such a part is refused here.
    fn read(
        manifest: &str, control: &Control, part: &str, known: &[&str], fields: &'a [(String, Spec)],
    ) -> Result<Option<Roles<'a>>, Refusal> {
        match header_value(manifest, part, control)? {
            None | Some(Y::Null) => Ok(None),
            Some(Y::Map(roles)) if roles.iter().all(|(name, _)| known.contains(&name.as_str())) => Ok(Some(Roles { roles, fields })),
            Some(_) => Err(back(CollectionShape)),
        }
    }

    fn said(&self, role: &str) -> Option<&Y> {
        self.roles.iter().find(|(name, _)| name == role).map(|(_, value)| value)
    }

    fn field(&self, role: &str, kinds: &[Kind]) -> Result<Option<String>, Refusal> {
        let name = match self.said(role) {
            None | Some(Y::Null) => return Ok(None),
            Some(Y::Str(name)) => name,
            Some(_) => return Err(back(CollectionShape)),
        };
        let is_declared = |(field, spec): &(String, Spec)| field == name && kinds.contains(&spec.kind);
        require(self.fields.iter().any(is_declared), CollectionShape)?;
        Ok(Some(name.clone()))
    }

    /// The values of the field `of` that a role lists: each one once, and one of the field's choices.
    fn listed(&self, role: &str, longest: usize, of: Option<&str>) -> Result<Option<usize>, Refusal> {
        let listed = match self.said(role) {
            None => return Ok(None),
            Some(Y::Seq(listed)) => listed,
            Some(_) => return Err(back(CollectionShape)),
        };
        let field = self.fields.iter().find(|(field, _)| Some(field.as_str()) == of);
        let is_sound = |(at, value): (usize, &Y)| {
            let Y::Str(text) = value else { return false };
            let value = &J::Str(text.clone());
            let is_first = !listed[..at].iter().any(|before| matches!(before, Y::Str(before) if before == text));
            is_first && !text.is_empty() && text.chars().count() <= longest && field.is_some_and(|(_, spec)| spec.admits(value))
        };
        require(listed.len() <= MOST_VALUES && listed.iter().enumerate().all(is_sound), CollectionShape)?;
        Ok(Some(listed.len()))
    }

    /// What `dated` declares (`structured_collections.parse_dated`).
    fn dates(&self) -> Result<Dates, Refusal> {
        let [starts, ends, due] = ["starts", "ends", "due"].map(|role| self.field(role, &DAYS));
        let dates = Dates { starts: starts?, ends: ends?, due: due?, state: self.field("state", &WORDS)?, plan: None };
        require(dates.starts.is_some() || dates.due.is_some(), CollectionShape)?;
        self.field("label", &WORDS)?;
        self.listed("closed_states", usize::MAX, dates.state.as_deref())?;
        Ok(dates)
    }

    /// What `follow_up` declares (`structured_collections.parse_follow_up`).
    fn followed(&self, profile: Profile) -> Result<Followed, Refusal> {
        let is_said = |role: &&str| !matches!(self.said(role), None | Some(Y::Null));
        let of_a_plan = ["vault_owner", "vault_owner_default"].iter().any(is_said);
        require(profile == Profile::Planning || !of_a_plan, CollectionShape)?;
        let is_owned = match self.said("vault_owner_default") {
            None => false,
            Some(Y::Bool(is_owned)) => *is_owned,
            Some(_) => return Err(back(CollectionShape)),
        };
        let owner = self.field("owner", &WORDS)?;
        let listed = if is_said(&"vault_owner") { self.listed("vault_owner", LONGEST_OWNER, owner.as_deref())? } else { None };
        require(!(is_owned && listed == Some(0)), CollectionShape)?;
        require(owner.is_some() || is_owned || listed == Some(0), CollectionShape)?;
        let deferred = self.field("deferred_until", &DAYS)?;
        require(self.field("deferral_note", &[Kind::String])?.is_none() || deferred.is_some(), CollectionShape)?;
        Ok(Followed { owner, deferred })
    }
}

impl Dates {
    /// Whether the plan names a field of its own for the day until which its owner put an item off.
    pub fn is_deferrable(&self) -> bool {
        self.plan.as_ref().is_some_and(|plan| plan.deferred.is_some())
    }

    /// What the manifest says of the dates of its rows, or none where it says nothing. A plan always has a state, and a
    /// window where it names no other dates (`date_index.effective`).
    pub fn declared(
        manifest: &str, control: &Control, fields: &[(String, Spec)], profile: Profile,
    ) -> Result<Option<Dates>, Refusal> {
        let dated = Roles::read(manifest, control, "dated", &DATED, fields)?.map(|dated| dated.dates()).transpose()?;
        let followed = Roles::read(manifest, control, "follow_up", &FOLLOW_UP, fields)?.map(|said| said.followed(profile));
        let followed = followed.transpose()?;
        if profile == Profile::Records {
            return Ok(dated);
        }
        let dates = dated.unwrap_or_default();
        let has = |name: &str| fields.iter().any(|(field, _)| field == name);
        let [start, end] = plan::WINDOW;
        let window = if dates.starts.is_none() && dates.ends.is_none() && has(start) {
            (Some(start.to_owned()), has(end).then(|| end.to_owned()))
        } else {
            (dates.starts, dates.ends)
        };
        Ok(Some(Dates {
            starts: window.0, ends: window.1, due: dates.due, state: Some(plan::STATUS.to_owned()),
            plan: Some(followed.unwrap_or_default()),
        }))
    }

    /// Write the entry of a row again. A row that the build of the index has not reached yet is left to it.
    pub fn maintain(
        &self, tx: &Connection, id: &str, fields: &[(String, Spec)], row: i64, values: &[(String, J)],
    ) -> Result<(), Refusal> {
        tx.execute("DELETE FROM item_dates WHERE row_id=?", [row])?;
        let is_reached = "SELECT ready!=0 OR built_through>=? FROM item_date_state WHERE collection_id=?";
        if tx.query_row(is_reached, params![row, id], |found| found.get(0)).optional()? != Some(true) {
            return Ok(());
        }
        let role = |name: &Option<String>| dated(name.as_deref(), fields, values);
        let (starts, finishes, due) = (role(&self.starts)?, role(&self.ends)?, role(&self.due)?);
        if self.plan.is_none() && starts.0.is_none() && finishes.0.is_none() && due.0.is_none() {
            return Ok(());
        }
        let pivot = match (&self.plan, &starts.0, &finishes.0) {
            (None, Some(start), Some(finish)) => Some(pivot(day(start)?, day(finish)?)),
            _ => None,
        };
        let followed = self.plan.as_ref();
        let deferred = followed.map_or(Ok((None, None)), |followed| role(&followed.deferred))?;
        let said = |name: Option<&str>| text(name, values).filter(|text| !text.is_empty());
        tx.execute(
            "INSERT INTO item_dates(row_id,collection_id,family,status,starts,starts_kind,finishes,finishes_kind,due,\
             due_kind,window_pivot,commitment,follow_owner,deferred,deferred_kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            params![
                row, id, if followed.is_some() { Profile::Planning } else { Profile::Records }.name(),
                text(self.state.as_deref(), values), starts.0, starts.1, finishes.0, finishes.1, due.0, due.1, pivot,
                said(followed.map(|_| plan::COMMITMENT)), said(followed.and_then(|followed| followed.owner.as_deref())),
                deferred.0, deferred.1,
            ],
        )?;
        Ok(())
    }
}

/// The text that the row holds in a field.
fn text<'a>(name: Option<&str>, values: &'a [(String, J)]) -> Option<&'a str> {
    let (_, value) = values.iter().find(|(field, _)| Some(field.as_str()) == name)?;
    if let J::Str(text) = value { Some(text) } else { None }
}

/// `date_index._instant` of the field that has a role. The row's own check has proved each date, so one that does not
/// parse here is spelled in a way that this engine does not read.
fn dated(name: Option<&str>, fields: &[(String, Spec)], values: &[(String, J)]) -> Result<Dated, Refusal> {
    let (Some(text), Some(spec)) = (text(name, values), fields.iter().find(|(field, _)| Some(field.as_str()) == name)) else {
        return Ok((None, None));
    };
    let (instant, kind) = match spec.1.kind {
        Kind::Date => (iso_date(text).map(iso), "date"),
        Kind::Datetime => (calendar::instant(text).and_then(utc), "datetime"),
        _ => return Err(back(CollectionShape)),
    };
    require(instant.is_some(), ArgsUnported)?;
    Ok((instant, Some(kind)))
}

/// `datetime.isoformat(timespec="microseconds")` of an instant of the calendar, in UTC.
fn utc(at: i64) -> Option<String> {
    let day = Day::from_ordinal(at / calendar::MICROSECONDS_PER_DAY + 1)?;
    let rest = at % calendar::MICROSECONDS_PER_DAY;
    let (seconds, micros) = (rest / 1_000_000, rest % 1_000_000);
    let (hour, minute, second) = (seconds / 3600, seconds / 60 % 60, seconds % 60);
    Some(format!("{}T{hour:02}:{minute:02}:{second:02}.{micros:06}+00:00", iso(day)))
}

fn iso(Day { year, month, day }: Day) -> String {
    format!("{year:04}-{month:02}-{day:02}")
}

fn day(instant: &str) -> Result<i64, Refusal> {
    instant.get(..10).and_then(iso_date).map(|day| day.ordinal()).ok_or_else(|| back(ArgsUnported))
}

/// The day by which a window from `start` to `finish` is found: the one that splits the smallest binary range of days
/// that holds both (`date_index._window_pivot`).
fn pivot(start: i64, finish: i64) -> i64 {
    let (first, last) = (start.min(finish), start.max(finish));
    if first == last {
        return first;
    }
    let split = 63 - (first ^ last).leading_zeros();
    (last >> split) << split
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIELDS: &str = r#"{"begins":{"type":"date"},"until":{"type":"date"},"who":{"type":"string"},
        "state":{"type":"enum","enum":["open","done"]},"why":{"type":"string"},"count":{"type":"integer"}}"#;

    fn declared(part: &str, profile: Profile) -> bool {
        let fields: std::collections::BTreeMap<String, Spec> = serde_json::from_str(FIELDS).unwrap();
        let fields: Vec<(String, Spec)> = fields.into_iter().collect();
        let manifest = format!("---\ntype: collection\n{part}\n---\n");
        match Dates::declared(&manifest, &Control::after(i64::MAX), &fields, profile) {
            Ok(_) => true,
            Err(refusal) => {
                assert!(matches!(refusal, Refusal::Engine(CollectionShape)), "{part}: {refusal:?}");
                false
            }
        }
    }

    /// Catches a row whose dates the engine indexes from a declaration that Python reads as none at all.
    #[test]
    fn a_declaration_that_python_ignores_is_refused() {
        use Profile::{Planning, Records};
        let cases = [
            ("dated: {starts: begins, state: state, closed_states: [done]}", Records, true),
            ("dated: {due: until, state: who, closed_states: [anything], label: why}", Records, true),
            ("dated: {starts: begins, closed_states: []}", Records, true),
            ("dated: {ends: until}", Records, false),
            ("dated: {starts: begins, closed_states: [done]}", Records, false),
            ("dated: {starts: begins, state: state, closed_states: [gone]}", Records, false),
            ("dated: {starts: begins, state: state, closed_states: [done, done]}", Records, false),
            ("dated: {starts: begins, state: state, closed_states: done}", Records, false),
            ("dated: {starts: begins, state: state, closed_states: null}", Records, false),
            ("dated: {starts: begins, label: count}", Records, false),
            ("follow_up: {owner: who, deferred_until: until, deferral_note: why}", Records, true),
            ("follow_up: {owner: who, vault_owner: [me]}", Records, false),
            ("follow_up: {owner: who, deferral_note: why}", Records, false),
            ("follow_up: {owner: state, vault_owner: [open]}", Planning, true),
            ("follow_up: {vault_owner: []}", Planning, true),
            ("follow_up: {vault_owner_default: true}", Planning, true),
            ("follow_up: {vault_owner_default: null, owner: who}", Planning, false),
            ("follow_up: {vault_owner: [me]}", Planning, false),
            ("follow_up: {owner: state, vault_owner: [me]}", Planning, false),
            ("follow_up: {vault_owner: [], vault_owner_default: true}", Planning, false),
            ("follow_up: {deferred_until: until}", Planning, false),
        ];
        for (part, profile, is_sound) in cases {
            assert_eq!(declared(part, profile), is_sound, "{part}");
        }
    }
}
