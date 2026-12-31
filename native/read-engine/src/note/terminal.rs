//! What Python stores as the result of a committed save of a note (`mutation_terminal.committed_terminal`): the parts
//! that every such save has, and the whole answer of `add_observation`.

use std::collections::BTreeMap;

use super::page::{categories, fingerprint, kind, reference, Side};
use super::relations::Relations;
use super::review::Standing;
use super::rules::{Finding, Known, Rules};
use super::{back, require, Suffix};
use crate::derive::inputs::Inputs;
use crate::derive::page::{MEMORY, STORED_MEMORY};
use crate::derive::pyjson::{dumps, DEFAULT};
use crate::derive::unicode::{is_space, split_space};
use crate::derive::units::{Form, Unit, GOVERNED_KEYS};
use crate::json::J;
use crate::protocol::Reason::PageUnported;
use crate::read::part_id;
use crate::save::{terminal, Refusal};

/// The bounds of one answer (`semantic_feedback`). Past one of them Python cuts the answer and says what it left out.
const MAX_FEEDBACK: usize = 8;
const MAX_COUNTS: usize = 32;
const MAX_NESTED: usize = 8;
pub const MAX_FACTS: usize = 16;
pub const MAX_ITEMS: usize = 32;
const MAX_STRING_BYTES: usize = 256;
pub(crate) const MAX_ANSWER_BYTES: usize = 120 * 1024;
/// The derivations that the save's own commit holds (`Plan::derived`), and how an answer says that they are done.
const DERIVED: [&str; 3] = ["memory_refs", "lexstore", "epistemic_graph"];
const DONE: &str = "store_derivation";
/// `observe_memory._QUOTED_LINE`: the characters of a replaced line that an answer quotes.
const QUOTED_LINE: usize = 120;

/// The note as the save leaves it, and what the registries make of it.
#[derive(Clone, Copy)]
pub struct Note<'a> {
    pub rules: &'a Rules,
    pub inputs: &'a Inputs,
    pub side: &'a Side,
    /// Every unit of the page.
    pub units: &'a [&'a Unit],
}

/// What the answer says of the new unit.
pub struct Added<'a> {
    /// What the call did with it.
    pub step: &'static str,
    pub note: Note<'a>,
    pub unit: &'a Unit,
    pub suffix: Option<Suffix<'a>>,
    /// How many dates gave the unit its kind (`observe_memory._dated_default_outcome`).
    pub dates: usize,
    /// The words of the older claim that this one takes the place of.
    pub replaced: Option<&'a str>,
    /// What the caller learns of the links in the new text.
    pub warnings: &'a [String],
    /// The body that holds the units.
    pub body: &'a str,
    pub before: &'a str,
    pub after: &'a str,
    /// The line that the unit was before it had a verdict: the unit, its body and its reference.
    pub removed: Option<(&'a Unit, &'a str, String)>,
}

/// What the answer of a save that changes a note takes from it.
pub struct Saved<'a> {
    pub operation: &'static str,
    pub note: Note<'a>,
    pub after: &'a str,
    pub written: Vec<String>,
    /// What connects a note that Python asks for a relation, and whether this is the first save that says so.
    pub standing: Option<(&'a Standing, bool)>,
    pub relations: &'a Relations,
    pub token: &'a str,
}

