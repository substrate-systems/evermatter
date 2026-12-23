//! The rows of the picture sidecar in memory: one vector per picture, and one per kept frame of a video.
//!
//! The chance level of a search is measured over every row (`chance_band`), so a scan scores them all.

use rusqlite::Connection;

use crate::protocol::Reason;
use crate::store::Control;

use super::matrix::Token;

/// How many products a scan sums side by side.
const LANES: usize = 16;

pub struct Pictures {
    pub token: Token,
    /// Each row's file, and its second of a video.
    rows: Vec<(Box<str>, Option<f64>)>,
    width: usize,
    values: Vec<f32>,
}

impl Pictures {
    /// What a load holds, with room for the rows that a commit adds meanwhile.
    pub fn size(conn: &Connection) -> rusqlite::Result<usize> {
        let one = "SELECT count(*), (SELECT length(vector) FROM images LIMIT 1) FROM images";
        let (rows, blob): (i64, Option<i64>) = conn.query_row(one, [], |row| Ok((row.get(0)?, row.get(1)?)))?;
        Ok(((rows + rows / 16 + 64) * (blob.unwrap_or(0) + 128)) as usize)
    }

    pub fn load(conn: &Connection, most: usize, control: &Control) -> Result<Pictures, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let token = Token::read(conn).map_err(fail)?;
        let mut found = Pictures { token, rows: Vec::new(), width: 0, values: Vec::new() };
        let mut statement =
            conn.prepare("SELECT file_path, frame_ts, vector FROM images ORDER BY file_path, frame_ts").map_err(fail)?;
        let mut rows = statement.query([]).map_err(fail)?;
        while let Some(row) = rows.next().map_err(fail)? {
            let blob = row.get_ref(2).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
            let (values, rest) = blob.as_chunks::<4>();
            if !rest.is_empty() || values.is_empty() || (found.width != 0 && found.width != values.len()) {
                return Err(Reason::ImageLane);
            }
            found.width = values.len();
            found.values.extend(values.iter().map(|value| f32::from_le_bytes(*value)));
            found.rows.push((row.get::<_, String>(0).map_err(fail)?.into(), row.get(1).map_err(fail)?));
            if found.bytes() > most {
                return Err(Reason::MemoryGrant);
            }
        }
        // A generation of zero moves for no write, so nothing would show that these rows are old.
        if token.generation() <= 0 && !found.rows.is_empty() {
            return Err(Reason::ImageLane);
        }
        Ok(found)
    }

    pub fn bytes(&self) -> usize {
        self.values.len() * 4 + self.rows.len() * 128
    }

    /// The file and the second of a row.
    pub fn row(&self, at: usize) -> (&str, Option<f64>) {
        (&self.rows[at].0, self.rows[at].1)
    }

    /// Whether two rows hold the same vector, as copies of one picture do.
    pub fn copies(&self, one: usize, other: usize) -> bool {
        let vector = |at: usize| &self.values[at * self.width..(at + 1) * self.width];
        vector(one) == vector(other)
    }

    /// Every row's score, in the order of the rows. None for a query of another width.
    pub fn scores(&self, query: &[f32]) -> Option<Vec<f32>> {
        if self.rows.is_empty() {
            return Some(Vec::new());
        }
        let score = |row: &[f32]| {
            let mut sums = [0.0f32; LANES];
            for (values, asked) in row.chunks(LANES).zip(query.chunks(LANES)) {
                for (sum, (value, asked)) in sums.iter_mut().zip(values.iter().zip(asked)) {
                    *sum += value * asked;
                }
            }
            sums.iter().sum()
        };
        (query.len() == self.width).then(|| self.values.chunks_exact(self.width).map(score).collect())
    }
}
