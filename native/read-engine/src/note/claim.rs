//! What `edit_note` does with an older claim of a page (`observe_memory`): a new claim takes its place and the older
//! one stays there to be read (the operation `supersede`), or the claim gets other words where it stands (`update`)
//! or another verdict and another day to check it by (`assess`).

use serde::Deserialize;
use serde_json::Value;

use super::args::{self, has_plain_lines, is_plain, Call, Detail, Labels, Observation, WireLink};
use super::existing::Held;
use super::page::{fingerprint, kind, reference, Side};
use super::review::Previewed;
use super::rules::Rules;
use super::{back, require};
use crate::derive::inputs::Inputs;
use crate::derive::page::{MEMORY, STORED_MEMORY};
use crate::derive::parse::Reading;
use crate::derive::text::lines;
use crate::derive::unicode::strip;
use crate::derive::units::{Form, Unit};
use crate::edge::text::observation::{self, LEVEL, ROWS};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::read::part_id;
use crate::save::plan::Base;
use crate::save::Refusal;
use crate::sha256::hex_digest;

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Act {
    Supersede,
    Update,
    Assess,
}

impl Act {
    pub fn of(args: &Value) -> Option<Act> {
        match args.get("action").and_then(Value::as_str) {
            Some("supersede_observation") => Some(Act::Supersede),
            Some("edit_observation") => Some(Act::Update),
            Some("assess_observation") => Some(Act::Assess),
            _ => None,
        }
    }

    /// How the log and the answer name it.
    pub fn step(self) -> &'static str {
        match self {
            Act::Supersede => "supersede",
            Act::Update => "update",
            Act::Assess => "assess",
        }
    }
}

/// The fields of `public_tools.EditNote` that these actions take. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    unit: Option<String>,
    span: Option<String>,
    observation: Option<String>,
    text: Option<String>,
    category: Option<Labels>,
    kind: Option<String>,
    as_of: Option<String>,
    verdict: Option<String>,
    check_by: Option<String>,
    tags: Option<Vec<String>>,
    context: Option<String>,
    links: Option<Vec<WireLink>>,
    unlinked_reason: Option<String>,
    review: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

/// What the call says of the older claim.
pub struct Claim {
    pub act: Act,
    pub(super) asked: Asked,
    /// Whether the call says which tags the claim has.
    pub(super) has_tags: bool,
    /// The verdict and the day that an assessment gives. An empty one takes the claim's own away.
    pub(super) verdict: Option<Option<String>>,
    pub(super) check_by: Option<Option<String>>,
    /// Why the claim changed, as the history of the page keeps it.
    pub why: String,
}

/// How the caller names the older claim.
pub(super) enum Asked {
    /// By its name, its reference or its id.
    Unit(String),
    /// By its reference or its id.
    Read(String),
    /// By words of its line.
    Words(String),
}

/// The older claim.
pub struct Old<'a> {
    pub unit: &'a Unit,
    /// What the caller can name it by, beside its reference and its id.
    pub(super) name: String,
}

/// The claim as the caller words it, without a kind and a category where the call names none, and the older one.
pub fn read(act: Act, args: &Value, inputs: &Inputs, rules: &Rules) -> Result<(Call, Claim), Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let is_assessed = act == Act::Assess;
    let has_more = wire.category.is_some() || wire.tags.is_some() || wire.context.is_some();
    require(!is_assessed || !has_more, ArgsUnported)?;
    require((wire.verdict.is_some() || wire.check_by.is_some()) == is_assessed, ArgsUnported)?;
    let (content, context) = match wire.text {
        None if is_assessed => (String::new(), None),
        Some(text) if !is_assessed => args::words(&text, wire.context, rules)?,
        _ => return Err(back(ArgsUnported)),
    };
    let is_kindless = wire.kind.is_none();
    let kind = args::kind(wire.kind, inputs, rules)?;
    // A line cannot say that it replaces another one.
    require(is_kindless || kind.is_some(), ArgsUnported)?;
    let is_told = is_plain(&wire.why, rules) && has_plain_lines(&wire.why) && !strip(&wire.why).is_empty();
    require(is_told, ArgsUnported)?;
    let has_words_only = is_kindless && wire.as_of.is_none() && wire.links.is_none();
    let asked = match (act, wire.unit, wire.span, wire.observation) {
        (Act::Supersede, Some(unit), None, None) => Asked::Unit(strip(&unit).to_owned()),
        (Act::Assess, Some(unit), None, None) if has_words_only => Asked::Unit(strip(&unit).to_owned()),
        (Act::Supersede, None, Some(words), None) => Asked::Words(words),
        (Act::Update, None, None, Some(unit)) if has_words_only => Asked::Read(unit),
        _ => return Err(back(ArgsUnported)),
    };
    let (Asked::Unit(text) | Asked::Read(text) | Asked::Words(text)) = &asked;
    require(!strip(text).is_empty(), ArgsUnported)?;
    let has_tags = wire.tags.is_some();
    let observation = Observation {
        kind,
        categories: wire.category.map(|labels| args::categories(labels, inputs)).transpose()?.unwrap_or_default(),
        content,
        tags: args::tags(wire.tags.unwrap_or_default())?,
        context,
        verdict: None,
        check_by: None,
        as_of: args::day(wire.as_of)?,
        until: None,
    };
    let call = Call {
        note: wire.note,
        observation,
        dates: 0,
        anchor: None,
        links: args::links(wire.links.unwrap_or_default())?,
        reason: args::reason(wire.unlinked_reason)?,
        review: wire.review.map(Previewed::read).transpose()?,
    };
    let verdict = wire.verdict.map(|verdict| args::verdict(Some(verdict), inputs)).transpose()?;
    let check_by = wire.check_by.map(|day| args::day(Some(day))).transpose()?;
    Ok((call, Claim { act, asked, has_tags, verdict, check_by, why: wire.why }))
}

