//! What a manifest declares of its collection, and the parts of an inspection that come from it alone: `contract`, the
//! diagnostics of the declaration, and the basis for a release of single fields (`field_admission.public_basis`).

use rusqlite::OptionalExtension;

use super::{Collection, Inspection};
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;
use crate::yaml::Y;

/// Declarations that can change what an inspection says in a way that this port does not read: a page on disk, or a
/// class of the collection that a policy reads.
const UNPORTED: [&str; 4] = ["capture", "templates", "governance", "sensitivity"];

/// One field's declaration, as far as an inspection reads it (`structured_collections.FieldSpec`).
pub(super) struct Spec {
    pub(super) kind: String,
    pub(super) enumerated: Vec<Y>,
    pub(super) relation: Option<String>,
    classification: Option<String>,
    offset: Option<String>,
    depends_on: Vec<J>,
    properties: Vec<(String, Spec)>,
    pub(super) items: Option<Box<Spec>>,
}

pub(super) struct Contract {
    title: String,
    pub(super) profile: String,
    schema_version: i64,
    strategy: String,
    format_version: i64,
    /// The declared fields, in their written order.
    pub(super) fields: Vec<(String, Spec)>,
    claims: Option<J>,
    /// Whether the manifest says which pages belong to it (`claims.match`).
    pub(super) claimed: bool,
    pub(super) views: Vec<(String, Y)>,
    /// The recipes that the summary view mode ignores, joined with a comma.
    ignored: String,
}

fn text(value: Option<&Y>) -> Option<String> {
    match value? {
        Y::Str(text) => Some(text.clone()),
        _ => None,
    }
}

/// A key that is absent and one that is null read alike.
pub(super) fn given(value: Option<&Y>) -> Option<&Y> {
    value.filter(|value| !matches!(value, Y::Null))
}

/// A text that can be left out. None is a value of another type.
fn optional(value: Option<&Y>) -> Option<Option<String>> {
    given(value).map_or(Some(None), |value| text(Some(value)).map(Some))
}

fn texts(value: Option<&Y>) -> Option<Vec<J>> {
    match value {
        None => Some(Vec::new()),
        Some(Y::Seq(items)) => items.iter().map(|item| text(Some(item)).map(J::Str)).collect(),
        Some(_) => None,
    }
}

impl Spec {
    /// `_parse_field_spec`. None for a declaration that this port does not read.
    fn read(raw: &Y, depth: usize) -> Option<Spec> {
        if depth > 16 || given(raw.get("references")).is_some() {
            return None;
        }
        let properties = match raw.get("properties") {
            None => Vec::new(),
            Some(Y::Map(entries)) => entries
                .iter()
                .map(|(name, child)| Some((name.clone(), Spec::read(child, depth + 1)?)))
                .collect::<Option<_>>()?,
            Some(_) => return None,
        };
        Some(Spec {
            kind: text(raw.get("type"))?,
            enumerated: match given(raw.get("enum")) {
                None => Vec::new(),
                Some(Y::Seq(items)) => items.clone(),
                Some(_) => return None,
            },
            relation: optional(raw.get("relation"))?,
            classification: optional(raw.get("classification"))?,
            offset: optional(raw.get("offset"))?,
            depends_on: texts(raw.get("depends_on"))?,
            properties,
            items: match raw.get("items") {
                None => None,
                Some(items) => Some(Box::new(Spec::read(items, depth + 1)?)),
            },
        })
    }

    /// `field_admission._spec`. The digest sorts its keys.
    fn basis(&self) -> J {
        let named = |value: &Option<String>| value.as_deref().map_or(J::Null, J::str);
        J::obj([
            ("type", J::str(self.kind.as_str())),
            ("classification", named(&self.classification)),
            ("depends_on", J::Arr(self.depends_on.clone())),
            ("offset", named(&self.offset)),
            ("properties", J::Obj(self.properties.iter().map(|(name, child)| (name.clone(), child.basis())).collect())),
            ("items", self.items.as_ref().map_or(J::Null, |items| items.basis())),
        ])
    }
}

impl Contract {
    pub(super) fn read(inspection: &Inspection, collection: &Collection) -> Result<Contract, Reason> {
        let header = inspection.header(&collection.manifest)?;
        let empty = |value: &Y| matches!(value, Y::Seq(items) if items.is_empty()) || matches!(value, Y::Map(entries) if entries.is_empty());
        if UNPORTED.iter().any(|name| given(header.get(name)).is_some_and(|value| !empty(value))) {
            return Err(Reason::CollectionShape);
        }
        Contract::of(&header, inspection, collection).ok_or(Reason::CollectionShape)
    }

