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
use crate::derive::regions;
use crate::derive::text::lines;
use crate::derive::unicode::strip;
use crate::derive::units::{self, Form, Unit};
use crate::edge::text::observation::{self, is_closed, LEVEL, ROWS};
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
pub(super) struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    unit: Option<String>,
    span: Option<String>,
    observation: Option<String>,
    expected_revision: Option<i64>,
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
    has_tags: bool,
    /// The kind that the call gives. A line has none.
    kind: Option<Option<String>>,
    /// The verdict and the days that the call gives. An empty one takes the claim's own away.
    verdict: Option<Option<String>>,
    check_by: Option<Option<String>>,
    as_of: Option<Option<String>>,
    /// Why the claim changed, as the history of the page keeps it.
    pub why: String,
}

impl Claim {
    /// A call that names a claim and says nothing new of it.
    pub fn plain(act: Act, asked: Asked, why: String) -> Claim {
        Claim { act, asked, has_tags: false, kind: None, verdict: None, check_by: None, as_of: None, why }
    }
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
    pub name: String,
}

/// The claim as the caller words it, without a kind and a category where the call names none, and the older one.
pub fn read(act: Act, args: &Value, inputs: &Inputs, rules: &Rules) -> Result<(Call, Claim), Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.expected_revision.is_none(), ArgsUnported)?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let is_assessed = act == Act::Assess;
    let has_rows = wire.verdict.is_some() || wire.check_by.is_some();
    let has_words = wire.category.is_some() || wire.tags.is_some() || wire.context.is_some() || wire.as_of.is_some();
    // Python gives a changed claim these relations instead of the ones that it has, or beside them.
    let has_links = wire.links.is_some();
    let is_taken = match act {
        Act::Supersede => !has_rows,
        Act::Update => wire.check_by.is_none() && !has_links,
        Act::Assess => has_rows && !has_words && !has_links,
    };
    require(is_taken, ArgsUnported)?;
    let (content, context) = match wire.text {
        None if is_assessed => (String::new(), None),
        Some(text) if !is_assessed => args::words(&text, wire.context, rules)?,
        _ => return Err(back(ArgsUnported)),
    };
    let named = wire.kind.is_some();
    let kind = args::kind(wire.kind, inputs, rules)?;
    // A line cannot say that it replaces another one, and has no verdict.
    require(act == Act::Update || !named || kind.is_some(), ArgsUnported)?;
    let is_told = is_plain(&wire.why, rules) && has_plain_lines(&wire.why) && !strip(&wire.why).is_empty();
    require(is_told, ArgsUnported)?;
    let asked = match (act, wire.unit, wire.span, wire.observation) {
        (Act::Update, None, None, Some(unit)) => Asked::Read(unit),
        (Act::Supersede | Act::Assess, Some(unit), None, None) => Asked::Unit(strip(&unit).to_owned()),
        (Act::Supersede | Act::Assess, None, Some(words), None) => Asked::Words(words),
        _ => return Err(back(ArgsUnported)),
    };
    let (Asked::Unit(text) | Asked::Read(text) | Asked::Words(text)) = &asked;
    require(!strip(text).is_empty(), ArgsUnported)?;
    let has_tags = wire.tags.is_some();
    let day = |day: Option<String>| day.map(|day| args::day(Some(day))).transpose();
    let as_of = day(wire.as_of)?;
    let observation = Observation {
        kind: kind.clone(),
        categories: wire.category.map(|labels| args::categories(labels, inputs)).transpose()?.unwrap_or_default(),
        content,
        tags: args::tags(wire.tags.unwrap_or_default())?,
        context,
        verdict: None,
        check_by: None,
        as_of: as_of.clone().flatten(),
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
    let (kind, check_by) = (named.then_some(kind), day(wire.check_by)?);
    Ok((call, Claim { act, asked, has_tags, kind, verdict, check_by, as_of, why: wire.why }))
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
            // Python looks at every line of a list, whether or not it is a unit. It takes a claim that says exactly the
            // words before one that holds them, so no space around them may hide another one.
            let words = strip(words);
            require(body.matches(words).count() == 1 && !has_markup(body), NameUnresolved)?;
            // A unit with a heading holds its context in a row of its own, and says both for Python.
            let is_said = |unit: &&Unit| {
                unit.form == Form::Rich && (strip(&unit.content) == words || recalled(unit) == words)
            };
            require(!units.iter().any(is_said), NameUnresolved)?;
        }
        if let Asked::Unit(asked) = &self.asked {
            // A line's name can also be all that another line says. Python then asks which of the two is meant.
            let is_other = |unit: &&Unit| {
                unit.anchor.as_ref() != Some(asked) && (strip(&unit.content) == asked || recalled(unit) == *asked)
            };
            let is_named = old.unit.anchor.as_ref() == Some(asked);
            require(!is_named || !(units.iter().any(is_other) || is_a_line(body, asked)), NameUnresolved)?;
        }
        let is_alone = |anchor| units.iter().filter(|unit| unit.anchor.as_ref() == Some(anchor)).count() == 1;
        require(old.unit.anchor.as_ref().is_none_or(is_alone), PageUnported)?;
        Ok(old)
    }
}

