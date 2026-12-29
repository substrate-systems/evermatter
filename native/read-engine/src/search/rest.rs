//! The hook sends grouped arguments through REST's `cli_ops.coerce` to `op_ask_memory`.
//! REST returns that result through the same terminal filter, without MCP's page naming.

use serde_json::Value;

use crate::protocol::Reason;

use super::links::{self, Links};
use super::{query, Asked};

pub(super) fn arguments(args: &Value, default_limit: i64) -> Result<Asked, Reason> {
    let refused = Reason::SearchRestArgsUnported;
    let args = args.as_object().ok_or(refused)?;
    // The facade has already dropped nulls and coerced values before it dispatches the call.
    let mut ranked = serde_json::Map::new();
    for (key, value) in args {
        match (key.as_str(), value) {
            ("mode", Value::String(mode)) if mode == "hybrid" => {}
            ("detail", Value::String(detail)) if detail == "compact" => {}
            // The shared reader takes a limit below one; the hook never sends it, and no REST search has shown it equal.
            ("limit", limit) if limit.as_i64().is_some_and(|limit| limit < 1) => return Err(refused),
            ("query" | "limit", _) => {
                ranked.insert(key.clone(), value.clone());
            }
            _ => return Err(refused),
        }
    }
    let asked = super::arguments(&Value::Object(ranked), default_limit).map_err(|_| refused)?;
    // The hook always sends words, and no REST search has shown the list of the newest pages equal.
    if asked.query.trim_matches(query::space).is_empty() { Err(refused) } else { Ok(asked) }
}

/// Names the page of each link in a text that the hit shows, so that the door decides its release beside the hit's: REST
/// shows a stored link as it is written. A part of a link, and a link by address, name a page that no record would.
pub(super) fn name_links(links: &mut Links, text: &str) -> Result<(), Reason> {
    if text.contains("](") || !links::whole(text) {
        return Err(Reason::SearchRestLinksUnported);
    }
    links.render(text, true).map(drop)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_hook_keeps_its_query_and_explicit_limit() {
        let asked = arguments(
            &json!({"query": "Veldrin", "mode": "hybrid", "limit": 3, "detail": "compact"}),
            15,
        )
        .unwrap();
        assert_eq!(asked.query, "Veldrin");
        assert_eq!(asked.limit, 3);
        assert!(!asked.full && !asked.never_rerank);
    }

    #[test]
    fn the_facades_omitted_limit_keeps_the_search_default() {
        let asked = arguments(&json!({"query": "Veldrin"}), 17).unwrap();
        assert_eq!(asked.limit, 17);
    }

    #[test]
    fn a_different_grouped_form_cannot_rank_as_the_hook() {
        for args in [
            json!({"query": "Veldrin", "mode": "keyword"}),
            json!({"query": "Veldrin", "mode": "vector"}),
            json!({"query": "Veldrin", "detail": "full"}),
            json!({"query": "Veldrin", "limit": 0}),
            json!({"query": "Veldrin", "limit": -2}),
            json!({"query": "Veldrin", "limit": true}),
            json!({"query": "Veldrin", "limit": "3"}),
            json!({"query": "Veldrin", "graph": false}),
            json!({"query": "Veldrin", "options": {"rerank": false}}),
            json!({"limit": 3}),
            json!({"query": " "}),
        ] {
            assert_eq!(
                arguments(&args, 15),
                Err(Reason::SearchRestArgsUnported),
                "{args}"
            );
        }
    }
}
