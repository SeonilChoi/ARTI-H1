//! Argument range checks and speech content checks.

use regex::Regex;
use serde_json::Value;

/// Clip a tool argument into [lo, hi]. Returns the value sent and whether it was clipped.
/// A malformed argument is an error: the request is rejected, not clipped.
pub fn clamp(value: &Value, lo: f64, hi: f64, name: &str) -> Result<(f64, bool), String> {
    // JSON true / false, strings, null, lists and objects are not numbers
    let v = match value {
        Value::Number(n) => n.as_f64().ok_or_else(|| format!("{name}: not a number"))?,
        _ => return Err(format!("{name}: not a number")),
    };
    clamp_f64(v, lo, hi, name)
}

pub fn clamp_f64(v: f64, lo: f64, hi: f64, name: &str) -> Result<(f64, bool), String> {
    if v.is_nan() || v.is_infinite() {
        return Err(format!("{name}: not a finite number"));
    }
    let m = if lo > v { lo } else { v };
    let c = if hi < m { hi } else { m };
    Ok((c, c != v))
}

pub struct SayChecker {
    max_length: usize,
    banned: Vec<String>,
    safety: Vec<Regex>,
}

impl SayChecker {
    pub fn new(max_length: usize, banned_words: &[String], safety_patterns: &[String]) -> Result<Self, String> {
        let mut safety = Vec::new();
        for p in safety_patterns {
            safety.push(Regex::new(p).map_err(|e| format!("safety pattern '{p}': {e}"))?);
        }
        Ok(SayChecker { max_length, banned: banned_words.to_vec(), safety })
    }

    /// The sentence when it may be spoken, otherwise the reason it is refused.
    pub fn check<'a>(&self, text: &'a Value) -> Result<&'a str, String> {
        let text = match text {
            Value::String(s) if !s.chars().all(is_space) => s.as_str(),
            _ => return Err("empty text".to_string()),
        };
        let n = text.chars().count();
        if n > self.max_length {
            return Err(format!("too long ({n} > {})", self.max_length));
        }
        if self.banned.iter().any(|w| !w.is_empty() && text.contains(w.as_str())) {
            return Err("banned word".to_string());
        }
        if self.safety.iter().any(|p| p.is_match(text)) {
            return Err("safety state sentence: only the behavior manager guide voice says these".to_string());
        }
        Ok(text)
    }
}

// Whitespace as the original check saw it: Unicode white space plus the four ASCII separators.
fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}