/// One field of an answer.
type Field = (&'static str, J);

pub fn object(entries: Vec<(&str, J)>) -> J {
    J::Obj(entries.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
}

pub fn texts(items: &[String]) -> J {
    J::Arr(items.iter().map(J::str).collect())
}

/// What an answer says of the derivations that the save's own commit holds.
pub fn derived() -> J {
    let derived = DERIVED.map(|component| {
        J::obj([("component", J::str(component)), ("outcome", J::str("completed")), ("code", J::str(DONE))])
    });
    J::Arr(derived.into())
}

pub fn none() -> J {
    J::Arr(Vec::new())
}

pub fn text(value: Option<&str>) -> J {
    value.map_or(J::Null, J::str)
}

/// The name of a unit in a reference: its own, or its digest among equals.
pub fn name(unit: &Unit) -> Result<String, Refusal> {
    Ok(match &unit.anchor {
        Some(anchor) => anchor.clone(),
        None => format!("unit-{}", fingerprint(unit)?),
    })
}

/// What the save knows of the collection of Records that the page belongs to.
pub enum Route<'a> {
    Known(Option<&'a J>),
    /// A commit moved the rows that the collection was found by.
    Moved,
}

impl Route<'_> {
    /// What tells the reader of the answer that advice is missing. Python's own save has both marks.
    pub fn mark(&self) -> (&'static str, &'static str) {
        let (name, skipped) = terminal::ADVICE_SKIPPED;
        (name, if matches!(self, Route::Moved) { "records_routing_unverified" } else { skipped })
    }
}

impl Note<'_> {
    /// The registry that a later look at the note's relations starts from.
    pub fn registry(&self) -> J {
        J::obj([("vault", J::str(&self.rules.vault)), ("registry_hash", J::str(&self.rules.registry))])
    }

    /// What the answer warns of: what is wrong with the registry of the relations, and what the note itself `lacks`.
    pub fn findings(&self, lacks: Option<&Finding>) -> Vec<J> {
        ordered(&self.rules.registry_findings, lacks).map(|found| finding(found, &self.side.path)).collect()
    }

    /// The first part of `ContractResult.as_dict`, for a note whose findings are all warnings.
    pub fn contract(&self, operation: &'static str, findings: J, warnings: J) -> Result<Vec<Field>, Refusal> {
        let (mut kinds, mut named) = (BTreeMap::new(), BTreeMap::new());
        for unit in self.units {
            *kinds.entry(self.kind(unit)?).or_insert(0) += 1;
            for category in categories(unit, self.inputs, self.rules)? {
                *named.entry(category).or_insert(0) += 1;
            }
        }
        require(kinds.len() <= MAX_COUNTS && named.len() <= MAX_COUNTS, PageUnported)?;
        let counts = |counts: BTreeMap<&str, i64>| {
            J::Obj(counts.into_iter().map(|(name, count)| (name.to_owned(), J::Int(count))).collect())
        };
        let of = |form| J::Int(self.units.iter().filter(|unit| unit.form == form).count() as i64);
        Ok(vec![
            ("mode", J::str("precommit")),
            ("operation", J::str(operation)),
            ("findings", findings),
            ("errors", none()),
            ("warnings", warnings),
            ("blocking_findings", none()),
            ("should_block", J::Bool(false)),
            ("semantic_unit_count", J::Int(self.units.len() as i64)),
            ("compact_unit_count", of(Form::Compact)),
            ("rich_unit_count", of(Form::Rich)),
            ("kind_counts", counts(kinds)),
            ("category_counts", counts(named)),
        ])
    }

    pub fn kind(&self, unit: &Unit) -> Result<&str, Refusal> {
        kind(unit, self.inputs, self.rules).ok_or_else(|| back(PageUnported))
    }

    fn category<'k>(&'k self, key: &'k str) -> Result<(&'k str, Known), Refusal> {
        self.rules.category(key).ok_or_else(|| back(PageUnported))
    }

    /// The spellings of categories that no registry holds, or that name another one, for the caller to see
    /// (`semantic_contract._CATEGORY_FEEDBACK_STATUSES`).
    pub fn feedback(&self) -> Result<[Field; 2], Refusal> {
        let mut units: Vec<&Unit> = self.units.to_vec();
        units.sort_by_key(|unit| (unit.span.start, unit.form));
        let mut rows = Vec::new();
        for unit in units {
            // A unit under a heading without a category row authored none.
            if unit.form == Form::Rich && unit.metadata.get("category").is_none() {
                continue;
            }
            for (raw, key) in &unit.categories {
                let (canonical, known) = self.category(key)?;
                if matches!(known, Known::Core | Known::Extension) {
                    continue;
                }
                rows.push(J::obj([
                    ("unit_ref", J::Str(self.side.reference(Some(&name(unit)?)))),
                    ("authored", J::str(raw)),
                    ("normalized", J::str(key)),
                    ("canonical", J::str(canonical)),
                    ("status", J::str(known.name())),
                    ("replacement", J::Null),
                ]));
            }
        }
        let left_out = rows.len().saturating_sub(MAX_FEEDBACK);
        rows.truncate(MAX_FEEDBACK);
        Ok([("category_feedback", J::Arr(rows)), ("category_feedback_omitted", J::Int(left_out as i64))])
    }
}

