use super::*;
use rusqlite::{params, OpenFlags};
use std::collections::BTreeSet;
use std::time::{Duration, Instant};

fn clock() -> Control {
    Control::until(Instant::now() + Duration::from_secs(90))
}

struct Vault {
    source: Sidecar,
    writer: Connection,
}

impl Vault {
    fn new(tag: &str) -> Self {
        let path = std::env::temp_dir().join(format!("small-index-{}-{tag}", std::process::id()));
        std::fs::create_dir(&path).unwrap();
        let file = path.join("passages.sqlite");
        let writer = Connection::open(&file).unwrap();
        writer
            .execute_batch(
                "PRAGMA journal_mode=WAL;
             CREATE TABLE chunks(file_path TEXT, chunk_idx INTEGER, vector BLOB, PRIMARY KEY(file_path, chunk_idx));
             CREATE TABLE chunk_path_log(file_path TEXT PRIMARY KEY, generation INTEGER);
             CREATE TABLE meta(key TEXT PRIMARY KEY, value INTEGER);
             INSERT INTO meta VALUES ('instance', 17), ('generation', 1), ('epoch', 1),
                 ('embedding_model', 'fixture'), ('embedding_fingerprint', 'space'), ('embedding_dim', 1024),
                 ('chunk_path_log_from', 0), ('chunk_path_log_upto', 1);",
            )
            .unwrap();
        let source = serde_json::from_value(serde_json::json!({
            "file": file, "model": ["embedding_model", "fixture"], "fingerprint": ["embedding_fingerprint", "space"],
            "dim": "embedding_dim", "seen": ["revision", "seq"], "terms": ["terms", 1],
            "picture_basis": "", "picture_kind": ""
        }))
        .unwrap();
        Self { source, writer }
    }

    fn reader(&self) -> Connection {
        Connection::open_with_flags(&self.source.file, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap()
    }

    fn load(&self, mean: Vector) -> Result<Index, Reason> {
        Index::load(&mut self.reader(), self.source.clone(), mean, &clock())
    }

    fn put(&self, page: &str, chunk: i64, v: &Vector) {
        self.writer.execute("INSERT INTO chunks VALUES (?, ?, ?)", params![page, chunk, bytes(v)]).unwrap();
    }
}

impl Drop for Vault {
    fn drop(&mut self) {
        let file = std::path::Path::new(&self.source.file);
        std::fs::remove_dir_all(file.parent().unwrap()).unwrap();
    }
}

fn bytes(v: &Vector) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}

fn axis(at: usize) -> Vector {
    let mut x = [0.0; WIDTH];
    x[at] = 1.0;
    x
}

fn all(_: &str) -> Result<bool, Reason> {
    Ok(true)
}

#[test]
fn the_centre_and_both_corrections_matter() {
    assert_eq!(std::mem::size_of::<Code>(), 136);
    let mut mean = [0.0; WIDTH];
    mean[0] = 0.5;
    let x = Code::read(&bytes(&axis(1)), &mean).unwrap();
    let y = Code::read(&bytes(&axis(0)), &mean).unwrap();
    assert_eq!(x.matches(&y), WIDTH - 2);
    assert!((x.estimate(&Table::new(&axis(1), &mean)) - 1.25).abs() < 1e-6);
    assert_eq!(y.estimate(&Table::new(&axis(1), &mean)), -0.25);
    let at_mean = Code::read(&bytes(&axis(0)), &axis(0)).unwrap();
    assert_eq!(at_mean.estimate(&Table::new(&axis(1), &axis(0))), 1.0);
}

#[test]
fn empty_and_small_scans_are_complete_with_exact_ties() {
    let v = Vault::new("tiny");
    let search = |index: Index| index.search(&axis(0), all, &mut [v.reader()], &clock()).unwrap();
    assert_eq!(search(v.load(axis(0)).unwrap()).complete(), Ok(vec![]));
    v.put("b", 0, &axis(0));
    v.put("a", 0, &axis(1));
    v.put("a", 1, &axis(0));
    let row = |path: &str, chunk, score| Row { path: path.into(), chunk, score };
    assert_eq!(
        search(v.load(axis(0)).unwrap()),
        Matches::Complete(vec![row("a", 1, 1.0), row("b", 0, 1.0), row("a", 0, 0.0)])
    );
}

