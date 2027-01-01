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

/// The arguments that Python takes without a null. Under any other of these names, a null is an argument not given.
const FILLED: [&str; 4] = ["turn", "trigger", "response_detail", "include_timings"];

/// The arguments that change the whole packet, and that no version of the engine follows yet. A recall with a purpose
/// withholds every collection (`collection_store.preview`).
///
/// `anchor` is not one of them: it keeps a recall on one subject in the anchors packet alone. The maps packet, the only
/// one that is built here, reads nothing of it (`commands._op_activate_context_body`).
const WHOLE: [&str; 3] = ["pending_write_refs", "include_timings", "purpose"];

/// The characters that a packet may take: `read_engine_recall_state._room`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    least: i64,
    most: i64,
    default: i64,
    choice: Choice,
    /// What the packet's next action always holds back.
    pub next_action: i64,
}

/// The characters that the map, the slice and the leads are chosen for (`working_set.choice_size`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Choice {
    /// At most this, where the caller names a size.
    named: i64,
    unnamed: i64,
}

/// Where a recall is served: `read_engine_recall_state._host`.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Host {
    /// Whether a model judges a task's methods or its interpretation there.
    pub judged: bool,
}

/// What the caller's continuity token says that it holds, so that nothing is served to it twice:
/// `read_engine_recall_state._token`. A generation names the served block that has it.
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Token {
    /// How the recall reads the token (`working_set_runtime.maps_continuity_state`).
    pub state: String,
    pub map: Option<String>,
    pub stance: Option<String>,
    pub skills: Option<String>,
    /// By their domains.
    pub profiles: Vec<(String, String)>,
    pub registers: Vec<(String, String)>,
    /// Whether it names methods, which Python checks again at each recall.
    methods: bool,
}

impl Token {
    /// The generation that the caller holds of a domain's block.
    pub fn of<'t>(held: &'t [(String, String)], domain: &str) -> Option<&'t String> {
        held.iter().find(|(known, _)| known == domain).map(|(_, generation)| generation)
    }
}

/// One request's arguments.
#[derive(Debug)]
pub struct Asked {
    /// Empty in a hook's session fetch, which gets the blocks that hold for the whole conversation.
    pub turn: String,
    /// The characters that the packet may take (`working_set.clamp_budget`).
    pub limit: i64,
    /// The characters that the map, the slice and the leads are chosen for. Never more than `limit`.
    pub choice: i64,
    /// Whether the agent asks for a new subject in the same turn, which the focus names (`trigger=task_refresh`).
    pub refresh: bool,
    pub host: Host,
    pub token: Token,
    given: Map<String, Value>,
}

impl Asked {
    pub fn parse(args: &Value, bounds: &Bounds, host: &Host, token: &Token) -> Result<Asked, Reason> {
        let mut given = args.as_object().ok_or(Reason::ArgsUnported)?.clone();
        let known = |name: &str, value: &Value| {
            ARGUMENTS.contains(&name) && !(value.is_null() && FILLED.contains(&name))
        };
        if !given.iter().all(|(name, value)| known(name, value)) {
            return Err(Reason::ArgsUnported);
        }
        given.retain(|name, value| !value.is_null() && !(name == "include_timings" && *value == Value::Bool(false)));
        let Some(Value::String(mut turn)) = given.remove("turn") else { return Err(Reason::ArgsUnported) };
        if turn.trim_matches(space).is_empty() {
            turn.clear();
        }
        let (limit, choice) = match given.remove("max_chars") {
            None => (bounds.default, bounds.choice.unnamed),
            Some(value) => {
                let limit = value.as_i64().ok_or(Reason::ArgsUnported)?.min(bounds.most).max(bounds.least);
                (limit, limit.min(bounds.choice.named))
            }
        };
        let refresh = match given.get("trigger").map(Value::as_str) {
            None | Some(Some("user_turn")) => false,
            Some(Some("task_refresh")) => true,
            _ => return Err(Reason::ArgsUnported),
        };
        // What a refresh or a conversation asks for beside an empty turn is not read yet.
        if turn.is_empty() && (refresh || given.contains_key("conversation")) {
            return Err(Reason::ArgsUnported);
        }
        // A value that is no text: Python's surface refuses it before the recall.
        let no_text = |name: &str| given.get(name).is_some_and(|value| !value.is_string());
        if token.methods || no_text("continuity") || no_text("anchor") {
            return Err(Reason::ArgsUnported);
        }
        let asked = Asked { turn, limit, choice, refresh, host: host.clone(), token: token.clone(), given };
        asked.refuse(&WHOLE)?;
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
        let bounds = Bounds { least: 500, most: 8000, default: 6000, choice: Choice { named: 5000, unnamed: 4000 }, next_action: 240 };
        let host = Host { judged: false };
        let token = Token::default();
        let parse = |args: Value| Asked::parse(&args, &bounds, &host, &token);
        let limit = |chars: Value| parse(json!({"turn": "t", "max_chars": chars})).unwrap().limit;
        assert_eq!([limit(json!(1)), limit(json!(9999)), limit(json!(700))], [500, 8000, 700]);
        let choice = |args: Value| parse(args).unwrap().choice;
        assert_eq!(choice(json!({"turn": "t"})), 4000);
        assert_eq!([700, 6000].map(|chars| choice(json!({"turn": "t", "max_chars": chars}))), [700, 5000]);
        assert_eq!(parse(json!({"turn": "t", "session": null, "purpose": null})).unwrap().limit, 6000);
        assert_eq!(parse(json!({"turn": "t", "max_chars": null})).unwrap().limit, 6000);
        for refused in [
            json!({}),
            json!({"turn": " ", "trigger": "task_refresh"}),
            json!({"turn": "", "conversation": {"focus": "x"}}),
            json!({"turn": "t", "continuity": 1}),
            json!({"turn": "t", "anchor": 1}),
            json!({"turn": "t", "purpose": "planning"}),
            json!({"turn": "t", "trigger": "later"}),
            json!({"turn": "t", "later": 1}),
            json!({"turn": "t", "max_chars": "700"}),
            json!({"turn": "t", "trigger": null}),
            json!({"turn": "t", "later": null}),
        ] {
            assert_eq!(parse(refused.clone()).unwrap_err(), Reason::ArgsUnported, "{refused}");
        }
        assert!(parse(json!({"turn": "t", "trigger": "task_refresh"})).unwrap().refresh);
        assert!(parse(json!({"turn": "t", "anchor": "a subject that nothing knows"})).is_ok());
        assert_eq!(parse(json!({"turn": " \n"})).unwrap().turn, "");
        let methods = Token { methods: true, ..Token::default() };
        assert_eq!(Asked::parse(&json!({"turn": "t"}), &bounds, &host, &methods).unwrap_err(), Reason::ArgsUnported);
        let asked = parse(json!({"turn": "t", "trigger": "user_turn", "session": "s"})).unwrap();
        assert_eq!(asked.refuse(&["conversation"]), Ok(()));
        assert_eq!(asked.refuse(&["conversation", "session"]), Err(Reason::ArgsUnported));
    }
}