impl Added<'_> {
    /// The command's own answer, around what every save of a note says.
    pub fn leaf(&self, semantic: J) -> Result<J, Refusal> {
        let anchor = self.unit.anchor.as_deref();
        let note = self.note.side;
        let own = note.reference(anchor);
        let mut leaf = vec![
            ("operation", J::str(self.step)),
            ("path", J::str(&note.path)),
            ("mutated", J::Bool(true)),
            ("before_hash", J::str(self.before)),
            ("after_hash", J::str(self.after)),
            ("semantic", semantic),
        ];
        if self.dates > 0 {
            leaf.push(("kind_defaulted", J::str(&self.unit.kind)));
            let said = if self.dates > 1 { "Saved with its dates." } else { "Saved with its date." };
            leaf.push(("outcome", J::str(said)));
        }
        if let Some(words) = self.replaced {
            leaf.extend([("line_replaced", J::Bool(true)), ("outcome", J::Str(quoted(words)))]);
        }
        if let Some(suffix) = &self.suffix {
            leaf.push(("suffix_read", J::obj([("tags", texts(suffix.tags)), ("context", text(suffix.context))])));
            leaf.push(("outcome", J::Str(said(suffix))));
        }
        if !self.warnings.is_empty() {
            leaf.push(("warnings", texts(self.warnings)));
        }
        leaf.extend([
            ("unit_ref", J::Str(own)),
            ("unit_id", J::Str(part_id(&reference(STORED_MEMORY, &note.id, anchor), fingerprint(self.unit)?))),
            ("unit", self.note.unit(self.unit, self.body, reference(MEMORY, &note.id, anchor))?),
        ]);
        if let Some((unit, body, name)) = &self.removed {
            leaf.extend(self.note.removed(unit, body, name)?);
        }
        Ok(object(leaf))
    }
}

impl Note<'_> {
    /// What the answer says of a unit of the older `body` that is no longer where it was. `name` ends its reference.
    pub fn removed(&self, unit: &Unit, body: &str, name: &str) -> Result<[Field; 3], Refusal> {
        let [own, stored] = [MEMORY, STORED_MEMORY].map(|scheme| reference(scheme, &self.side.id, Some(name)));
        Ok([
            ("removed_unit_ref", J::str(&own)),
            ("removed_unit_id", J::Str(part_id(&stored, fingerprint(unit)?))),
            ("removed_unit", self.unit(unit, body, own)?),
        ])
    }

    /// `semantic_units.serialize_semantic_unit` of a unit of `body`, with its reference.
    fn unit(&self, unit: &Unit, body: &str, own_ref: String) -> Result<J, Refusal> {
        let kind = self.kind(unit)?;
        let raw = unit.title.as_deref().unwrap_or(kind);
        let resolved: Vec<String> = categories(unit, self.inputs, self.rules)?.into_iter().map(str::to_owned).collect();
        let own = &unit.metadata;
        let [(raw_category, key), others @ ..] = unit.categories.as_slice() else { return Err(back(PageUnported)) };
        let mut entries = vec![
            ("form", J::str(unit.form.name())),
            ("kind", J::str(kind)),
            ("kind_raw", J::str(raw)),
            ("kind_key", J::str(&unit.kind)),
            ("category_raw", J::str(raw_category)),
            ("category_key", J::str(key)),
            ("category", J::str(&resolved[0])),
        ];
        if !others.is_empty() {
            entries.push(("categories", texts(&resolved)));
        }
        let page = self.side.reference(None);
        entries.extend([
            ("content", J::str(&unit.content)),
            ("tags", texts(&unit.tags)),
            ("context", text(unit.context.as_deref())),
            ("relations", none()),
            ("metadata", object(own.0.iter().map(|(key, value)| (key.as_str(), J::str(value))).collect())),
            ("anchor", text(unit.anchor.as_deref())),
            ("span", span(unit, body)?),
            ("source_hash", J::str(&unit.source_hash)),
            ("title", text(unit.title.as_deref())),
            ("level", unit.level.map_or(J::Null, |level| J::Int(level as i64))),
            ("line", J::Int(unit.span.line as i64)),
            ("end_line", J::Int(unit.span.end_line as i64)),
            ("body", text((unit.form == Form::Rich).then_some(unit.content.as_str()))),
            ("parent_ref", J::Str(page)),
            ("unit_ref", J::Str(own_ref)),
            ("fingerprint", J::str(fingerprint(unit)?)),
            // A unit without a name has a print for each equal one up to itself.
            ("occurrence", unit.anchor.as_ref().map_or(J::Int(unit.identity.fingerprints.len() as i64), |_| J::Null)),
        ]);
        if !unit.block_names.is_empty() {
            entries.push(("block_names", texts(&unit.block_names)));
        }
        entries.extend(GOVERNED_KEYS.map(|key| (key, text(own.get(key)))));
        Ok(object(entries))
    }
}