#[test]
fn hidden_matches_cannot_consume_either_cut_or_force_an_incomplete_result() {
    let v = Vault::new("scope");
    v.writer
        .execute(
            "WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i < ?)
         INSERT INTO chunks SELECT 'outside', i, ? FROM n",
            params![FIRST as i64, bytes(&axis(1))],
        )
        .unwrap();
    let mut best = [0.001; WIDTH];
    best[0] = 1.0;
    let best = unit(best);
    v.put("inside", 0, &best);
    let index = v.load([0.0; WIDTH]).unwrap();
    let mut readers = [v.reader(), v.reader()];
    assert_eq!(
        index.search(&axis(0), |p| Ok(p == "inside"), &mut readers, &clock()),
        Ok(Matches::Complete(vec![Row { path: "inside".into(), chunk: 0, score: best[0] }]))
    );
    assert_eq!(index.search(&axis(0), |_| Ok(false), &mut readers, &clock()), Ok(Matches::Complete(vec![])));
    assert_eq!(
        index.search(&axis(0), |_| Err(Reason::PageUnported), &mut readers, &clock()),
        Err(Reason::PageUnported)
    );
    // With no filter, the first cut loses the true winner despite perfect scores for all finalists.
    let cut = index.search(&axis(0), all, &mut readers, &clock()).unwrap();
    let Matches::Shortlist(large) = &cut else { panic!("no completeness proof for a cut") };
    assert_eq!(large.len(), FINALISTS);
    assert!(large.iter().enumerate().all(|(i, r)| r.score == 0.0 && r.chunk == i as i64));
    assert_eq!(cut.complete(), Err(Reason::VectorLane));
}

#[test]
fn a_save_during_selection_cannot_mix_snapshots_or_resurrect_a_deleted_page() {
    let v = Vault::new("edit");
    v.put("a", 0, &axis(0));
    v.put("a", 1, &axis(0));
    v.put("b", 0, &axis(0));
    v.put("c", 0, &axis(2));
    let held = v.load([0.0; WIDTH]).unwrap();
    let mut readers = [v.reader(), v.reader()];
    let during = held.search(
        &axis(0),
        |p| {
            if p == "a" {
                v.writer.execute_batch("BEGIN; DELETE FROM chunks WHERE file_path IN ('a', 'b');").unwrap();
                v.put("a", 0, &axis(1));
                v.writer
                    .execute_batch(
                        "INSERT INTO chunk_path_log VALUES ('a', 2), ('b', 2);
                 UPDATE meta SET value = 2 WHERE key IN ('generation', 'chunk_path_log_upto'); COMMIT;",
                    )
                    .unwrap();
            }
            Ok(true)
        },
        &mut readers,
        &clock(),
    );
    assert_eq!(during, Err(Reason::VectorsBehind));
    let current = held.follow(&mut v.reader(), &clock()).unwrap();
    let result = current.search(&axis(1), all, &mut readers, &clock());
    assert_eq!(result, v.load([0.0; WIDTH]).unwrap().search(&axis(1), all, &mut readers, &clock()));
    assert_eq!(
        result,
        Ok(Matches::Complete(vec![
            Row { path: "a".into(), chunk: 0, score: 1.0 },
            Row { path: "c".into(), chunk: 0, score: 0.0 },
        ]))
    );
    v.writer.execute_batch("UPDATE meta SET value = 3 WHERE key = 'generation'").unwrap();
    assert!(matches!(current.follow(&mut v.reader(), &clock()), Err(Reason::VectorsBehind)));
    v.writer.execute_batch("UPDATE meta SET value = 2 WHERE key = 'epoch'").unwrap();
    assert!(matches!(current.follow(&mut v.reader(), &clock()), Err(Reason::VectorsBehind)));
}

#[test]
fn a_different_vault_or_encoder_cannot_lend_a_row_even_with_the_same_generation() {
    let v = Vault::new("one");
    let other = Vault::new("two");
    for vault in [&v, &other] {
        vault.put("a", 0, &axis(0));
        vault.put("b", 0, &axis(1));
    }
    let index = v.load([0.0; WIDTH]).unwrap();
    assert_eq!(index.search(&axis(0), all, &mut [v.reader(), other.reader()], &clock()), Err(Reason::IdentityMismatch));
    v.writer.execute("UPDATE meta SET value = 'other' WHERE key = 'embedding_fingerprint'", []).unwrap();
    assert_eq!(index.search(&axis(0), all, &mut [v.reader()], &clock()), Err(Reason::VectorLane));
}

#[test]
fn corrupt_or_missing_rows_refuse_the_whole_search() {
    let v = Vault::new("bad");
    v.put("a", 0, &axis(0));
    v.put("b", 0, &axis(1));
    let index = v.load([0.0; WIDTH]).unwrap();
    let search = || index.search(&axis(0), all, &mut [v.reader(), v.reader()], &clock());
    v.writer.execute("UPDATE chunks SET vector=NULL WHERE file_path='b'", []).unwrap();
    assert!(matches!(v.load([0.0; WIDTH]), Err(Reason::VectorLane)));
    assert_eq!(search(), Err(Reason::VectorLane));
    let mut nan = axis(0);
    nan[3] = f32::NAN;
    for blob in
        [vec![0; WIDTH * 4 - 1], vec![0; WIDTH * 4 + 1], bytes(&nan), bytes(&[0.0; WIDTH]), bytes(&[1.0; WIDTH])]
    {
        v.writer.execute("UPDATE chunks SET vector=? WHERE file_path='b'", [blob]).unwrap();
        assert!(matches!(v.load([0.0; WIDTH]), Err(Reason::VectorLane)));
        assert_eq!(search(), Err(Reason::VectorLane));
    }
    v.writer.execute("UPDATE chunks SET vector=? WHERE file_path='b'", [bytes(&axis(2))]).unwrap();
    assert_eq!(search(), Err(Reason::VectorLane));
    v.writer.execute("UPDATE chunks SET chunk_idx=1 WHERE file_path='b'", []).unwrap();
    assert!(matches!(v.load([0.0; WIDTH]), Err(Reason::VectorLane)));
    assert_eq!(search(), Err(Reason::VectorLane));
    v.writer.execute("DELETE FROM chunks", []).unwrap();
    assert_eq!(search(), Err(Reason::VectorLane));
    assert!(matches!(v.load(nan), Err(Reason::VectorLane)));
    assert_eq!(index.search(&nan, all, &mut [v.reader()], &clock()), Err(Reason::VectorLane));
    assert_eq!(index.search(&axis(0), all, &mut [v.reader()], &Control::after(0)), Err(Reason::Deadline));
}

