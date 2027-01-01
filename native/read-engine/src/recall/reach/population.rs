//! The cap for rare words depends on the number of pages outside the raw material.

use rusqlite::types::Value;

use super::Reach;
use crate::protocol::Reason;

impl Reach<'_> {
    pub(super) fn population(&self) -> Result<i64, Reason> {
        if let Some((sql, values)) = indexed(&self.rules.raw) {
            return self.count(&sql, values);
        }
        let (clause, values) = self.left_out(&[]);
        self.count(&format!("SELECT COUNT(*) FROM pages p WHERE p.in_kb = 1{clause}"), values)
    }
}

fn indexed(raw: &[String]) -> Option<(String, Vec<Value>)> {
    // The worker sends two folder prefixes. Keep the general query for other frames.
    let [first, second] = raw else { return None };
    let mut values = Vec::new();
    for folder in [first, second] {
        if folder.contains('\0') {
            return None;
        }
        // In the path index's binary order, '0' immediately follows '/'. A range includes
        // every descendant and treats wildcard characters in folder names literally.
        let parent = folder.strip_suffix('/')?;
        values.push(Value::Text(folder.clone()));
        values.push(Value::Text(format!("{parent}0")));
    }
    // Count the scope on its covering index. Unary + keeps SQLite from walking that
    // index again and fetching every page to check its path. OR counts overlaps once.
    let sql = "SELECT (SELECT COUNT(*) FROM pages WHERE in_kb = 1) - \
               (SELECT COUNT(*) FROM pages WHERE +in_kb = 1 AND \
               (path IS NULL OR (path >= ? AND path < ?) OR (path >= ? AND path < ?)))";
    Some((sql.to_owned(), values))
}

#[cfg(test)]
mod tests {
    use rusqlite::{params_from_iter, Connection};

    use super::indexed;

    #[test]
    fn folder_ranges_count_a_page_once_and_only_in_scope() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE pages(path TEXT PRIMARY KEY, in_kb INTEGER);
             INSERT INTO pages VALUES ('é%/a',1), ('é%/a/b',1), ('é%0',1), ('éX/b',1),
                                      ('é%/x',0), ('other',0), ('z/a',1), (NULL,1);",
        ).unwrap();
        for other in ["é%/a/", "é%/", "z/", "missing/"] {
            let folders = ["é%/".to_owned(), other.to_owned()];
            let (sql, values) = indexed(&folders).unwrap();
            let count: i64 = db.query_row(&sql, params_from_iter(values), |row| row.get(0)).unwrap();
            let expected: i64 = db.query_row(
                "SELECT COUNT(*) FROM pages WHERE in_kb = 1 AND NOT
                 (substr(path,1,length(?1)) = ?1 OR substr(path,1,length(?2)) = ?2)",
                folders, |row| row.get(0),
            ).unwrap();
            assert_eq!(count, expected);
        }
    }
}
