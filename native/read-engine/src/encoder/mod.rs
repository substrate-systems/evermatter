//! The query encoders: the worker's own model bytes on the worker's own ONNX Runtime (design D6).
//!
//! A vector lane compares a query with vectors that the worker's encoder wrote, so both must compute in one space.
//! The engine therefore opens the runtime library and the artefact that the worker names, and hashes the artefact
//! itself: the digest is part of the space's identity, which the vector store records beside its rows.

mod tokenizer;
mod wordpiece;

use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use ort::ep;
use ort::session::builder::GraphOptimizationLevel;
use ort::session::Session;
use ort::value::Tensor;
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::protocol::FileIdentity;
use crate::search::query::space;
use tokenizer::Tokenizer;
use wordpiece::WordPiece;

/// The encoder could not be opened or run. Python encodes; the engine names no cause to a caller.
#[derive(Debug)]
pub struct Failed;

/// What one of the worker's encoders is: its files, and the settings that decide a vector.
#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Settings {
    /// The runtime library of the worker's own wheel.
    pub library: PathBuf,
    /// The artefact's folder and its files in the order of their digest, the graph first.
    pub artifact: PathBuf,
    pub files: Vec<String>,
    /// The first 16 hex digits of the digest over those files.
    pub digest: String,
    pub tokenizer: PathBuf,
    pub max_tokens: usize,
    pub query_prefix: String,
    pub collapse_whitespace: bool,
    pub threads: usize,
    /// Keep the weights in the file's own pages, which every process that maps the artefact shares.
    pub share_weights: bool,
    /// The graph output that is the text's vector, for the encoder of image queries. Without it the vector is the
    /// state of the text's first token.
    pub output: Option<String>,
    /// Give memory and processor back between runs (`configure_onnx_media_session_options`).
    pub quiet: bool,
}

impl Settings {
    /// The size of the artefact's files.
    pub fn bytes(&self) -> Result<u64, Failed> {
        let size = |name| std::fs::metadata(self.artifact.join(name)).map(|file| file.len()).map_err(|_| Failed);
        self.files.iter().map(size).sum()
    }
}

enum Words {
    Unigram(Tokenizer),
    Pieces(WordPiece),
}

pub struct Encoder {
    words: Words,
    session: Mutex<Session>,
    output: Option<String>,
    prefix: String,
    collapse: bool,
}

impl Encoder {
    /// Hash the artefact, then open it. This takes seconds and the model's memory: never on a request's thread.
    pub fn open(settings: &Settings) -> Result<Encoder, Failed> {
        let paths: Vec<PathBuf> = settings.files.iter().map(|name| settings.artifact.join(name)).collect();
        let before: Vec<_> = paths.iter().map(|path| FileIdentity::of(path)).collect();
        if paths.is_empty() || before.contains(&None) || digest(&settings.files, &paths)? != settings.digest {
            return Err(Failed);
        }
        let words = match settings.output {
            None => Tokenizer::open(&settings.tokenizer, settings.max_tokens).map(Words::Unigram),
            Some(_) => WordPiece::open(&settings.tokenizer, settings.max_tokens).map(Words::Pieces),
        }
        .map_err(|_| Failed)?;
        let session = session(settings, &paths[0]).map_err(|_| Failed)?;
        // The runtime opened the paths again: they must still be the files that were hashed.
        if paths.iter().map(|path| FileIdentity::of(path)).ne(before) {
            return Err(Failed);
        }
        Ok(Encoder {
            words,
            session: Mutex::new(session),
            output: settings.output.clone(),
            prefix: settings.query_prefix.clone(),
            collapse: settings.collapse_whitespace,
        })
    }

    /// The unit vector of a query, as `_OnnxEncoder` or `OnnxClipQueryEncoder` computes it for one text.
    pub fn query(&self, text: &str) -> Result<Vec<f32>, Failed> {
        self.run(&self.ids(text).ok_or(Failed)?).map_err(|_| Failed)
    }

    /// The unit vector of a text that is read up to `most` tokens, as recall reads a turn.
    pub fn turn(&self, text: &str, most: usize) -> Result<Vec<f32>, Failed> {
        let Words::Unigram(words) = &self.words else {
            return Err(Failed);
        };
        self.run(&words.encode_within(&self.written(text), most)).map_err(|_| Failed)
    }

