//! The token T of one save.

use serde::Deserialize;

/// A UUIDv7 as 32 lowercase hexadecimal digits: its first 12 digits are the time that the door made it, in milliseconds
/// since the epoch. The outcome rows are keyed by T, so one key range holds every row that is past its time.
#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
#[serde(try_from = "String")]
pub struct Token(String);

/// How long the store keeps an outcome after T was made. A claim settles from T for one day less (`save_settle`).
pub const KEPT_MS: u64 = 7 * 86_400_000;
/// How old T may be when its save commits. Far below `KEPT_MS`, so no commit can follow the pruning of its own outcome.
pub const FRESH_MS: u64 = 3_600_000;

impl TryFrom<String> for Token {
    type Error = &'static str;

    fn try_from(text: String) -> Result<Token, &'static str> {
        let digits = text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        let bytes = text.as_bytes();
        if digits && bytes.len() == 32 && bytes[12] == b'7' && matches!(bytes[16], b'8'..=b'9' | b'a'..=b'b') {
            Ok(Token(text))
        } else {
            Err("a save token is the 32 lowercase hexadecimal digits of a UUIDv7")
        }
    }
}

impl Token {
    pub fn as_str(&self) -> &str {
        &self.0
    }

    pub fn made_ms(&self) -> u64 {
        u64::from_str_radix(&self.0[..12], 16).unwrap_or(0) // `try_from` admits only digits
    }

    /// Whether T is recent enough to commit at `now_ms`. A clock that stepped back an hour counts as old too.
    pub fn fresh(&self, now_ms: u64) -> bool {
        self.made_ms().abs_diff(now_ms) <= FRESH_MS
    }

    /// Every token below this text was made more than `KEPT_MS` before `now_ms`.
    pub fn expired_below(now_ms: u64) -> String {
        format!("{:012x}", now_ms.saturating_sub(KEPT_MS))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A token whose time is misread is pruned early, and its retry would then save twice.
    #[test]
    fn pruning_takes_only_tokens_that_are_past_their_time() {
        let made = 1_800_000_000_000u64;
        let token = Token::try_from(format!("{made:012x}7abc8def012345678901")).unwrap();
        assert_eq!(token.made_ms(), made);
        assert!(token.as_str() >= Token::expired_below(made + KEPT_MS).as_str());
        assert!(token.as_str() < Token::expired_below(made + KEPT_MS + 1).as_str());
        assert!(token.fresh(made + FRESH_MS) && !token.fresh(made + FRESH_MS + 1) && !token.fresh(made - FRESH_MS - 1));
    }

    /// A claim is settled from its outcome for six days (`save_settle.CLAIM_SECONDS`). An outcome that goes before that
    /// reads as a save that never landed, and it is made twice.
    #[test]
    fn an_outcome_stays_for_seven_days_and_not_a_millisecond_longer() {
        let made = 1_800_000_000_000u64;
        let token = Token::try_from(format!("{made:012x}7abc8def012345678901")).unwrap();
        assert!(token.as_str() >= Token::expired_below(made + 604_800_000).as_str());
        assert!(token.as_str() < Token::expired_below(made + 604_800_001).as_str());
    }

    #[test]
    fn a_token_without_a_time_is_refused() {
        let version4 = "0188c4a0b0004abc8def012345678901";
        let upper = "0188C4A0B0007abc8def012345678901";
        for text in [version4, upper, "", "0188c4a0b0007abc8def01234567890", "0188c4a0b0007abc0def012345678901"] {
            assert!(Token::try_from(text.to_owned()).is_err(), "{text}");
        }
    }
}
