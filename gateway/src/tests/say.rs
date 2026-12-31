//! Speech content checks. Sample sentences are data in tests/data.

use serde_json::{json, Value};

use super::setup;

fn samples(name: &str) -> Vec<String> {
    let path = format!("{}/tests/data/{name}", env!("CARGO_MANIFEST_DIR"));
    let text = std::fs::read_to_string(path).expect("sample file");
    text.lines().filter(|l| !l.trim().is_empty() && !l.starts_with('#')).map(String::from).collect()
}

#[tokio::test]
async fn ok_sentence() {
    let (g, robot) = setup();
    let r = g.say(&json!("Nice to meet you!"), None).await.unwrap();
    assert_eq!(r["status"], "ended");
    assert_eq!(r["result"], "succeeded");
    assert_eq!(r["reason"], "spoken");
    assert_eq!(robot.spoken(), ["Nice to meet you!"]);
}

#[tokio::test]
async fn too_long_rejected() {
    let (g, robot) = setup();
    let n = g.s.say_max_length;
    let r = g.say(&json!("a".repeat(n + 1)), None).await.unwrap();
    assert_eq!(r["result"], "rejected");
    assert_eq!(r["reason"], json!(format!("too long ({} > {n})", n + 1)));
    // the limit counts characters, not bytes
    let r = g.say(&json!("\u{e9}".repeat(n)), None).await.unwrap();
    assert_eq!(r["result"], "succeeded");
    assert_eq!(robot.spoken().len(), 1);
}

#[tokio::test]
async fn safety_sentences_rejected() {
    let (g, robot) = setup();
    let sentences = samples("safety_sentences.txt");
    assert!(!sentences.is_empty());
    for text in sentences {
        let r = g.say(&json!(text), None).await.unwrap();
        assert_eq!(r["result"], "rejected", "{text}");
        assert!(r["reason"].as_str().unwrap().contains("safety"), "{text}");
    }
    assert!(robot.spoken().is_empty());
}

#[tokio::test]
async fn empty_rejected() {
    let (g, robot) = setup();
    for text in [json!(""), json!("   "), Value::Null, json!(5), json!(["hello"])] {
        let r = g.say(&text, None).await.unwrap();
        assert_eq!(r["result"], "rejected");
        assert_eq!(r["reason"], "empty text");
    }
    assert!(robot.spoken().is_empty());
}
