//! The sums and the newest rows of the rows that cite one page (`subject_records._Reader._aggregate` and `_newest`).
//! The statements say what Python's say. Those over a typed collection read the stored cells themselves, where
//! Python's read the operands that its projection makes of them.

use rusqlite::named_params;

use super::super::aged::notes;
use super::super::agenda::day::Zone;
use super::super::manifest::{Column, Subject};
use super::super::records::read::compact;
use crate::cells::{Fault, Memo};
use crate::json::J;
use crate::operand;
use crate::protocol::Reason;
use crate::read::{canonical_uuid, Reader};
use crate::rows::Stored;

/// The rows of one collection that cite one page through its subject field.
pub struct Citing<'a> {
    pub reader: &'a Reader<'a>,
    /// The collection, how it keeps its rows, and its declared fields.
    pub id: &'a str,
    pub encoding: &'a str,
    pub columns: &'a [Column],
    pub subject: &'a Subject,
    /// What `item_references` finds the page by.
    pub key: &'a str,
}

/// The rows of one state.
#[derive(Clone, Debug, PartialEq)]
pub struct Group {
    pub state: J,
    pub rows: i64,
    pub sum: Option<J>,
    places: usize,
    /// How many values the sum has, and how large they are without their signs.
    noise: (i64, f64),
    unknown_measure: i64,
    unknown_order: i64,
}

pub struct Sums {
    /// In the order that an entry shows them.
    pub groups: Vec<Group>,
    pub total: Option<J>,
    pub rows: i64,
    pub unknown_measure: i64,
    pub unknown_order: i64,
}

/// One of the newest rows.
pub struct Newest {
    /// The row's key in its collection.
    pub item: String,
    pub values: Vec<(String, J)>,
    pub changed: String,
    /// The last change is an import, which only bounds it.
    pub bound: bool,
    pub notes: Vec<String>,
}

/// The SQL that reads the roles of a collection's subject.
struct Roles {
    /// The rows' values with their alias, and the column that joins them to a citation.
    source: String,
    row: &'static str,
    measure: Role,
    state: Option<Role>,
    order: Option<Role>,
}

struct Role {
    value: String,
    /// What sets equal values of the role apart: a missing one from a null, or a type from another.
    apart: String,
    unknown: String,
    /// Whether SQLite can add the value exactly.
    summable: String,
    key: Option<String>,
}

const CITED: &str = "r.collection_id=:collection AND r.field_path=:field AND r.match=:page";
/// The bytes of one selected value as Python's engine decodes it, at most.
const DECODED: usize = 256 * 1024;

