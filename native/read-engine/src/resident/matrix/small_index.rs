//! Candidate selection only. A matching bit gives no error bound, so a shortlist cannot serve as a full lane.
//! The caller owns the store window and supplies its page admission check and sidecar readers.

use super::{changed, product, Row, Token, FOLLOWED, THREADS, UNIT};
use crate::protocol::Reason;
use crate::resident::proof::Sidecar;
use crate::store::Control;
use rusqlite::Connection;
use std::collections::BTreeMap;
use std::sync::Arc;

const WIDTH: usize = 1024;
const FINALISTS: usize = 1000;
const FIRST: usize = FINALISTS * 8;
type Vector = [f32; WIDTH];
type Pages = BTreeMap<Arc<str>, Arc<[Code]>>;

#[derive(Debug, PartialEq)]
enum Matches {
    Complete(Vec<Row>),
    Shortlist(Vec<Row>),
}

impl Matches {
    fn complete(self) -> Result<Vec<Row>, Reason> {
        match self {
            Self::Complete(rows) => Ok(rows),
            Self::Shortlist(_) => Err(Reason::VectorLane),
        }
    }
}

#[derive(PartialEq)]
struct Code {
    signs: [u64; WIDTH / 64],
    scale: f32,
    offset: f32,
}

impl Code {
    fn read(blob: &[u8], mean: &Vector) -> Result<Self, Reason> {
        let (values, tail) = blob.as_chunks::<4>();
        if values.len() != WIDTH || !tail.is_empty() {
            return Err(Reason::VectorLane);
        }
        Self::encode(values.iter().copied().map(f32::from_le_bytes), mean)
    }

    fn encode(values: impl Iterator<Item = f32>, mean: &Vector) -> Result<Self, Reason> {
        let mut signs = [0; WIDTH / 64];
        let (mut length, mut square, mut absolute, mut offset) = (0.0, 0.0, 0.0, 0.0);
        for (i, (x, &centre)) in values.zip(mean).enumerate() {
            length += x * x;
            let residual = x - centre;
            signs[i / 64] |= u64::from(residual > 0.0) << (i % 64);
            square += residual * residual;
            absolute += residual.abs();
            offset += x * centre;
        }
        if !length.is_finite() || (length - 1.0).abs() > UNIT {
            return Err(Reason::VectorLane);
        }
        let scale = if absolute == 0.0 { 0.0 } else { square / absolute };
        Ok(Self { signs, scale, offset })
    }

    fn matches(&self, query: &Self) -> usize {
        self.signs.iter().zip(&query.signs).map(|(a, b)| (!(a ^ b)).count_ones() as usize).sum()
    }

    fn estimate(&self, table: &Table) -> f32 {
        // The missing term mean · (query - mean) is constant across the ranking.
        let sum: f32 =
            self.signs.iter().flat_map(|x| x.to_le_bytes()).zip(&table.0).map(|(byte, sums)| sums[byte as usize]).sum();
        sum * self.scale + self.offset
    }
}

/// Each possible byte contributes the sum of eight signed coordinates of the centred question.
struct Table(Vec<[f32; 256]>);

impl Table {
    fn new(query: &Vector, mean: &Vector) -> Self {
        let mut table = vec![[0.0; 256]; WIDTH / 8];
        for (i, sums) in table.iter_mut().enumerate() {
            for (byte, sum) in sums.iter_mut().enumerate() {
                for bit in 0..8 {
                    let at = i * 8 + bit;
                    let x = query[at] - mean[at];
                    *sum += if byte & (1 << bit) != 0 { x } else { -x };
                }
            }
        }
        Self(table)
    }
}

struct Index {
    source: Sidecar,
    token: Token,
    mean: Vector,
    pages: Pages,
}

fn check(control: &Control) -> Result<(), Reason> {
    control.stop_reason().map_or(Ok(()), Err)
}

fn snapshot(conn: &Connection, source: &Sidecar) -> Result<Token, Reason> {
    if conn.path() != Some(source.file.as_str()) || source.file.is_empty() {
        return Err(Reason::IdentityMismatch);
    }
    if source.width(conn)? != WIDTH {
        return Err(Reason::VectorLane);
    }
    let token = Token::read(conn).map_err(|_| Reason::VectorsBehind)?;
    if token.instance <= 0 || token.epoch < 0 || token.generation < 0 {
        return Err(Reason::VectorsBehind);
    }
    Ok(token)
}

