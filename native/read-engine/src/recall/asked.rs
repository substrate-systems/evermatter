//! What a recall is asked for.

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::protocol::Reason;
use crate::search::query::space;

/// `recall_context`'s arguments, under the names that the worker gives them (`commands.op_activate_context`).
const ARGUMENTS: [&str; 17] = [
    "turn", "max_chars", "purpose", "continuity", "anchor", "client", "session", "workspace", "conversation", "trigger",
    "initiator", "native_skills", "response_detail", "pending_write_refs", "repository", "repositories",
    "include_timings",
];

/// The arguments that change the whole packet, and that no version of the engine follows yet.
const WHOLE: [&str; 4] = ["purpose", "anchor", "pending_write_refs", "include_timings"];

/// The characters that a packet may take: `read_engine_recall_state._room`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    least: i64,
    most: i64,
    default: i64,
    /// What the packet's next action always holds back.
    pub next_action: i64,
}

/// Where a recall is served: `read_engine_recall_state._host`.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code, reason = "the parts that are not ported yet read it")]
pub struct Host {
    /// Whether a model judges a task's methods or its interpretation there.
    pub judged: bool,
    /// How the caller's surface spells a call (`capabilities.current_tool_shape`). The frame's own texts have it.
    pub shape: String,
}

/// One request's arguments.
#[derive(Debug)]
pub struct Asked {
    pub turn: String,
    /// The characters that the packet may take (`working_set.clamp_budget`).
    pub limit: i64,
    #[allow(dead_code, reason = "the parts that are not ported yet read it")]
    pub host: Host,
    given: Map<String, Value>,
}

impl Asked {
    pub fn parse(args: &Value, bounds: &Bounds, host: &Host) -> Result<Asked, Reason> {
        let mut given = args.as_object().ok_or(Reason::ArgsUnported)?.clone();
        given.retain(|name, value| !value.is_null() && !(name == "include_timings" && *value == Value::Bool(false)));
        if given.keys().any(|name| !ARGUMENTS.contains(&name.as_str())) {
            return Err(Reason::ArgsUnported);
        }
        let turn = match given.remove("turn") {
            // A recall without a turn is a hook's session fetch.
            Some(Value::String(turn)) if !turn.trim_matches(space).is_empty() => turn,
            _ => return Err(Reason::ArgsUnported),
        };
        let limit = match given.remove("max_chars") {
            None => bounds.default,
            Some(value) => value.as_i64().ok_or(Reason::ArgsUnported)?.min(bounds.most).max(bounds.least),
        };
        let asked = Asked { turn, limit, host: host.clone(), given };
        asked.refuse(&WHOLE)?;
        if asked.given("trigger").is_some_and(|trigger| trigger != "user_turn") {
            return Err(Reason::ArgsUnported);
        }
        Ok(asked)
    }

    /// An argument that the caller gave.
    pub fn given(&self, name: &str) -> Option<&Value> {
        self.given.get(name)
    }

    /// Refuse the arguments that a part of the packet does not follow.
    pub fn refuse(&self, names: &[&str]) -> Result<(), Reason> {
        if names.iter().any(|name| self.given(name).is_some()) {
            return Err(Reason::ArgsUnported);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// Catches a recall that answers without what its caller asked for, or in another room than Python's.
    #[test]
    fn an_argument_is_followed_or_refused() {
        let bounds = Bounds { least: 500, most: 8000, default: 6000, next_action: 240 };
        let host = Host { judged: false, shape: "grouped".to_owned() };
        let parse = |args: Value| Asked::parse(&args, &bounds, &host);
        let limit = |chars: Value| parse(json!({"turn": "t", "max_chars": chars})).unwrap().limit;
        assert_eq!([limit(Value::Null), limit(json!(1)), limit(json!(9999)), limit(json!(700))], [6000, 500, 8000, 700]);
        for refused in [
            json!({}),
            json!({"turn": " "}),
            json!({"turn": "t", "anchor": "x"}),
            json!({"turn": "t", "trigger": "task_refresh"}),
            json!({"turn": "t", "later": 1}),
            json!({"turn": "t", "max_chars": "700"}),
        ] {
            assert_eq!(parse(refused.clone()).unwrap_err(), Reason::ArgsUnported, "{refused}");
        }
        let asked = parse(json!({"turn": "t", "trigger": "user_turn", "purpose": null, "session": "s"})).unwrap();
        assert_eq!(asked.refuse(&["conversation"]), Ok(()));
        assert_eq!(asked.refuse(&["conversation", "session"]), Err(Reason::ArgsUnported));
    }
}