    fn of(header: &Y, inspection: &Inspection, collection: &Collection) -> Option<Contract> {
        let storage = header.get("storage")?;
        let Some(Y::Map(declared)) = header.get("item_schema")?.get("fields") else { return None };
        let source = text(storage.get("source"))?;
        let beside = collection.path.rsplit_once('/').map(|(folder, _)| format!("{folder}/{source}"));
        if source != collection.source && beside.as_deref() != Some(&collection.source) {
            return None;
        }
        let number = |value: Option<&Y>| match value {
            Some(Y::Int(number)) => Some(*number),
            _ => None,
        };
        let claims = given(header.get("claims"));
        let recipes = &inspection.state.recipes;
        let ignored: Vec<&str> =
            recipes.iter().map(String::as_str).filter(|name| given(header.get(name)).is_some()).collect();
        Some(Contract {
            title: text(header.get("title"))?,
            profile: text(header.get("semantic_profile"))?,
            schema_version: number(header.get("schema_version"))?,
            strategy: text(storage.get("strategy"))?,
            format_version: number(storage.get("format_version"))?,
            fields: declared
                .iter()
                .map(|(name, raw)| Some((name.clone(), Spec::read(raw, 0)?)))
                .collect::<Option<_>>()?,
            claims: match claims {
                None => None,
                Some(claims @ Y::Map(_)) => {
                    let listed = inspection.state.claim_lists.iter().filter(|name| claims.get(name).is_some());
                    let listed = listed.map(|name| Some((name.clone(), J::Arr(texts(claims.get(name))?))));
                    Some(J::Obj(listed.collect::<Option<_>>()?))
                }
                Some(_) => return None,
            },
            claimed: claims.is_some_and(|claims| claims.get("match").is_some()),
            views: match header.get("views") {
                None => Vec::new(),
                Some(Y::Map(entries)) => entries.clone(),
                Some(_) => return None,
            },
            ignored: ignored.join(","),
        })
    }

    pub(super) fn field(&self, name: &str) -> Option<&Spec> {
        self.fields.iter().find(|(known, _)| known == name).map(|(_, spec)| spec)
    }

    /// The diagnostics of the declaration alone (`record_formats.inspection_diagnostics`).
    pub(super) fn diagnostics(&self, inspection: &Inspection) -> Result<Vec<J>, Reason> {
        if self.ignored.is_empty() {
            return Ok(Vec::new());
        }
        inspection.state.ignored.get(&self.ignored).map(|found| vec![found.shown()]).ok_or(Reason::RegistrySkew)
    }

    /// `record_governance._inspection_contract`, without what the closed contract of a plan leaves out.
    pub(super) fn shown(&self, collection: &Collection, open: bool) -> J {
        let mut shown = vec![
            ("collection_id", J::str(collection.id.as_str())),
            ("path", J::str(collection.path.as_str())),
            ("title", J::str(self.title.as_str())),
            ("semantic_profile", J::str(self.profile.as_str())),
            ("schema_version", J::Int(self.schema_version)),
            ("storage", J::obj([
                ("strategy", J::str(self.strategy.as_str())),
                ("source", J::str(collection.source.as_str())),
                ("format_version", J::Int(self.format_version)),
            ])),
        ];
        if open {
            shown.push(("plans", J::Arr(Vec::new())));
            shown.extend(self.claims.clone().map(|claims| ("claims", claims)));
        }
        shown.push(("view_mode", J::str("summary")));
        J::obj(shown)
    }

    /// `field_admission.public_basis`. An import that is bound to the collection adds its mapping to the digest.
    pub(super) fn basis(&self, inspection: &Inspection, collection: &Collection) -> Result<J, Reason> {
        if inspection.exists("SELECT 1 FROM import_jobs WHERE collection_id=?", [&collection.id])? {
            return Err(Reason::CollectionShape);
        }
        let store: String = inspection
            .conn
            .query_row("SELECT value FROM store_meta WHERE key='store_id'", [], |row| row.get(0))
            .optional()
            .map_err(|error| inspection.failed(error))?
            .ok_or(Reason::StoreError)?;
        let declared = J::Obj(self.fields.iter().map(|(name, spec)| (name.clone(), spec.basis())).collect());
        let nothing = || J::Arr(Vec::new());
        let digested = J::Arr(vec![
            J::str(store.as_str()), J::str(collection.id.as_str()), declared, nothing(), nothing(), nothing(),
        ]);
        // The bytes before the zero are a part of stored digests, so they keep the older name.
        let digest = sha256::hex_digest(format!("exomem.collection-fields.v1\0{}", digested.canonical()).as_bytes());
        Ok(J::obj([
            ("version", J::Int(1)),
            ("store_id", J::Str(store)),
            ("collection_id", J::str(collection.id.as_str())),
            ("classification_basis", J::Str(digest)),
            ("path", J::str(collection.path.as_str())),
            ("ref", J::str(collection.path.as_str())),
            ("fields", J::Arr(self.fields.iter().map(|(name, _)| J::str(name.as_str())).collect())),
            ("release", J::from_compact(&inspection.state.release).ok_or(Reason::BadFrame)?),
        ]))
    }
}
