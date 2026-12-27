//! The graph as a context shows it (`memory_context._merge_graph_contexts`). A context of one page has one graph, which
//! has already kept the bounds of the call, so joining it changes only the order of the keys.

use std::collections::BTreeMap;

use crate::connect::graph::Found;
use crate::json::J;

/// The graph, and what it tells of each page.
pub fn merged(found: Found) -> (J, BTreeMap<String, Vec<J>>) {
    let (profile, registry, families) = found.meaning.unwrap_or((J::Null, J::Null, J::Arr(Vec::new())));
    let [profiled, scoped, unregistered] = found.excluded;
    let graph = J::obj([
        ("available", J::Bool(true)),
        ("reason", J::Null),
        ("seeds", J::Arr(found.seeds)),
        ("nodes", J::Arr(found.nodes)),
        ("edges", J::Arr(found.edges)),
        ("truncation", J::Arr(once(found.truncation.into_iter().map(J::Str)))),
        ("warnings", J::Arr(once(found.warnings))),
        ("profile", profile),
        ("registry", registry),
        ("included_relation_families", families),
        ("excluded", J::obj([
            ("profile", J::Int(profiled)), ("scope_violation", J::Int(scoped)), ("unregistered", J::Int(unregistered)),
        ])),
    ]);
    (graph, found.pages)
}

/// The graph of a call that asks for units, which a context shows as `graph_context` gives it.
pub fn plain(found: Found) -> (J, BTreeMap<String, Vec<J>>) {
    let texts = |of: Vec<String>| J::Arr(of.into_iter().map(J::Str).collect());
    let mut graph = vec![
        ("available", J::Bool(true)),
        ("reason", J::Null),
        ("seeds", J::Arr(found.seeds)),
        ("nodes", J::Arr(found.nodes)),
        ("edges", J::Arr(found.edges)),
        ("truncation", texts(found.truncation)),
    ];
    let mut of_unit = vec![("unit_status", found.status), ("unit_filter_status", found.filter)];
    of_unit.retain(|(_, status)| status.is_some());
    let of_unit = of_unit.into_iter().map(|(name, status)| (name, status.map_or(J::Null, J::str)));
    let warnings = ("warnings", J::Arr(found.warnings.clone()));
    if let Some((profile, registry, families)) = found.meaning {
        let [profiled, scoped, unregistered] = found.excluded;
        graph.extend([
            ("profile", profile),
            ("registry", registry),
            ("included_relation_families", families),
            ("excluded", J::obj([
                ("profile", J::Int(profiled)), ("scope_violation", J::Int(scoped)), ("unregistered", J::Int(unregistered)),
            ])),
            warnings,
        ]);
        graph.extend(of_unit);
    } else {
        graph.extend(of_unit);
        graph.extend((!found.warnings.is_empty()).then_some(warnings));
    }
    (J::obj(graph), found.pages)
}

/// Each value where it came first.
pub fn once(values: impl IntoIterator<Item = J>) -> Vec<J> {
    let mut kept = Vec::new();
    for value in values {
        if !kept.contains(&value) {
            kept.push(value);
        }
    }
    kept
}