impl Citing<'_> {
    fn stored(&self) -> Result<Stored, Reason> {
        Stored::open(self.reader.conn, self.id, self.encoding)
            .map_err(self.reader.fail(Reason::StoreError))?
            .ok_or(Reason::CollectionShape)
    }

    fn roles(&self, stored: &Stored) -> Result<Roles, Reason> {
        let role = |name: &String| self.role(stored, name);
        let Subject { measure, state, order, .. } = self.subject;
        let (source, row) = match stored.table() {
            Some(table) => (table, "q.row_id"),
            None => ("items i".to_owned(), "i.row_id"),
        };
        Ok(Roles {
            source,
            row,
            measure: role(measure)?,
            state: state.as_ref().map(role).transpose()?,
            order: order.as_ref().map(role).transpose()?,
        })
    }

    fn role(&self, stored: &Stored, name: &str) -> Result<Role, Reason> {
        if stored.table().is_some() {
            // The rows of a layout without a cell for the field keep it in their residual documents.
            let cell = stored.cell(name).ok_or(Reason::CollectionShape)?;
            return Ok(Role {
                unknown: format!("({} OR {} IS NULL)", cell.absent, cell.value),
                // A number that SQLite does not keep as itself is a frame of bytes.
                summable: format!("typeof({}) IN ('integer','real')", cell.value),
                key: cell.key.map(|key| format!("CASE WHEN {} IS NOT NULL THEN {key} END", cell.value)),
                value: cell.value,
                apart: cell.absent,
            });
        }
        let path = compact(&J::str(name)).replace('\'', "''");
        let kind = format!("json_type(i.values_json,'$.{path}')");
        let value = format!("json_extract(i.values_json,'$.{path}')");
        let column = self.columns.iter().find(|column| column.name == name).ok_or(Reason::CollectionShape)?;
        // A stored time keeps its offset, so it sorts as its instant.
        let key = if column.kind == "datetime" { format!("julianday({value})") } else { value.clone() };
        Ok(Role {
            unknown: format!("coalesce({kind},'null')='null'"),
            // SQLite reads a whole number past its range as a real one.
            summable: format!("({kind}='real' OR ({kind}='integer' AND typeof({value})='integer'))"),
            key: Some(key),
            value,
            apart: kind,
        })
    }

    /// The sums by state and in total. None when a present measure is none that SQL adds exactly.
    pub fn sums(&self) -> Result<Option<Sums>, Reason> {
        let fail = self.reader.fail(Reason::StoreError);
        let stored = self.stored()?;
        let Roles { source, row, measure, state, order } = self.roles(&stored)?;
        let Role { value, summable, unknown, .. } = &measure;
        let undated = order.as_ref().map_or("0", |order| &order.unknown);
        let grouped = state.as_ref().map_or_else(String::new, |state| format!(" GROUP BY {},{}", state.apart, state.value));
        let mut statement = self
            .reader
            .conn
            .prepare(&format!(
                "SELECT min(r.row_id),count(*),sum(CASE WHEN {summable} THEN {value} END),\
                 max(CASE WHEN {summable} AND typeof({value})='real' THEN {places} END),\
                 count(CASE WHEN {summable} THEN 1 END),count(CASE WHEN {unknown} THEN 1 END),\
                 count(CASE WHEN {undated} THEN 1 END),total(CASE WHEN {summable} THEN abs({value}*1.0) END) \
                 FROM item_references r CROSS JOIN {source} ON {row}=r.row_id WHERE {CITED}{grouped}",
                places = places(value),
            ))
            .map_err(&fail)?;
        let bound = named_params! {":collection": self.id, ":field": self.subject.field, ":page": self.key};
        let found = statement.query_map(bound, |row| {
            Ok((
                (row.get::<_, Option<i64>>(0)?, row.get::<_, i64>(1)?),
                (row.get::<_, rusqlite::types::Value>(2)?, row.get::<_, Option<i64>>(3)?),
                (row.get::<_, i64>(4)?, row.get::<_, i64>(5)?, row.get::<_, i64>(6)?),
                row.get::<_, f64>(7)?,
            ))
        });
        let mut groups: Vec<Group> = Vec::new();
        for row in found.map_err(&fail)? {
            let ((first, rows), (sum, places), (summed, unknown_measure, unknown_order), size) = row.map_err(&fail)?;
            let Some(first) = first.filter(|_| rows > 0) else { continue };
            let sum = match sum {
                rusqlite::types::Value::Integer(sum) => Some(J::Int(sum)),
                rusqlite::types::Value::Real(sum) => Some(J::Float(sum)),
                _ => None,
            };
            if rows != summed + unknown_measure || (summed > 0 && sum.is_none()) {
                return Ok(None);
            }
            let state = self.state(&stored, first)?;
            let at = match groups.iter().position(|group| group.state == state) {
                Some(at) => at,
                None => {
                    let (sum, noise) = (None, (0, 0.0));
                    groups.push(Group { state, rows: 0, sum, places: 0, noise, unknown_measure: 0, unknown_order: 0 });
                    groups.len() - 1
                }
            };
            let group = &mut groups[at];
            group.rows += rows;
            group.unknown_measure += unknown_measure;
            group.unknown_order += unknown_order;
            group.noise.0 += summed;
            group.noise.1 += size;
            group.places = group.places.max(usize::try_from(places.unwrap_or(0)).map_err(|_| Reason::PageUnported)?);
            if let Some(sum) = sum {
                group.sum = Some(exact(add(group.sum.take(), sum)?, group.places, group.noise)?);
            }
        }
        let most = groups.iter().map(|group| group.places).max().unwrap_or(0);
        let known = groups.iter().filter_map(|group| group.sum.clone());
        let total = known.map(Ok).reduce(|sum, next| add(Some(sum?), next?)).transpose()?;
        let noise = groups.iter().fold((0, 0.0), |(rows, size), group| (rows + group.noise.0, size + group.noise.1));
        let count = |of: fn(&Group) -> i64| groups.iter().map(of).sum();
        Ok(Some(Sums {
            total: total.map(|total| exact(total, most, noise)).transpose()?,
            rows: count(|group| group.rows),
            unknown_measure: count(|group| group.unknown_measure),
            unknown_order: count(|group| group.unknown_order),
            groups: {
                let shown = |state: &J| match state {
                    J::Bool(true) => "True".to_owned(),
                    J::Bool(false) => "False".to_owned(),
                    J::Str(text) => text.clone(),
                    state => compact(state),
                };
                groups.sort_by_cached_key(|group| (group.state == J::Null, shown(&group.state)));
                groups
            },
        }))
    }

    /// The state of one row, null where it has none.
    fn state(&self, stored: &Stored, row: i64) -> Result<J, Reason> {
        let Some(name) = &self.subject.state else { return Ok(J::Null) };
        let mut statement = self
            .reader
            .conn
            .prepare_cached(&format!(
                "SELECT {} FROM {} WHERE i.row_id=?",
                stored.columns(&[name]),
                stored.join()
            ))
            .map_err(self.reader.fail(Reason::StoreError))?;
        let mut rows = statement.query([row]).map_err(self.reader.fail(Reason::StoreError))?;
        let row = rows.next().map_err(self.reader.fail(Reason::StoreError))?.ok_or(Reason::PageUnported)?;
        let state = stored
            .cells(row, 0, &[name], DECODED)
            .and_then(|cells| cells.value(self.reader.conn, &Memo::default(), row, 0, name))
            .map_err(|fault| self.fault(fault))?;
        match state {
            J::Null | J::Bool(_) | J::Int(_) | J::Str(_) => Ok(state),
            _ => Err(Reason::PageUnported),
        }
    }

    fn fault(&self, fault: Fault) -> Reason {
        match fault {
            Fault::Cell(_) => Reason::PageUnported,
            Fault::Sql(error) => self.reader.fail(Reason::StoreError)(error),
        }
    }

    /// The subject's newest rows, each with the values that an entry shows.
    pub fn newest(&self, now: i64, zone: &Zone) -> Result<Vec<Newest>, Reason> {
        let fail = self.reader.fail(Reason::StoreError);
        let stored = self.stored()?;
        let Roles { source, row, order, .. } = self.roles(&stored)?;
        let by = match order {
            Some(Role { unknown, key, .. }) => format!("{unknown},{} DESC,", key.ok_or(Reason::CollectionShape)?),
            None => String::new(),
        };
        if by.contains(operand::OPERAND) {
            operand::register(self.reader.conn, None).map_err(&fail)?;
        }
        let ids: Vec<i64> = {
            let mut statement = self
                .reader
                .conn
                .prepare(&format!(
                    "SELECT r.row_id FROM item_references r CROSS JOIN {source} ON {row}=r.row_id \
                     WHERE {CITED} ORDER BY {by}r.row_id DESC LIMIT :recent"
                ))
                .map_err(&fail)?;
            let rows = statement.query_map(
                named_params! {":collection": self.id, ":field": self.subject.field, ":page": self.key,
                ":recent": self.subject.recent},
                |row| row.get(0),
            );
            let ids: Result<_, _> = rows.map_err(&fail)?.collect();
            ids.map_err(&fail)?
        };
        let mut names: Vec<&str> = Vec::new();
        let Subject { order, measure, show, .. } = self.subject;
        for name in order.iter().chain([measure]).chain(show) {
            if !names.contains(&name.as_str()) {
                names.push(name);
            }
        }
        let mut statement = self
            .reader
            .conn
            .prepare(&format!(
                "SELECT i.item_key,t.committed_at,t.operation='legacy_import' AND t.legacy_event_json IS NULL,{},{} \
                 FROM {} JOIN txns t ON t.txn_id=i.updated_txn WHERE i.row_id=?",
                stored.current(),
                stored.columns(&names),
                stored.join()
            ))
            .map_err(&fail)?;
        let memo = Memo::default();
        let mut newest = Vec::with_capacity(ids.len());
        for id in ids {
            let mut rows = statement.query([id]).map_err(&fail)?;
            let row = rows.next().map_err(&fail)?.ok_or(Reason::PageUnported)?;
            let held = |at: usize| row.get::<_, Option<bool>>(at).map(Option::unwrap_or_default);
            let item: String = row.get(0).map_err(&fail)?;
            if !held(3).map_err(&fail)? || !canonical_uuid(&item) {
                return Err(Reason::PageUnported);
            }
            let cells = stored.cells(row, 4, &names, DECODED).map_err(|fault| self.fault(fault))?;
            let mut values = Vec::with_capacity(names.len());
            for (at, name) in names.iter().enumerate() {
                let value = cells.value(self.reader.conn, &memo, row, at, name).map_err(|fault| self.fault(fault))?;
                if matches!(value, J::Arr(_) | J::Obj(_)) {
                    return Err(Reason::PageUnported);
                }
                values.push(((*name).to_owned(), value));
            }
            let dated = |name: &str| self.columns.iter().any(|column| column.name == name && column.day());
            let dates: Vec<(String, String)> = values
                .iter()
                .filter_map(|(name, value)| match value {
                    J::Str(day) if dated(name) => Some((name.clone(), day.clone())),
                    _ => None,
                })
                .collect();
            let changed: String = row.get(1).map_err(&fail)?;
            let notes = notes(zone, now, &changed, &dates)?;
            newest.push(Newest { item, values, changed, bound: held(2).map_err(&fail)?, notes });
        }
        Ok(newest)
    }
}