impl Index {
    fn load(conn: &mut Connection, source: Sidecar, mean: Vector, control: &Control) -> Result<Self, Reason> {
        let square = mean.iter().map(|x| x * x).sum::<f32>();
        if !square.is_finite() || square > 1.0 + UNIT {
            return Err(Reason::VectorLane);
        }
        let tx = conn.transaction().map_err(|_| Reason::VectorsBehind)?;
        let token = snapshot(&tx, &source)?;
        let mut index = Self { source, token, mean, pages: Pages::new() };
        index.fill(&tx, None, control)?;
        if token.generation == 0 && !index.pages.is_empty() {
            return Err(Reason::VectorsBehind);
        }
        Ok(index)
    }

    /// Build a replacement alongside the pinned version. A gap or reset requires a new load.
    fn follow(&self, conn: &mut Connection, control: &Control) -> Result<Self, Reason> {
        let tx = conn.transaction().map_err(|_| Reason::VectorsBehind)?;
        let token = snapshot(&tx, &self.source)?;
        if !token.follows(&self.token) {
            return Err(Reason::VectorsBehind);
        }
        let paths = changed(&tx, &self.token, token, FOLLOWED)
            .map_err(|_| Reason::VectorsBehind)?
            .ok_or(Reason::VectorsBehind)?;
        let mut pages = self.pages.clone();
        for path in &paths {
            pages.remove(path.as_str());
        }
        let mut next = Self { source: self.source.clone(), token, mean: self.mean, pages };
        next.fill(&tx, Some(&paths), control)?;
        Ok(next)
    }

    fn fill(&mut self, conn: &Connection, paths: Option<&[String]>, control: &Control) -> Result<(), Reason> {
        let fail = |_| control.refusal(Reason::VectorLane);
        let sql = match paths {
            None => "SELECT file_path, chunk_idx, vector FROM chunks ORDER BY file_path, chunk_idx",
            Some(_) => {
                "SELECT file_path, chunk_idx, vector FROM chunks
                        WHERE file_path IN (SELECT value FROM json_each(?)) ORDER BY file_path, chunk_idx"
            }
        };
        let mut statement = conn.prepare(sql).map_err(fail)?;
        let names = paths.map(serde_json::to_string).transpose().map_err(|_| Reason::VectorLane)?;
        let mut rows = statement.query(rusqlite::params_from_iter(names)).map_err(fail)?;
        let mut page = String::new();
        let mut codes = Vec::new();
        while let Some(row) = rows.next().map_err(fail)? {
            check(control)?;
            let path = row.get_ref(0).map_err(fail)?.as_str().map_err(|_| Reason::VectorLane)?;
            if path.is_empty() || path.contains('\0') {
                return Err(Reason::VectorLane);
            }
            if path != page {
                if !codes.is_empty() {
                    self.pages.insert(page.into(), std::mem::take(&mut codes).into());
                }
                page = path.to_owned();
            }
            // Python writes a whole page, numbered from zero. The offset is its stable key in this snapshot.
            if row.get::<_, i64>(1).map_err(fail)? != codes.len() as i64 {
                return Err(Reason::VectorLane);
            }
            let bytes = row.get_ref(2).map_err(fail)?.as_blob().map_err(|_| Reason::VectorLane)?;
            codes.push(Code::read(bytes, &self.mean)?);
        }
        if !codes.is_empty() {
            self.pages.insert(page.into(), codes.into());
        }
        check(control)
    }
}

struct Candidate<'a> {
    path: &'a Arc<str>,
    chunk: usize,
    code: &'a Code,
    rank: f32,
}

fn retain_best(candidates: &mut Vec<Candidate>, keep: usize) {
    if candidates.len() > keep {
        candidates.select_nth_unstable_by(keep, |a, b| {
            b.rank.total_cmp(&a.rank).then_with(|| (a.path, a.chunk).cmp(&(b.path, b.chunk)))
        });
        candidates.truncate(keep);
    }
}

