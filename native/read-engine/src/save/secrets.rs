//! What Python takes out of a text before it saves it (`capture_redaction.redact`). The engine only sees that a text
//! may hold such a thing, and gives the call back.
//!
//! The state carries Python's own list. A form whose regex is in `SHAPES` word for word is matched as that regex
//! matches. Any other form, also one that Python gains later, is taken to be in every text that holds its words.

use serde::Deserialize;

use crate::derive::unicode::{is_alnum, is_space, lower};

/// The fewest digits of a card number.
const CARD_DIGITS: usize = 14;

/// Python's forms of a labelled credential (`scrubber.CREDENTIAL_PATTERNS`).
#[derive(Default, Deserialize)]
#[serde(from = "Vec<(Vec<String>, Vec<String>, String)>")]
pub struct Secrets(Vec<Form>);

struct Form {
    /// The words of which a text with this credential holds one, in lower case.
    words: Vec<String>,
    /// Further ones of which it also holds one, unless there are none.
    also: Vec<String>,
    shape: Option<&'static [Part]>,
}

impl From<Vec<(Vec<String>, Vec<String>, String)>> for Secrets {
    fn from(forms: Vec<(Vec<String>, Vec<String>, String)>) -> Secrets {
        let shape = |regex: &str| SHAPES.iter().find(|(known, _)| *known == regex).map(|(_, shape)| *shape);
        let forms = forms.into_iter();
        Secrets(forms.map(|(words, also, regex)| Form { words, also, shape: shape(&regex) }).collect())
    }
}

impl Secrets {
    /// Whether `text` may hold a card number or a labelled credential.
    pub fn may_be_in(&self, text: &str) -> bool {
        let lowered = lower(text);
        let holds = |words: &[String]| words.iter().any(|word| lowered.contains(word.as_str()));
        let mut named = self.0.iter().filter(|form| holds(&form.words) && (form.also.is_empty() || holds(&form.also)));
        is_long_number(text) || named.any(|form| form.shape.is_none_or(|shape| is_in(shape, text)))
    }
}

/// Whether the text has a run of digits as long as a card number, also one in groups.
fn is_long_number(text: &str) -> bool {
    let is_part = |c: char| c.is_numeric() || matches!(c, ' ' | '\u{a0}' | '\u{202f}' | '.' | '-');
    text.split(|c: char| !is_part(c)).any(|run| run.chars().filter(|c| c.is_numeric()).count() >= CARD_DIGITS)
}

/// One part of a regex, which matches from one place in a text.
enum Part {
    /// `\b`.
    Edge,
    /// One of these texts.
    One(&'static [&'static str]),
    /// One of these texts, given in lower case, under `(?i)`.
    AnyCase(&'static [&'static str]),
    /// At least and at most so many characters of a class.
    Run(fn(char) -> bool, usize, usize),
    /// One of these rows of parts.
    Either(&'static [&'static [Part]]),
    /// What follows starts with these parts. They take nothing.
    Ahead(&'static [Part]),
    /// The next character is none of a class.
    NotNext(fn(char) -> bool),
    /// The character before is none of a class.
    NotAfter(fn(char) -> bool),
}

use Part::{Ahead, AnyCase, Edge, Either, NotAfter, NotNext, One, Run};

const MANY: usize = usize::MAX;

/// What calls a value a key (`scrubber._KEY_LABEL`).
const KEY_LABEL: Part = Either(&[
    &[
        AnyCase(&[
            "access",
            "account",
            "api",
            "app",
            "auth",
            "client",
            "consumer",
            "encryption",
            "master",
            "private",
            "refresh",
            "secret",
            "secretaccess",
            "secret access",
            "secret_access",
            "secret-access",
            "service",
            "session",
            "sharedaccess",
            "shared access",
            "shared_access",
            "shared-access",
            "signing",
        ]),
        Run(|c| matches!(c, ' ' | '_' | '-'), 0, 1),
        AnyCase(&["key", "token", "secret", "password"]),
    ],
    &[AnyCase(&["secret", "password", "passwd", "token"])],
]);

/// What such a label calls a key (`scrubber._KEY_VALUE`): a run that has a letter beside a digit.
const KEY_VALUE: Part = Either(&[&[
    Run(is_quote, 0, 3),
    NotNext(|c| matches!(c, '~' | '.' | '/')),
    Ahead(&[Run(is_value, 0, MANY), Either(&[&[LETTER, DIGIT], &[DIGIT, LETTER]])]),
    Run(is_value, 16, MANY),
]]);

