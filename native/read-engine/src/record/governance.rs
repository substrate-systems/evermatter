//! Who may read a row, as the row itself and its collection say (`collection_store.governance`).

use super::links::Rules;
use super::Target;
use crate::fold::Unicode;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, Governance};
use crate::records::{from_value, Kind, Spec};
use crate::save::Refusal;

/// The fields of a row that also say who may read it.
const TAGS: &str = "tags";
const CLASSES: &str = "classes";
const SENSITIVITY: &str = "sensitivity";
const PROJECTS: &str = "projects";
/// The stamp of a file's view, which no row of the store may have, under its present name and the one that comes.
const VIEW: [&str; 2] = ["exomem_view", "evermatter_view"];

fn is_list_of_text(spec: &Spec) -> bool {
    spec.kind == Kind::Array && spec.items.as_deref().is_some_and(|spec| spec.kind == Kind::String)
}

/// `registry.token`: how a class is compared and kept.
fn token(text: &str) -> Option<String> {
    let words = text.split(|letter: char| !letter.is_ascii_alphanumeric()).filter(|word| !word.is_empty());
    text.is_ascii().then(|| words.collect::<Vec<_>>().join("-").to_ascii_lowercase())
}

/// The classes that a row names itself, or none where the field is no such list or names what Python alone reads.
fn own(value: Option<&J>) -> Option<Vec<String>> {
    match value {
        None | Some(J::Null) => Some(Vec::new()),
        Some(J::Arr(items)) => {
            items.iter().map(|item| if let J::Str(text) = item { token(text) } else { None }).collect()
        }
        Some(_) => None,
    }
}

/// `governance.require_registered`: each class of its own that a row names is one that the registry gives out, or one
/// that the row had, as the registry spells it. Python says who may take one away.
pub fn require_registered(
    rules: &Rules, name: &str, spec: &Spec, value: Option<&J>, before: Option<&J>,
) -> Result<(), Refusal> {
    require(!VIEW.contains(&name), CollectionShape)?;
    // A column of that name with another type is an ordinary one (`governance._own_classes`).
    if name != SENSITIVITY || !is_list_of_text(spec) {
        return Ok(());
    }
    let (Some(now), Some(held)) = (own(value), own(before)) else { return Err(back(CollectionShape)) };
    let is_known = |class: &String| {
        rules.classes.contains(class) || (held.contains(class) && rules.kept_classes.contains(class))
    };
    require(now.iter().all(is_known) && held.iter().all(|class| now.contains(class)), CollectionShape)?;
    require(is_spelled(value, &now), CollectionShape)
}

/// Whether a list names each of its classes once and as the registry spells it. Python stores it in that form, so a row
/// that says it otherwise goes to Python.
fn is_spelled(value: Option<&J>, classes: &[String]) -> bool {
    let Some(J::Arr(items)) = value else { return true };
    let says = |(at, item): (usize, &J)| {
        matches!(item, J::Str(text) if classes.get(at) == Some(text)) && !classes[..at].contains(&classes[at])
    };
    items.iter().enumerate().all(says)
}

/// The classes of a row, and whether it names any itself: a field of that name counts only as a list of texts.
fn classes(fields: &[(String, Spec)], values: &[(String, J)], floor: &J) -> Result<(Vec<String>, bool), Refusal> {
    let is_field = fields.iter().any(|(name, spec)| name == SENSITIVITY && is_list_of_text(spec));
    let value = values.iter().find(|(name, _)| is_field && name == SENSITIVITY).map(|(_, value)| value);
    let own = own(value).ok_or_else(|| back(CollectionShape))?;
    let is_own = !own.is_empty();
    let mut classes = own;
    // The manifest's text holds its classes as the registry spells them.
    if let Some(J::Arr(floor)) = floor.get(SENSITIVITY) {
        classes.extend(floor.iter().filter_map(|class| if let J::Str(class) = class { Some(class.clone()) } else { None }));
    }
    classes.sort_unstable();
    classes.dedup();
    Ok((classes, is_own))
}