impl Old<'_> {
    /// Gives the changed claim what it has and the caller leaves out, and says how deep its heading stands where it
    /// keeps its place. None for one that Python takes out and puts where a new one of its kind goes. Its tags and
    /// its context stay only where the text and the kind do.
    pub fn complete_words(
        &self,
        claim: &Claim,
        call: &mut Call,
        body: &str,
        inputs: &Inputs,
        rules: &Rules,
    ) -> Result<Option<usize>, Refusal> {
        let (old, new) = (self.unit, &mut call.observation);
        require(old.relations.is_empty(), PageUnported)?;
        let mut was = self.said();
        if old.form == Form::Rich {
            // A row of the reader's own stays in Python.
            let is_known = old.metadata.0.iter().all(|(key, _)| ROWS.contains(&key.as_str()));
            require(is_known, PageUnported)?;
            let kind = kind(old, inputs, rules).filter(|kind| *kind == old.kind).ok_or_else(|| back(PageUnported))?;
            let row = |key: &str| old.metadata.get(key).map(str::to_owned);
            was.kind = Some(kind.to_owned());
            was.verdict = args::verdict(row("verdict"), inputs)?;
            was.check_by = args::day(row("check_by"))?;
            (was.as_of, was.until) = args::days(row("as_of"), row("until"))?;
        }
        if new.categories.is_empty() {
            require(!was.categories.is_empty(), PageUnported)?;
            new.categories.clone_from(&was.categories);
        }
        let kept = |given: &Option<Option<String>>, was: &Option<String>| given.clone().unwrap_or_else(|| was.clone());
        new.kind = kept(&claim.kind, &was.kind);
        new.verdict = kept(&claim.verdict, &was.verdict);
        new.check_by = kept(&claim.check_by, &was.check_by);
        (new.as_of, new.until) = args::days(kept(&claim.as_of, &was.as_of), was.until.clone())?;
        if claim.act == Act::Assess {
            // A unit with a heading keeps its kind, and a line gets the one that the caller names.
            require(new.kind.is_some() && (was.kind.is_none() || new.kind == was.kind), ArgsUnported)?;
            new.content.clone_from(&was.content);
            new.tags.clone_from(&was.tags);
            new.context.clone_from(&was.context);
        } else if new.kind == was.kind && new.categories != was.categories {
            // Python takes the text as a reader sees its links for the same text.
            require(![&was.content, &new.content].iter().any(|text| text.contains("[[")), ArgsUnported)?;
            if new.content == was.content {
                if !claim.has_tags {
                    new.tags.clone_from(&was.tags);
                }
                new.context = new.context.take().or_else(|| was.context.clone());
            }
        }
        // Python leaves the page alone when the claim stays the same.
        require(*new != was, ArgsUnported)?;
        if new.kind.is_none() {
            // A line holds no rows. The registry says which kind holds a day when the caller names none.
            require(new.verdict.is_none() && new.check_by.is_none(), ArgsUnported)?;
            call.dates = [&new.as_of, &new.until].into_iter().flatten().count();
            if call.dates > 0 {
                require(claim.kind.is_none(), ArgsUnported)?;
                new.kind = Some(rules.dated_kind.clone().ok_or_else(|| back(ArgsUnported))?);
                return Ok(None);
            }
            require(lines(&new.content).len() == 1, ArgsUnported)?;
        }
        let (is_line, level) = (new.kind.is_none(), old.level.unwrap_or(LEVEL));
        if old.form == Form::Compact {
            // The lines below it would fall into a unit with a heading.
            return Ok(is_line.then_some(LEVEL));
        }
        let place = [old.span.start, old.span.end].map(|at| byte(body, at));
        let is_whole = level == LEVEL || level > LEVEL && observation::is_whole(body, place, level);
        // Python lifts a deeper unit outside the section of the observations when its words change.
        let is_held = level == LEVEL || claim.act == Act::Assess || observation::is_held(body, place[0]);
        require(is_whole && is_held, PageUnported)?;
        Ok((level == LEVEL || !is_line).then_some(level))
    }

    /// The body of the page with `claim` in the place of the old one (`_replace_unit`), its heading `level` deep, or
    /// without the old one and with `claim` where a new one goes.
    pub fn replaced(
        &self,
        body: &str,
        claim: &Observation,
        name: &str,
        (level, is_dated): (Option<usize>, bool),
    ) -> Option<String> {
        let (start, end) = (byte(body, self.unit.span.start), byte(body, self.unit.span.end));
        let (before, after) = (&body[..start], &body[end..]);
        let Some(level) = level else {
            let content = match &claim.kind {
                None => claim.content.clone(),
                Some(_) => self.with_block_names(body, &claim.content)?,
            };
            let body = format!("{before}{}", after.strip_prefix('\n').unwrap_or(after));
            return observation::placed(&body, &Observation { content, ..claim.clone() }, is_dated, name);
        };
        let text = match &claim.kind {
            None => observation::line(claim, name),
            Some(kind) => {
                let content = self.with_block_names(body, &claim.content)?;
                let block = observation::block(&Observation { content, ..claim.clone() }, kind, name, level);
                block.filter(|block| level == LEVEL || is_closed(block))?
            }
        };
        let after = &body[start + body[start..end].trim_end_matches(['\r', '\n']).len()..];
        Some(format!("{before}{text}{after}"))
    }

    /// The words of a unit under a heading, with the names that Obsidian finds the old claim's blocks by
    /// (`_preserve_block_names`). A line's own name goes to the first paragraph.
    fn with_block_names(&self, body: &str, words: &str) -> Option<String> {
        let old = self.unit;
        let named = match (&old.anchor, old.form) {
            (Some(name), Form::Compact) => regions::with_block_name(words, name).ok()??,
            (_, Form::Rich) if !old.block_names.is_empty() => {
                let was = units::body_of(&body[byte(body, old.span.start)..byte(body, old.span.end)]);
                match words == old.content {
                    true => was.to_owned(),
                    false => regions::retain_block_names(was, words).ok()?,
                }
            }
            _ => return Some(words.to_owned()),
        };
        Some(strip(&named).to_owned())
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
        Ok(self.said())
    }

    /// What the old claim says, without its kind and its rows.
    fn said(&self) -> Observation {
        Observation {
            kind: None,
            categories: self.categories(),
            content: self.unit.content.clone(),
            tags: self.unit.tags.clone(),
            context: self.unit.context.clone(),
            verdict: None,
            check_by: None,
            as_of: None,
            until: None,
        }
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

/// Whether a line of the page says just these words, after the mark of a list or a task.
fn is_a_line(body: &str, words: &str) -> bool {
    let is_mark = |c: char| c.is_whitespace() || c.is_ascii_digit() || "-*+.)[]xX".contains(c);
    lines(body).iter().any(|line| strip(line.text()).strip_suffix(words).is_some_and(|mark| mark.chars().all(is_mark)))
}

/// What a unit with a heading says, with its context (`session_units.authored_text`).
fn recalled(unit: &Unit) -> String {
    match unit.context.as_deref() {
        Some(context) if !context.is_empty() => format!("{} ({context})", unit.content),
        _ => unit.content.clone(),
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