const LETTER: Part = Run(|c| any_case(c).is_ascii_lowercase(), 1, 1);
const DIGIT: Part = Run(|c| c.is_ascii_digit(), 1, 1);

/// The regexes that the engine matches itself, each with its parts. A part at the end that may match nothing is left
/// out, because it cannot decide whether the regex matches.
const SHAPES: [(&str, &[Part]); 21] = [
    (
        r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b",
        &[Edge, One(&["AKIA", "ASIA", "ABIA", "ACCA"]), Run(is_capital_or_digit, 16, 16), Edge],
    ),
    (
        r"\baws_secret_access_key\s*[=:]\s*\S+",
        &[
            Edge,
            One(&["aws_secret_access_key"]),
            Run(is_space, 0, MANY),
            Run(is_assignment, 1, 1),
            Run(is_space, 0, MANY),
            Run(|c| !is_space(c), 1, MANY),
        ],
    ),
    (
        r"\bgh[pousr]_[A-Za-z0-9]{36,}\b",
        &[Edge, One(&["ghp_", "gho_", "ghu_", "ghs_", "ghr_"]), Run(|c| c.is_ascii_alphanumeric(), 36, MANY), Edge],
    ),
    (
        r"\bgithub_pat_[A-Za-z0-9_]{60,}\b",
        &[Edge, One(&["github_pat_"]), Run(|c| c.is_ascii_alphanumeric() || c == '_', 60, MANY), Edge],
    ),
    (
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
        &[
            Edge,
            One(&["eyJ"]),
            Run(is_url_safe, 8, MANY),
            One(&["."]),
            Run(is_url_safe, 8, MANY),
            One(&["."]),
            Run(is_url_safe, 8, MANY),
            Edge,
        ],
    ),
    (
        r"(?i:(?:\bbearer\s+[A-Za-z0-9._~+/-]{16,}={0,2}))",
        &[Edge, AnyCase(&["bearer"]), Run(is_space, 1, MANY), Run(is_value, 16, MANY)],
    ),
    (
        r#"(?i:(?:\b(?:api[_-]?key|secret|password|passwd|token)\s*[=:]\s*[\"']?[A-Za-z0-9._~+/-]{16,}[\"']?))"#,
        &[
            Edge,
            AnyCase(&["apikey", "api_key", "api-key", "secret", "password", "passwd", "token"]),
            Run(is_space, 0, MANY),
            Run(is_assignment, 1, 1),
            Run(is_space, 0, MANY),
            Run(|c| matches!(c, '"' | '\''), 0, 1),
            Run(is_value, 16, MANY),
        ],
    ),
    (r"\bsk-[A-Za-z0-9-]{20,}\b", &[Edge, One(&["sk-"]), Run(is_alnum_or_hyphen, 20, MANY), Edge]),
    (
        r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b",
        &[Edge, One(&["xoxa-", "xoxb-", "xoxp-", "xoxo-", "xoxs-", "xoxr-"]), Run(is_alnum_or_hyphen, 10, MANY), Edge],
    ),
    (r"\bAIza[0-9A-Za-z_-]{35}\b", &[Edge, One(&["AIza"]), Run(is_url_safe, 35, 35), Edge]),
    (
        r#"(?i:(?:(?<![A-Za-z0-9])(?:(?:access|account|api|app|auth|client|consumer|encryption|master|private|refresh|secret|secret[ _-]?access|service|session|shared[ _-]?access|signing)[ _-]?(?:key|token|secret|password)|secret|password|passwd|token)[\"'`*]{0,3}\s*[=:|][\"'`*]{0,3}\s*[\"'`*]{0,3}(?![~./])(?=[A-Za-z0-9._~+/-]*(?:[A-Za-z][0-9]|[0-9][A-Za-z]))[A-Za-z0-9._~+/-]{16,}={0,2}(?![A-Za-z0-9._~+/-])(?:\s?[=:]\s?[\"']?[A-Za-z0-9._~+/-]{16,}={0,2}(?![A-Za-z0-9._~+/-]))*[\"'`*]{0,3}))"#,
        &[
            NotAfter(|c| any_case(c).is_ascii_alphanumeric()),
            KEY_LABEL,
            Run(is_quote, 0, 3),
            Run(is_space, 0, MANY),
            Run(|c| is_assignment(c) || c == '|', 1, 1),
            Run(is_quote, 0, 3),
            Run(is_space, 0, MANY),
            KEY_VALUE,
        ],
    ),
    (
        r#"(?i:(?:(?<![A-Za-z0-9])(?:(?:access|account|api|app|auth|client|consumer|encryption|master|private|refresh|secret|secret[ _-]?access|service|session|shared[ _-]?access|signing)[ _-]?(?:key|token|secret|password)|secret|password|passwd|token) is:? [\"'`*]{0,3}(?![~./])(?=[A-Za-z0-9._~+/-]*(?:[A-Za-z][0-9]|[0-9][A-Za-z]))[A-Za-z0-9._~+/-]{16,}={0,2}(?![A-Za-z0-9._~+/-])(?:\s?[=:]\s?[\"']?[A-Za-z0-9._~+/-]{16,}={0,2}(?![A-Za-z0-9._~+/-]))*[\"'`*]{0,3}))"#,
        &[NotAfter(|c| any_case(c).is_ascii_alphanumeric()), KEY_LABEL, AnyCase(&[" is ", " is: "]), KEY_VALUE],
    ),
    (
        r"\b(?:(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b|whsec_[A-Za-z0-9+/]{16,}={0,2})",
        &[
            Edge,
            Either(&[
                &[
                    One(&["sk_live_", "sk_test_", "rk_live_", "rk_test_"]),
                    Run(|c| c.is_ascii_alphanumeric(), 16, MANY),
                    Edge,
                ],
                &[One(&["whsec_"]), Run(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '/'), 16, MANY)],
            ]),
        ],
    ),
    (
        r"\bgl(?:pat|dt|rt|cbt|ptt|ft|soat|agent|oas|ffct|imt)-[A-Za-z0-9_-]{20,}",
        &[
            Edge,
            One(&[
                "glpat-", "gldt-", "glrt-", "glcbt-", "glptt-", "glft-", "glsoat-", "glagent-", "gloas-", "glffct-",
                "glimt-",
            ]),
            Run(is_url_safe, 20, MANY),
        ],
    ),
    (
        r"\b(?:npm_[A-Za-z0-9]{36}\b|pypi-AgE[A-Za-z0-9_-]{47,}|dckr_pat_[A-Za-z0-9_-]{20,})",
        &[
            Edge,
            Either(&[
                &[One(&["npm_"]), Run(|c| c.is_ascii_alphanumeric(), 36, 36), Edge],
                &[One(&["pypi-AgE"]), Run(is_url_safe, 47, MANY)],
                &[One(&["dckr_pat_"]), Run(is_url_safe, 20, MANY)],
            ]),
        ],
    ),
    (
        r"\b(?:hf_[A-Za-z0-9]{30,}\b|gsk_[A-Za-z0-9]{40,}\b|xai-[A-Za-z0-9]{40,}\b|r8_[A-Za-z0-9]{36,}\b)",
        &[
            Edge,
            Either(&[
                &[One(&["hf_"]), Run(|c| c.is_ascii_alphanumeric(), 30, MANY), Edge],
                &[One(&["gsk_", "xai-"]), Run(|c| c.is_ascii_alphanumeric(), 40, MANY), Edge],
                &[One(&["r8_"]), Run(|c| c.is_ascii_alphanumeric(), 36, MANY), Edge],
            ]),
        ],
    ),
    (
        r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{32,}",
        &[Edge, One(&["SG."]), Run(is_url_safe, 16, MANY), One(&["."]), Run(is_url_safe, 32, MANY)],
    ),
    (
        r"\b(?:do[opr]_v1_[a-f0-9]{64}|shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}|dapi[a-f0-9]{32})\b",
        &[
            Edge,
            Either(&[
                &[One(&["doo_v1_", "dop_v1_", "dor_v1_"]), Run(is_low_hex, 64, 64)],
                &[One(&["shpat_", "shpca_", "shppa_", "shpss_"]), Run(|c| c.is_ascii_hexdigit(), 32, 32)],
                &[One(&["dapi"]), Run(is_low_hex, 32, 32)],
            ]),
            Edge,
        ],
    ),
    (
        r"\b(?:lin_api_[A-Za-z0-9]{32,}\b|ntn_[A-Za-z0-9]{40,}\b|PMAK-[a-f0-9]{24}-[a-f0-9]{34}\b)",
        &[
            Edge,
            Either(&[
                &[One(&["lin_api_"]), Run(|c| c.is_ascii_alphanumeric(), 32, MANY), Edge],
                &[One(&["ntn_"]), Run(|c| c.is_ascii_alphanumeric(), 40, MANY), Edge],
                &[One(&["PMAK-"]), Run(is_low_hex, 24, 24), One(&["-"]), Run(is_low_hex, 34, 34), Edge],
            ]),
        ],
    ),
    (
        r"(?<![0-9])[0-9]{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])",
        &[
            NotAfter(|c| c.is_ascii_digit()),
            Run(|c| c.is_ascii_digit(), 8, 10),
            One(&[":AA"]),
            Run(is_url_safe, 33, 33),
            NotNext(is_url_safe),
        ],
    ),
    (
        r"\bsk-(?=[A-Za-z0-9_-]{0,200}[0-9])[A-Za-z0-9_-]{20,}",
        &[Edge, One(&["sk-"]), Ahead(&[Run(is_url_safe, 0, 200), DIGIT]), Run(is_url_safe, 20, MANY)],
    ),
];