/// Where a unit stands in the body, in lines, columns and characters from 1, 1 and 0.
fn span(unit: &Unit, body: &str) -> Result<J, Refusal> {
    let span = &unit.span;
    let at = |chars: usize| body.char_indices().nth(chars).map_or(body.len(), |(at, _)| at);
    let written = body.get(at(span.start)..at(span.end)).ok_or_else(|| back(PageUnported))?;
    let last = written.rsplit('\n').next().unwrap_or(written);
    Ok(J::obj([
        ("start_line", J::Int(span.line as i64)),
        ("start_column", J::Int(1)),
        ("end_line", J::Int(span.end_line as i64)),
        ("end_column", J::Int(last.chars().count() as i64 + 1)),
        ("start_offset", J::Int(span.start as i64)),
        ("end_offset", J::Int(span.end as i64)),
        ("text", J::str(written)),
    ]))
}

impl Saved<'_> {
    pub fn semantic(&self, route: &Route) -> Result<J, Refusal> {
        let written = texts(&self.written);
        let mut semantic = vec![
            ("applicability", J::str(if self.standing.is_some() { "full" } else { "structural" })),
            ("operation", J::str(self.operation)),
            ("path", J::str(&self.note.side.path)),
            ("mutated", J::Bool(true)),
            ("written_paths", written.clone()),
            ("contract_result", self.contract()?),
            ("lifecycle_state", self.standing.map_or(J::Null, |(_, is_first)| {
                J::str(if is_first { "new" } else { "replace_committed" })
            })),
            ("transition_token", J::str(self.token)),
            ("index", J::obj([
                ("operation", J::str("upsert")),
                ("requested_paths", written.clone()),
                ("eligible_paths", written),
                ("paths_truncated", J::Bool(false)),
                ("components", derived()),
                ("reconcile_required", J::Bool(false)),
                ("reconcile_guidance", J::Null),
            ])),
            ("_relation_advisory_context", self.note.registry()),
            ("after_hash", J::str(self.after)),
        ];
        if let Route::Known(Some(route)) = *route {
            semantic.push(("records_routing", route.clone()));
        }
        Ok(object(semantic))
    }

    /// `semantic_writes._bounded_semantic_feedback` of a contract whose findings are all warnings.
    pub(crate) fn contract(&self) -> Result<J, Refusal> {
        let mut cut = Cut::default();
        let standing = self.standing.map(|(standing, _)| standing);
        let rules = self.note.rules;
        let findings = self.note.findings(standing.and_then(|standing| {
            let is_generic = self.relations.is_generic();
            is_generic.then_some(&rules.generic).or_else(|| standing.is_untyped().then_some(&rules.untyped))
        }));
        // The same findings stand in two lists, and Python cuts and counts each one.
        let mut reported = || J::Arr(findings.iter().take(MAX_ITEMS).map(|finding| cut.value(finding)).collect());
        let mut answer = self.note.contract(self.operation, reported(), reported())?;
        let disposition = standing.map_or(J::Null, |standing| standing.answer(self.relations, &mut cut));
        answer.extend(self.note.feedback()?);
        let bounds = J::obj([
            ("byte_budget", J::Int(MAX_ANSWER_BYTES as i64)),
            ("strings_truncated", J::Int(cut.strings)),
            ("string_bytes_omitted", J::Int(cut.bytes)),
            ("nested_items_omitted", J::Int(cut.items)),
            ("budget_items_omitted", J::Int(0)),
        ]);
        answer.extend([
            ("relation_disposition", disposition),
            ("actions", standing.map_or_else(none, Standing::actions)),
            ("omitted_counts", unlisted(findings.len())),
            ("truncation", bounds),
        ]);
        let answer = object(answer);
        require(fits(&answer), PageUnported)?;
        Ok(answer)
    }
}