fn unit(mut v: Vector) -> Vector {
    let length = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    v.iter_mut().for_each(|x| *x /= length);
    v
}

fn direction(topic: usize, i: usize) -> f32 {
    if i & (1 << topic) == 0 {
        1.0
    } else {
        -1.0
    }
}

fn top_pages(rows: &[Row]) -> BTreeSet<&str> {
    let mut pages = BTreeSet::new();
    for row in rows {
        pages.insert(row.path.as_ref());
        if pages.len() == 10 {
            break;
        }
    }
    pages
}

#[test]
fn both_rankings_keep_the_best_pages_and_passages_against_full_scoring() {
    // Distractors agree on many weak coordinates. Only the full question tells which bits matter.
    let v = Vault::new("recall");
    let mean = [0.003; WIDTH];
    let questions: [Vector; 3] = std::array::from_fn(|topic| {
        unit(std::array::from_fn(|i| direction(topic, i) * if i < WIDTH / 4 { 1.0 } else { 0.06 }))
    });
    let mut seed = 41_u64;
    let mut random = || {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        (seed >> 40) as f32 / 16777216.0
    };
    let mut truth = vec![vec![]; questions.len()];
    v.writer.execute_batch("BEGIN").unwrap();
    for n in 0..18_432 {
        let topic = n % questions.len();
        let strength = 0.5 + 0.43 * random();
        let x = unit(std::array::from_fn(|i| {
            let agreement = match (n % 2, i < WIDTH / 4) {
                (0, true) => strength,
                (1, false) => 0.92,
                _ => 0.5,
            };
            let sign = if random() < agreement { 1.0 } else { -1.0 };
            mean[i] + direction(topic, i) * sign * (0.03 + 0.003 * random())
        }));
        let path: Arc<str> = format!("p{:05}", n / 2).into();
        let chunk = (n % 2) as i64;
        v.put(&path, chunk, &x);
        for (q, scores) in questions.iter().zip(&mut truth) {
            let dot = x.iter().zip(q).map(|(&a, &b)| f64::from(a) * f64::from(b)).sum::<f64>();
            scores.push(Row { path: path.clone(), chunk, score: dot as f32 });
        }
    }
    v.writer.execute_batch("COMMIT").unwrap();
    let index = v.load(mean).unwrap();
    let mut readers = [v.reader(), v.reader(), v.reader()];
    for filtered in [false, true] {
        let allowed = |path: &str| !filtered || !path.ends_with(['0', '1']);
        for (topic, q) in questions.iter().enumerate() {
            let mut full: Vec<_> = truth[topic].iter().filter(|r| allowed(&r.path)).cloned().collect();
            full.sort_by(|a, b| b.score.total_cmp(&a.score));
            assert!(full.len() > FIRST);
            let result = index.search(q, |path| Ok(allowed(path)), &mut readers, &clock()).unwrap();
            let Matches::Shortlist(rows) = result else { panic!("a cut cannot prove completeness") };
            assert_eq!(rows.len(), FINALISTS);
            assert!(rows.windows(2).all(|p| p[0].score >= p[1].score));
            let scores: BTreeMap<_, _> = full.iter().map(|r| ((&r.path, r.chunk), r.score)).collect();
            let mut seen = BTreeSet::new();
            for r in &rows {
                assert!(seen.insert((&r.path, r.chunk)));
                assert_eq!(scores.get(&(&r.path, r.chunk)), Some(&r.score));
            }
            let pages = top_pages(&rows).intersection(&top_pages(&full)).count();
            let hits = |k| rows[..k].iter().filter(|r| full[..k].contains(r)).count();
            let (ten, passages) = (hits(10), hits(150));
            eprintln!("filtered={filtered} topic={topic} pages={pages}/10 passages={ten}/10 and {passages}/150");
            assert_eq!(pages, 10);
            assert_eq!(ten, 10);
            assert!(passages * 100 >= 96 * 150);
        }
    }
}