fn is_capital_or_digit(c: char) -> bool {
    c.is_ascii_uppercase() || c.is_ascii_digit()
}

fn is_low_hex(c: char) -> bool {
    matches!(c, '0'..='9' | 'a'..='f')
}

fn is_quote(c: char) -> bool {
    matches!(c, '"' | '\'' | '`' | '*')
}

fn is_assignment(c: char) -> bool {
    matches!(c, '=' | ':')
}

fn is_alnum_or_hyphen(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '-'
}

fn is_url_safe(c: char) -> bool {
    is_alnum_or_hyphen(c) || c == '_'
}

/// `[A-Za-z0-9._~+/-]` under `(?i)`.
fn is_value(c: char) -> bool {
    let c = any_case(c);
    is_url_safe(c) || matches!(c, '.' | '~' | '+' | '/')
}

/// The lower case of an ASCII letter, also for the other letters that `re` takes for it under `(?i)`.
fn any_case(c: char) -> char {
    match c {
        '\u{130}' | '\u{131}' => 'i',
        '\u{17f}' => 's',
        '\u{212a}' => 'k',
        _ => c.to_ascii_lowercase(),
    }
}

fn is_in(shape: &[Part], text: &str) -> bool {
    let text: Vec<char> = text.chars().collect();
    (0..text.len()).any(|at| matches(shape, &text, at, &|_| true))
}