/// `_replaced_outcome` of a save.
fn quoted(words: &str) -> String {
    let line = split_space(words).collect::<Vec<_>>().join(" ");
    let line = match line.char_indices().nth(QUOTED_LINE) {
        Some((end, _)) => format!("{}…", line[..end].trim_end_matches(is_space)),
        None => line,
    };
    format!("It replaces “{line}”, which stays readable.")
}

/// `_suffix_read_outcome`.
fn said(suffix: &Suffix) -> String {
    let tags = suffix.tags.iter().map(|tag| format!("#{tag}"));
    let context = suffix.context.map(|context| format!("({context})"));
    let parts = [(!suffix.tags.is_empty()).then_some("tags"), context.is_some().then_some("the context")];
    format!(
        "The text ends with {}; Evermatter read that as {} and saved the line as you wrote it.",
        tags.chain(context).collect::<Vec<_>>().join(" "),
        parts.into_iter().flatten().collect::<Vec<_>>().join(" and "),
    )
}

/// What an answer leaves out of its values.
#[derive(Default)]
pub struct Cut {
    strings: i64,
    bytes: i64,
    items: i64,
}

impl Cut {
    /// `_bounded_feedback_value`.
    pub fn value(&mut self, value: &J) -> J {
        match value {
            J::Str(text) => self.text(text),
            J::Arr(items) => {
                self.items += items.len().saturating_sub(MAX_NESTED) as i64;
                J::Arr(items.iter().take(MAX_NESTED).map(|item| self.value(item)).collect())
            }
            J::Obj(fields) => J::Obj(fields.iter().map(|(key, value)| (key.clone(), self.value(value))).collect()),
            other => other.clone(),
        }
    }

    /// `_bounded_feedback_text`.
    fn text(&mut self, text: &str) -> J {
        const ELLIPSIS: char = '\u{2026}';
        if text.len() <= MAX_STRING_BYTES {
            return J::str(text);
        }
        let ends = (0..=MAX_STRING_BYTES - ELLIPSIS.len_utf8()).rev();
        let kept = ends.into_iter().find_map(|end| text.get(..end)).unwrap_or_default();
        self.strings += 1;
        self.bytes += (text.len() - kept.len()) as i64;
        J::Str(format!("{kept}{ELLIPSIS}"))
    }
}

/// The findings on the whole of one page, as Python lists them.
fn ordered<'a>(registry: &'a [Finding], lacks: Option<&'a Finding>) -> impl Iterator<Item = &'a Finding> {
    let mut found: Vec<&Finding> = registry.iter().chain(lacks).collect();
    found.sort_by(|a, b| a.rank().cmp(&b.rank()));
    found.into_iter()
}