/// `writer._with_sensitivity`: what the reply says of the classes of a new row.
pub fn report(rules: &Rules, target: &Target, values: &[(String, J)]) -> Result<Option<(String, J)>, Refusal> {
    let floor = J::from_canonical(&target.governance).ok_or_else(|| back(CollectionShape))?;
    let (classes, is_own) = classes(&target.found.fields, values, &floor)?;
    if classes.is_empty() {
        return Ok(None);
    }
    let said = |(name, value): &(String, _)| Some((name.clone(), from_value(value)?));
    let disclosure = rules.disclosure.as_ref().and_then(|parts| parts.iter().map(said).collect::<Option<Vec<_>>>());
    let disclosure = J::Obj(disclosure.ok_or_else(|| back(Governance))?);
    let classes = J::Arr(classes.into_iter().map(J::Str).collect());
    // `sensitivity_classes.BASIS_DECLARED` and `BASIS_COLLECTION_FLOOR`.
    let basis = J::str(if is_own { "declared" } else { "collection-floor" });
    Ok(Some((SENSITIVITY.to_owned(), J::obj([("classes", classes), ("basis", basis), ("disclosure", disclosure)]))))
}

/// `governance.row_metadata`: the text beside a row, from its own tags and classes and what `floor`, the text beside the
/// manifest, gives every row. `values` hold no field that the schema lacks.
pub fn row_metadata(
    unicode: Unicode, fields: &[(String, Spec)], values: &[(String, J)], floor: &str,
) -> Result<String, Refusal> {
    let floor = J::from_canonical(floor).ok_or_else(|| back(CollectionShape))?;
    let value = |name: &str| values.iter().find(|(field, _)| field == name).map(|(_, value)| value);
    let tags = match value(TAGS) {
        Some(J::Arr(tags)) => lowered(unicode, tags)?,
        // Tags in one text count for nothing (`ParsedPage.tags`).
        _ => Vec::new(),
    };
    let classes = match value(CLASSES) {
        None | Some(J::Null) => Vec::new(),
        Some(J::Arr(classes)) => lowered(unicode, classes)?,
        Some(_) => return Err(back(CollectionShape)),
    };
    let list = |texts: Vec<String>| J::Arr(texts.into_iter().map(J::Str).collect());
    let projects = floor.get(PROJECTS).cloned().ok_or_else(|| back(CollectionShape))?;
    let mut metadata = vec![(CLASSES, list(classes)), (PROJECTS, projects), (TAGS, list(tags))];
    let (named, _) = self::classes(fields, values, &floor)?;
    if !named.is_empty() {
        metadata.push((SENSITIVITY, list(named)));
    }
    Ok(J::obj(metadata).canonical())
}

/// The distinct texts in lower case, by code point.
fn lowered(unicode: Unicode, texts: &[J]) -> Result<Vec<String>, Refusal> {
    let lower = |text: &J| match text {
        J::Str(text) if text.is_ascii() => Some(text.to_ascii_lowercase()),
        J::Str(text) => {
            let is_known = !unicode.is_sigma_unsettled(text) && !text.contains(|letter| unicode.predates(letter));
            is_known.then(|| text.to_lowercase())
        }
        // Python spells a value of another type in its own way.
        _ => None,
    };
    let mut texts = texts.iter().map(lower).collect::<Option<Vec<_>>>().ok_or_else(|| back(ArgsUnported))?;
    texts.sort_unstable();
    texts.dedup();
    Ok(texts)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_text_beside_a_row_has_no_empty_class_and_its_tags_once() {
        let unicode = Unicode::named("16.0.0").unwrap();
        let list = |texts: &[&str]| J::Arr(texts.iter().map(|text| J::str(*text)).collect());
        let values = [("tags".to_owned(), list(&["\u{c9}t\u{e9}", "Quay", "QUAY", "z", "\u{1f6a2}", "\u{ffe6}"]))];
        let floor = "{\"classes\":[\"x\"],\"projects\":[\"Piers\"],\"tags\":[\"y\"]}";
        assert_eq!(
            row_metadata(unicode, &[], &values, floor).ok().unwrap(),
            "{\"classes\":[],\"projects\":[\"Piers\"],\"tags\":[\"quay\",\"z\",\"\u{e9}t\u{e9}\",\"\u{ffe6}\",\"\u{1f6a2}\"]}"
        );
        let floor = "{\"classes\":[],\"projects\":[],\"sensitivity\":[\"a\",\"b\"],\"tags\":[]}";
        assert_eq!(row_metadata(unicode, &[], &[], floor).ok().unwrap(), floor);
    }

    #[test]
    fn a_class_has_the_spelling_of_the_registry() {
        for (text, spelled) in [("Tax ID", "tax-id"), (" TAX__id! ", "tax-id"), ("9 a", "9-a"), ("--", "")] {
            assert_eq!(token(text).as_deref(), Some(spelled), "{text}");
        }
        assert_eq!(token("\u{e9}"), None);
    }
}