/// Whether the parts match one after the other from `at`, and `then` holds where they end.
fn matches(shape: &[Part], text: &[char], at: usize, then: &dyn Fn(usize) -> bool) -> bool {
    let Some((part, rest)) = shape.split_first() else {
        return then(at);
    };
    let on = |at: usize| matches(rest, text, at, then);
    let from = |word: &str, read: fn(char) -> char| {
        let mut held = text[at..].iter().map(|c| read(*c));
        word.chars().all(|c| held.next() == Some(c)) && on(at + word.chars().count())
    };
    let before = at.checked_sub(1).and_then(|before| text.get(before));
    match part {
        Edge => {
            let is_word = |c: Option<&char>| c.is_some_and(|c| is_alnum(*c) || *c == '_');
            is_word(before) != is_word(text.get(at)) && on(at)
        }
        One(words) => words.iter().any(|word| from(word, |c| c)),
        AnyCase(words) => words.iter().any(|word| from(word, any_case)),
        Run(is, least, most) => {
            let held = text[at..].iter().take(*most).take_while(|c| is(**c)).count();
            (*least..=held).rev().any(|length| on(at + length))
        }
        Either(rows) => rows.iter().any(|row| matches(row, text, at, &on)),
        Ahead(parts) => matches(parts, text, at, &|_| true) && on(at),
        NotNext(is) => !text.get(at).is_some_and(|c| is(*c)) && on(at),
        NotAfter(is) => !before.is_some_and(|c| is(*c)) && on(at),
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use serde_json::{json, Value};

    use super::*;
    use crate::source::recap::may_hold_a_secret;

    /// The file of Python's list and the texts.
    const TEXTS: &str = "EVERMATTER_SECRET_TEXTS";

    #[test]
    #[ignore = "native/test_secret_forms.py gives the texts and runs it"]
    fn look_for_the_secrets() {
        let file = PathBuf::from(std::env::var_os(TEXTS).expect("the file of texts"));
        let given = std::fs::read(&file).expect("the texts");
        let given: Value = serde_json::from_slice(&given).expect("the texts are JSON");
        let secrets = Secrets::deserialize(&given["secrets"]).expect("Python's list");
        let look = |text: &Value| {
            let text = text.as_str().expect("a text");
            json!([secrets.may_be_in(text), may_hold_a_secret(text, &secrets)])
        };
        let made: Vec<Value> = given["texts"].as_array().expect("texts").iter().map(look).collect();
        let known: Vec<bool> = secrets.0.iter().map(|form| form.shape.is_some()).collect();
        let answer = json!({"known": known, "found": made}).to_string();
        std::fs::write(file.with_extension("made"), answer).expect("the answer is written");
    }
}