    /// The token ids of a query, or none when only the worker's tokeniser can tell them.
    pub fn ids(&self, text: &str) -> Option<Vec<i64>> {
        let text = self.written(text);
        match &self.words {
            Words::Unigram(words) => Some(words.encode(&text)),
            Words::Pieces(words) => words.encode(&text),
        }
    }

    /// The text that the tokeniser reads for a query.
    fn written(&self, text: &str) -> String {
        let mut text = format!("{}{text}", self.prefix);
        if self.collapse {
            text = text.split(space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ");
        }
        text
    }

    fn run(&self, ids: &[i64]) -> ort::Result<Vec<f32>> {
        let mut session = self.session.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let mut inputs = Vec::new();
        for input in session.inputs() {
            let row = match input.name() {
                "input_ids" => ids.to_vec(),
                "attention_mask" => vec![1; ids.len()],
                "token_type_ids" => vec![0; ids.len()],
                other => return Err(ort::Error::new(format!("unknown input {other}"))),
            };
            inputs.push((input.name().to_string(), Tensor::from_array(([1, ids.len()], row))?));
        }
        let outputs = session.run(inputs)?;
        let output = match &self.output {
            None => Some(&outputs[0]),
            Some(name) => outputs.get(name),
        };
        let (shape, values) = output.ok_or_else(|| ort::Error::new("no such output"))?.try_extract_tensor::<f32>()?;
        let width = match (&self.output, &shape[..]) {
            (Some(_), [1, width]) => *width,
            (None, [1, _, width]) => *width,
            _ => return Err(ort::Error::new("unexpected output shape")),
        };
        // The first token's state stands for the text (`cls` pooling). Either vector's L2 norm becomes 1.
        let pooled = values.get(..width as usize).ok_or_else(|| ort::Error::new("empty output"))?;
        let squares: Vec<f32> = pooled.iter().map(|value| value * value).collect();
        let norm = sum(&squares).sqrt();
        if !(norm > 0.0 && norm.is_finite()) {
            return Err(ort::Error::new("empty vector"));
        }
        Ok(pooled.iter().map(|value| value / norm).collect())
    }
}

/// NumPy's sum of a row (`pairwise_sum`), whose rounding the worker's vectors carry.
fn sum(row: &[f32]) -> f32 {
    const BLOCK: usize = 128;
    if row.len() > BLOCK {
        let half = row.len() / 2;
        let (left, right) = row.split_at(half - half % 8);
        return sum(left) + sum(right);
    }
    let (eights, rest) = row.as_chunks::<8>();
    let Some((first, others)) = eights.split_first() else { return rest.iter().sum() };
    let mut lanes = *first;
    for eight in others {
        lanes.iter_mut().zip(eight).for_each(|(lane, value)| *lane += value);
    }
    let [a, b, c, d, e, f, g, h] = lanes;
    rest.iter().fold(((a + b) + (c + d)) + ((e + f) + (g + h)), |total, value| total + value)
}

fn session(settings: &Settings, graph: &Path) -> ort::Result<Session> {
    ort::init_from(&settings.library).map_err(|error| ort::Error::new(error.to_string()))?.commit();
    let mut builder = Session::builder()?
        .with_optimization_level(GraphOptimizationLevel::All)?
        .with_intra_threads(settings.threads)?
        .with_inter_threads(1)?
        .with_prepacking(!settings.share_weights)?;
    if settings.quiet {
        builder = builder
            .with_execution_providers([ep::CPU::default().with_arena_allocator(false).build()])?
            .with_intra_op_spinning(false)?
            .with_inter_op_spinning(false)?;
    }
    builder.commit_from_file(graph)
}

/// `artifact_sha256`, cut to the digits that a fingerprint names.
fn digest(names: &[String], paths: &[PathBuf]) -> Result<String, Failed> {
    let mut hash = Sha256::new();
    let mut chunk = vec![0; 1 << 20];
    for (name, path) in names.iter().zip(paths) {
        hash.update(name.as_bytes());
        hash.update([0]);
        let mut file = std::fs::File::open(path).map_err(|_| Failed)?;
        loop {
            match file.read(&mut chunk).map_err(|_| Failed)? {
                0 => break,
                read => hash.update(&chunk[..read]),
            }
        }
    }
    Ok(hash.finalize()[..8].iter().map(|byte| format!("{byte:02x}")).collect())
}