impl Claim {
    /// The one unit of the page that the caller means (`_bind_claim_id`, `_span_claim_target`).
    pub fn find<'a>(&self, note: &Side, units: &[&'a Unit], held: &Held) -> Result<Old<'a>, Refusal> {
        let body = &held.text.body;
        let places: Vec<usize> = match self.asked {
            Asked::Words(_) => body.char_indices().map(|(at, _)| at).chain([body.len()]).collect(),
            Asked::Unit(_) | Asked::Read(_) => Vec::new(),
        };
        let mut found = Vec::new();
        for unit in units {
            let name = match &unit.anchor {
                Some(anchor) => anchor.clone(),
                None => bound(unit, &held.base)?,
            };
            let is_asked = match &self.asked {
                Asked::Unit(asked) if *asked == name => true,
                Asked::Unit(asked) | Asked::Read(asked) => {
                    let of = |scheme| reference(scheme, &note.id, Some(&name));
                    let (emitted, stored) = (of(MEMORY), of(STORED_MEMORY));
                    [&part_id(&stored, fingerprint(unit)?), &emitted, &stored].contains(&asked)
                }
                Asked::Words(words) => {
                    unit.form == Form::Compact
                        && line(&body[places[unit.span.start]..places[unit.span.end]])?.contains(words.as_str())
                }
            };
            if is_asked {
                found.push(Old { unit, name });
            }
        }
        let (Some(old), true) = (found.pop(), found.is_empty()) else { return Err(back(NameUnresolved)) };
        if let Asked::Words(words) = &self.asked {
            // Python looks at every line of a list, whether or not it is a unit.
            require(body.matches(words.as_str()).count() == 1 && !has_markup(body), NameUnresolved)?;
        }
        let is_alone = |anchor| units.iter().filter(|unit| unit.anchor.as_ref() == Some(anchor)).count() == 1;
        require(old.unit.anchor.as_ref().is_none_or(is_alone), PageUnported)?;
        Ok(old)
    }
}

