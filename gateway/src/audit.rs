//! Append-only audit log. One JSON object per line.

use std::fs::OpenOptions;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::Serialize;
use serde_json::{json, Map, Value};

#[cfg(test)]
pub const REQUIRED_FIELDS: [&str; 12] = [
    "time", "source", "request_id", "task_id", "tool", "args_received", "args_sent",
    "decision", "reason", "model_id", "tooldefs_hash", "input_tags",
];

/// One audit entry. Fields left out are written as null.
#[derive(Default)]
pub struct Entry<'a> {
    pub tool: &'a str,
    pub request_id: &'a str,
    pub task_id: Option<&'a str>,
    pub args_received: Option<Value>,
    pub args_sent: Option<Value>,
    pub decision: &'a str,
    pub reason: &'a str,
    pub result: Option<&'a str>,
    pub input_tags: &'a [&'a str],
}

pub struct AuditLog {
    path: PathBuf,
    model_id: String,
    tooldefs_hash: String,
    lock: Mutex<()>,
}

impl AuditLog {
    pub fn new(directory: &Path, model_id: &str, tooldefs_hash: &str) -> Result<Self, String> {
        std::fs::create_dir_all(directory).map_err(|e| format!("audit dir {}: {e}", directory.display()))?;
        let day = chrono::Local::now().format("%Y%m%d");
        Ok(AuditLog {
            path: directory.join(format!("audit_{day}.jsonl")),
            model_id: model_id.to_string(),
            tooldefs_hash: tooldefs_hash.to_string(),
            lock: Mutex::new(()),
        })
    }

    pub fn write(&self, e: Entry) -> io::Result<()> {
        let mut r = Map::new();
        r.insert("time".into(), json!(crate::wire::now()));
        r.insert("source".into(), json!("llm"));
        r.insert("request_id".into(), json!(e.request_id));
        r.insert("task_id".into(), json!(e.task_id));
        r.insert("tool".into(), json!(e.tool));
        r.insert("args_received".into(), e.args_received.unwrap_or(Value::Null));
        r.insert("args_sent".into(), e.args_sent.unwrap_or(Value::Null));
        r.insert("decision".into(), json!(e.decision));
        r.insert("reason".into(), json!(e.reason));
        r.insert("model_id".into(), json!(self.model_id));
        r.insert("tooldefs_hash".into(), json!(self.tooldefs_hash));
        r.insert("input_tags".into(), json!(e.input_tags));
        if let Some(result) = e.result {
            r.insert("result".into(), json!(result));
        }
        let mut line = dumps(&Value::Object(r));
        line.push('\n');
        let _guard = self.lock.lock().unwrap_or_else(|p| p.into_inner());
        let mut f = OpenOptions::new().create(true).append(true).open(&self.path)?;
        f.write_all(line.as_bytes())
    }
}

// JSON with ", " and ": " separators, the layout the audit files have always had.
struct Spaced;

impl serde_json::ser::Formatter for Spaced {
    fn begin_array_value<W: ?Sized + Write>(&mut self, w: &mut W, first: bool) -> io::Result<()> {
        if first { Ok(()) } else { w.write_all(b", ") }
    }

    fn begin_object_key<W: ?Sized + Write>(&mut self, w: &mut W, first: bool) -> io::Result<()> {
        if first { Ok(()) } else { w.write_all(b", ") }
    }

    fn begin_object_value<W: ?Sized + Write>(&mut self, w: &mut W) -> io::Result<()> {
        w.write_all(b": ")
    }
}

pub fn dumps<T: Serialize>(value: &T) -> String {
    let mut out = Vec::new();
    let mut ser = serde_json::Serializer::with_formatter(&mut out, Spaced);
    // writing JSON values into memory does not fail
    let _ = value.serialize(&mut ser);
    String::from_utf8(out).unwrap_or_default()
}