/// The SQL for the decimal places of a real value as it was written (`_decimal_places`).
fn places(value: &str) -> String {
    let text = format!("printf('%!.15g',{value})");
    let mark = format!("instr({text},'e')");
    format!(
        "CASE WHEN abs({value}) BETWEEN 1e-4 AND 1e14 THEN length(ltrim({text},'-0123456789'))-1 \
         ELSE CASE WHEN {mark} THEN max(0,{mark}-1-instr({text},'.')-CAST(substr({text},{mark}+1) AS INTEGER)) \
         ELSE length({text})-instr({text},'.') END END"
    )
}

fn add(sum: Option<J>, next: J) -> Result<J, Reason> {
    let real = |value: &J| match value {
        J::Int(whole) => Ok(*whole as f64),
        J::Float(real) => Ok(*real),
        _ => Err(Reason::PageUnported),
    };
    match (sum, next) {
        (None, next) => Ok(next),
        // Python says that a sum past the range could not be read.
        (Some(J::Int(sum)), J::Int(next)) => sum.checked_add(next).map(J::Int).ok_or(Reason::PageUnported),
        (Some(sum), next) => Ok(J::Float(real(&sum)? + real(&next)?)),
    }
}

/// `_exact`: a sum of reals has no more decimal places than its values.
///
/// SQLite and Python have each changed how they add reals. Refused where two ways could end at different numbers with
/// `places` places: `summed` values of the total size `size` differ by less than `summed * size * EPSILON`.
fn exact(total: J, places: usize, (summed, size): (i64, f64)) -> Result<J, Reason> {
    match total {
        J::Float(total) if total.is_finite() => {
            if summed > 1 && summed as f64 * size * f64::EPSILON * 4.0 > 0.1_f64.powf(places as f64) {
                return Err(Reason::PageUnported);
            }
            let rounded: f64 = format!("{total:.places$}").parse().map_err(|_| Reason::PageUnported)?;
            Ok(J::Float(rounded + 0.0))
        }
        J::Float(_) => Err(Reason::PageUnported),
        total => Ok(total),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a total that shows the noise of binary floats, or that reads "-0.0".
    #[test]
    fn a_sum_has_the_places_of_its_values() {
        let sum = |values: &[f64], places| {
            let sum = values.iter().map(|value| J::Float(*value)).try_fold(None, |sum, next| add(sum, next).map(Some));
            let size = values.iter().map(|value| value.abs()).sum();
            exact(sum.unwrap().unwrap(), places, (values.len() as i64, size)).map(|sum| compact(&sum))
        };
        let equal = |sum: Result<String, Reason>, text: &str| assert_eq!(sum.unwrap(), text);
        equal(sum(&[0.1, 0.2], 1), "0.3");
        equal(sum(&[-0.1, -0.2, 0.3], 1), "0.0");
        equal(sum(&[12.35, 0.4], 2), "12.75");
        equal(sum(&[1.0 / 3.0], 15), "0.333333333333333");
        // The last places of these depend on the order and the way of adding.
        assert!(sum(&[1.0 / 3.0, 1.0 / 7.0, 1.0 / 9.0, 1.0 / 11.0], 15).is_err());
        assert!(sum(&[1e15, 0.5], 1).is_err());
        assert_eq!(compact(&add(Some(J::Int(2)), J::Float(0.5)).unwrap()), "2.5");
        assert!(add(Some(J::Int(i64::MAX)), J::Int(1)).is_err());
        assert!(exact(J::Float(f64::INFINITY), 2, (1, 0.0)).is_err());
    }
}