impl Old<'_> {
    /// Gives the changed claim what it has and the caller leaves out. Its tags and its context stay only
    /// where nothing but the category changes.
    pub fn complete_words(
        &self,
        claim: &Claim,
        new: &mut Observation,
        inputs: &Inputs,
        rules: &Rules,
    ) -> Result<(), Refusal> {
        let (old, known) = (self.unit, self.categories());
        require(old.relations.is_empty() && old.block_names.is_empty(), PageUnported)?;
        if old.form == Form::Rich {
            // A row of the reader's own stays in Python, and so does a unit that stands deeper: its section must hold.
            let is_known = old.metadata.0.iter().all(|(key, _)| ROWS.contains(&key.as_str()));
            require(is_known && old.level == Some(LEVEL), PageUnported)?;
            let kind = kind(old, inputs, rules).filter(|kind| *kind == old.kind).ok_or_else(|| back(PageUnported))?;
            let row = |key: &str| old.metadata.get(key).map(str::to_owned);
            new.kind = Some(kind.to_owned());
            new.verdict = args::verdict(row("verdict"), inputs)?;
            new.check_by = args::day(row("check_by"))?;
            (new.as_of, new.until) = args::days(row("as_of"), row("until"))?;
        } else {
            require(claim.act == Act::Update, PageUnported)?; // a line has no verdict
            require(lines(&new.content).len() == 1, ArgsUnported)?;
        }
        if new.categories.is_empty() {
            require(!known.is_empty(), PageUnported)?;
            new.categories = known.clone();
        }
        if claim.act == Act::Assess {
            require(old.anchor.is_some(), PageUnported)?;
            new.content.clone_from(&old.content);
            new.tags.clone_from(&old.tags);
            new.context.clone_from(&old.context);
            let was = (new.verdict.clone(), new.check_by.clone());
            new.verdict = claim.verdict.clone().unwrap_or(new.verdict.take());
            new.check_by = claim.check_by.clone().unwrap_or(new.check_by.take());
            // Python leaves the page alone when the claim stays the same.
            return require(was != (new.verdict.clone(), new.check_by.clone()), ArgsUnported);
        }
        if new.categories != known {
            // Python takes the text as a reader sees its links for the same text.
            require(![&old.content, &new.content].iter().any(|text| text.contains("[[")), ArgsUnported)?;
            if new.content == old.content {
                if !claim.has_tags {
                    new.tags.clone_from(&old.tags);
                }
                new.context = new.context.take().or_else(|| old.context.clone());
            }
            return Ok(());
        }
        // Python leaves the page alone when the line says the same.
        let is_same = new.content == old.content && new.tags == old.tags && new.context == old.context;
        require(!is_same, ArgsUnported)
    }

    /// The body of the page with `claim` in the place of the old one (`_replace_unit`).
    pub fn replaced(&self, body: &str, claim: &Observation, name: &str) -> Option<String> {
        let text = match &claim.kind {
            None => observation::line(claim, name),
            Some(kind) => observation::block(claim, kind, name, LEVEL)?,
        };
        let (start, end) = (byte(body, self.unit.span.start), byte(body, self.unit.span.end));
        let end = start + body[start..end].trim_end_matches(['\r', '\n']).len();
        Some(format!("{}{text}{}", &body[..start], &body[end..]))
    }

    /// Gives the new claim what the old one has and the caller leaves out.
    pub fn complete(&self, claim: &mut Observation, inputs: &Inputs, rules: &Rules) -> Result<(), Refusal> {
        if claim.kind.is_none() {
            let kept = match self.unit.form {
                Form::Rich => kind(self.unit, inputs, rules).ok_or_else(|| back(PageUnported))?,
                Form::Compact => &rules.replacement.kind,
            };
            claim.kind = Some(kept.to_owned());
        }
        if claim.categories.is_empty() {
            claim.categories = self.categories();
        }
        Ok(())
    }

    fn categories(&self) -> Vec<String> {
        self.unit.categories.iter().map(|(_, key)| key.clone()).collect()
    }

    /// The words that Python names the old claim from, when it has no name (`_claim_anchor_payload`). A unit with a
    /// heading gets its name in a row of its own, and that call goes back.
    pub fn words(&self) -> Result<Observation, Refusal> {
        require(self.unit.form == Form::Compact, PageUnported)?;
        Ok(Observation {
            kind: None,
            categories: self.categories(),
            content: self.unit.content.clone(),
            tags: self.unit.tags.clone(),
            context: self.unit.context.clone(),
            verdict: None,
            check_by: None,
            as_of: None,
            until: None,
        })
    }

    /// The page with a name at the end of the old claim's line.
    pub fn with_name(&self, text: &Reading, name: &str) -> Result<String, Refusal> {
        let header = text.stored.strip_suffix(text.body.as_str()).ok_or_else(|| back(PageUnported))?;
        let (before, after) = text.body.split_at(byte(&text.body, self.unit.span.end));
        Ok(format!("{header}{before} ^{name}{after}"))
    }

    /// The references that led to the old claim while it had no name (`AnchorLanding.proposed`).
    pub fn references(&self, note: &Side) -> Result<Vec<String>, Refusal> {
        let own = format!("unit-{}", fingerprint(self.unit)?);
        Ok([&self.name, &own].map(|name| reference(STORED_MEMORY, &note.id, Some(name))).into())
    }
}

/// What a reader finds a unit without a name by: it holds for this version of the page only
/// (`_source_bound_unit_ref`).
fn bound(unit: &Unit, base: &Base) -> Result<String, Refusal> {
    let version = format!("{}\0{}\0{}", fingerprint(unit)?, base.sha256, base.revision);
    Ok(format!("unit-{}", hex_digest(version.as_bytes())))
}

/// A unit's line without the mark of the list. A line that stands deeper in a list is no claim for Python.
fn line(line: &str) -> Result<&str, Refusal> {
    line.strip_prefix("- ").map(strip).ok_or_else(|| back(PageUnported))
}

/// Whether the text may hold a block of HTML, whose lines are no list.
fn has_markup(body: &str) -> bool {
    body.lines().any(|line| line.trim_start().starts_with('<'))
}

pub(super) fn byte(text: &str, chars: usize) -> usize {
    text.char_indices().nth(chars).map_or(text.len(), |(at, _)| at)
}
