//! Ordered whole-day bounds are exact on the catalogue's settled day columns (
//! `structured_filters._date_range_test` and `lexstore._eligibility_columns`).

use rusqlite::types::Value as Sql;
use serde_json::{Map, Value};

use crate::{calendar, protocol::Reason};

use super::{Expression, UNPORTED};

pub(super) fn column(field: &str) -> Option<&'static str> {
    match field {
        "page.updated" => Some("updated_day"),
        "page.capture_date" => Some("capture_day"),
        _ => None,
    }
}

impl Expression {
    pub(super) fn day_range(&mut self, column: &str, tests: &Map<String, Value>) -> Result<String, Reason> {
        // A missing date fails the bound even inside a complemented expression.
        let mut sql = format!("(p.{column} IS NOT NULL");
        for (operator, operand) in tests {
            let comparison = match operator.as_str() {
                "$gt" => ">",
                "$gte" => ">=",
                "$lt" => "<",
                "$lte" => "<=",
                _ => return Err(UNPORTED),
            };
            // Only a whole-day bound can use this column without knowing the recorded instant.
            let bound = operand.as_str().ok_or(UNPORTED)?;
            if calendar::iso_date(bound).is_none_or(|day| day.iso() != bound) {
                return Err(UNPORTED);
            }
            self.written += bound.len() + super::super::filters::EACH;
            self.values.push(Sql::Text(bound.to_owned()));
            sql += &format!(" AND p.{column} {comparison} ?");
        }
        sql.push(')');
        Ok(sql)
    }
}