impl Index {
    fn search(
        &self,
        query: &Vector,
        mut admitted: impl FnMut(&str) -> Result<bool, Reason>,
        readers: &mut [Connection],
        control: &Control,
    ) -> Result<Matches, Reason> {
        check(control)?;
        let question = Code::encode(query.iter().copied(), &self.mean)?;
        // Check the vault before offering page names to this request's admission rule.
        let reader = readers.first_mut().ok_or(Reason::Warming)?;
        let tx = reader.transaction().map_err(|_| Reason::VectorsBehind)?;
        if snapshot(&tx, &self.source)? != self.token {
            return Err(Reason::VectorsBehind);
        }
        drop(tx);
        // Discard the tail in batches so scratch space stays bounded even on a single huge page.
        let mut candidates = Vec::new();
        for (path, codes) in &self.pages {
            check(control)?;
            if !admitted(path)? {
                continue;
            }
            for (chunk, code) in codes.iter().enumerate() {
                let rank = code.matches(&question) as f32;
                candidates.push(Candidate { path, chunk, code, rank });
                if candidates.len() == 2 * FIRST {
                    check(control)?;
                    retain_best(&mut candidates, FIRST);
                }
            }
        }
        let cut = candidates.len() > FINALISTS;
        if cut {
            retain_best(&mut candidates, FIRST);
            let table = Table::new(query, &self.mean);
            for item in &mut candidates {
                item.rank = item.code.estimate(&table);
            }
            retain_best(&mut candidates, FINALISTS);
        }
        candidates.sort_unstable_by_key(|item| (item.path, item.chunk));
        let mut rows = self.exact(query, &candidates, readers, control)?;
        rows.sort_unstable_by(|a, b| {
            b.score.total_cmp(&a.score).then_with(|| (&a.path, a.chunk).cmp(&(&b.path, b.chunk)))
        });
        check(control)?;
        Ok(if cut { Matches::Shortlist(rows) } else { Matches::Complete(rows) })
    }

    fn exact(
        &self,
        query: &Vector,
        candidates: &[Candidate],
        readers: &mut [Connection],
        control: &Control,
    ) -> Result<Vec<Row>, Reason> {
        let Some((first, rest)) = readers.split_first_mut() else { return Err(Reason::Warming) };
        let count = THREADS.min(rest.len() + 1);
        // Even an empty result needs a current generation: a save could have added the first match.
        if candidates.len() <= 1 || count == 1 {
            return self.batch(first, query, candidates, control);
        }
        let size = candidates.len().div_ceil(count);
        std::thread::scope(|scope| {
            let mut jobs = Vec::new();
            for (part, reader) in candidates.chunks(size).zip(std::iter::once(first).chain(rest)) {
                let job = std::thread::Builder::new()
                    .spawn_scoped(scope, move || self.batch(reader, query, part, control))
                    .map_err(|_| Reason::MemoryGrant)?;
                jobs.push(job);
            }
            let mut rows = Vec::with_capacity(candidates.len());
            for job in jobs {
                rows.extend(job.join().map_err(|_| Reason::VectorLane)??);
            }
            Ok(rows)
        })
    }

    fn batch(
        &self,
        reader: &mut Connection,
        query: &Vector,
        part: &[Candidate],
        control: &Control,
    ) -> Result<Vec<Row>, Reason> {
        let fail = |_| control.refusal(Reason::VectorLane);
        let tx = reader.transaction().map_err(fail)?;
        if snapshot(&tx, &self.source)? != self.token {
            return Err(Reason::VectorsBehind);
        }
        let keys: Vec<_> = part.iter().map(|c| (c.path.as_ref(), c.chunk)).collect();
        let keys = serde_json::to_string(&keys).map_err(|_| Reason::VectorLane)?;
        let mut statement = tx
            .prepare(
                "SELECT j.key, c.vector FROM json_each(?) j LEFT JOIN chunks c
             ON c.file_path = json_extract(j.value, '$[0]') AND c.chunk_idx = json_extract(j.value, '$[1]')",
            )
            .map_err(fail)?;
        let mut found = statement.query([keys]).map_err(fail)?;
        let mut seen = vec![false; part.len()];
        let mut rows = Vec::with_capacity(part.len());
        while let Some(row) = found.next().map_err(fail)? {
            check(control)?;
            let at = usize::try_from(row.get::<_, i64>(0).map_err(fail)?).map_err(|_| Reason::VectorLane)?;
            let item = part.get(at).ok_or(Reason::VectorLane)?;
            let blob = row.get_ref(1).map_err(fail)?.as_blob().map_err(|_| Reason::VectorLane)?;
            if seen[at] || Code::read(blob, &self.mean)? != *item.code {
                return Err(Reason::VectorLane);
            }
            seen[at] = true;
            let score = product(blob, query).ok_or(Reason::VectorLane)?;
            rows.push(Row { path: item.path.clone(), chunk: item.chunk as i64, score });
        }
        if rows.len() != part.len() {
            return Err(Reason::VectorLane);
        }
        Ok(rows)
    }
}

mod tests;