/// How many of so many warnings neither of the two lists shows that hold them.
fn unlisted(warnings: usize) -> J {
    let count = warnings.saturating_sub(MAX_ITEMS) as i64;
    J::obj(["findings", "warnings"].into_iter().filter(|_| count > 0).map(|list| (list, J::Int(count))))
}

/// `ContractFinding.as_dict` of a finding on the whole page.
fn finding(finding: &Finding, path: &str) -> J {
    J::obj([
        ("code", J::str(&finding.code)),
        ("severity", J::str(&finding.severity)),
        ("path", J::str(path)),
        ("span", J::Null),
        ("detail", J::str(&finding.detail)),
        ("remediation", J::str(&finding.remediation)),
        ("governed_element_identity", texts(&finding.governed_element_identity)),
        ("resolved_rule", texts(&finding.resolved_rule)),
        ("contracts", none()),
        ("provenance", none()),
    ])
}

/// Whether Python cuts nothing more from the answer: every text in it is short, and all of it together.
fn fits(answer: &J) -> bool {
    fn is_short(value: &J) -> bool {
        match value {
            J::Str(text) => text.len() <= MAX_STRING_BYTES,
            J::Arr(items) => items.iter().all(is_short),
            J::Obj(fields) => fields.iter().all(|(key, value)| key.len() <= MAX_STRING_BYTES && is_short(value)),
            _ => true,
        }
    }
    is_short(answer) && dumps(answer, DEFAULT).len() < MAX_ANSWER_BYTES
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(code: &str, relation: &str, detail: &str) -> Finding {
        Finding {
            code: code.to_owned(),
            severity: "warning".to_owned(),
            detail: detail.to_owned(),
            remediation: "Look at it.".to_owned(),
            governed_element_identity: vec!["relations".to_owned(), relation.to_owned()],
            resolved_rule: vec!["relations".to_owned(), relation.to_owned(), "registry".to_owned()],
        }
    }

    /// Catches an answer that lists what the page lacks always last, or the registry's findings as the registry does.
    #[test]
    fn the_findings_of_a_page_stand_in_one_order_wherever_they_come_from() {
        let (oak, pine) = ("vault.oak", "vault.pine");
        let registry = [found("shadowed", oak, "b"), found("ignored", pine, "a"), found("shadowed", oak, "a")];
        let lists = |lacks: &Finding| -> Vec<(String, String)> {
            ordered(&registry, Some(lacks)).map(|each| (each.code.clone(), each.detail.clone())).collect()
        };
        let named = |code: &str, detail: &str| (code.to_owned(), detail.to_owned());
        let those = [named("ignored", "a"), named("shadowed", "a"), named("shadowed", "b")];
        let (first, last) = (found("generic", "*", "c"), found("untyped", "*", "c"));
        assert_eq!(lists(&first), [&[named("generic", "c")][..], &those[..]].concat());
        assert_eq!(lists(&last), [&those[..], &[named("untyped", "c")][..]].concat());
    }

    /// Catches a quote that Python cuts at another character, or whose spaces it writes in another way.
    #[test]
    fn an_answer_quotes_the_first_characters_of_the_line_that_it_replaced() {
        let said = |line: &str| format!("It replaces “{line}”, which stays readable.");
        assert_eq!(quoted(" Two\u{a0}\tfeet \n of ebb "), said("Two feet of ebb"));
        let whole = "ö".repeat(QUOTED_LINE);
        assert_eq!(quoted(&whole), said(&whole));
        let cut = "ö".repeat(QUOTED_LINE - 1);
        assert_eq!(quoted(&format!("{cut} more")), said(&format!("{cut}…")));
    }

    /// Catches an answer that leaves warnings out and does not say so.
    #[test]
    fn an_answer_counts_the_warnings_that_it_does_not_list() {
        assert_eq!(dumps(&unlisted(MAX_ITEMS), DEFAULT), "{}");
        assert_eq!(dumps(&unlisted(MAX_ITEMS + 3), DEFAULT), r#"{"findings": 3, "warnings": 3}"#);
    }
}
